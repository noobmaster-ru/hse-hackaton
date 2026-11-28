"""Model-selected experiments with physical request accounting and native tool turns."""
import copy
import hashlib
import json
import time
from pathlib import Path

from harness.runtime.requests import retry_delay, timed_request
from harness.runtime.openrouter import MODEL, ChatCompletions, ProviderError
from harness.runtime.providers import select_transport
from harness.runtime.trace import environment_secrets, sanitize, utc
from .history import hse_view

PROFILE = Path(__file__).resolve().parent


def arguments(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate argument key")
        return result

    def reject(value):
        raise ValueError("invalid JSON constant: " + value)

    if not isinstance(raw, str):
        raise ValueError("function.arguments must be a JSON string")
    obj = json.loads(raw, object_pairs_hook=unique, parse_constant=reject)
    if not isinstance(obj, dict):
        raise ValueError("expected an argument object")
    json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return obj


class Profile:
    def __init__(self, engine):
        self.versions = {}
        self.tool_artifacts = {}
        self.read_targets = set()
        self.attempted_targets = set()
        self.focus = None
        self.empty_requests = {}
        self.retry_shared_screen = False

        def read(path):
            raw = path.read_bytes()
            self.versions[str(path.relative_to(PROFILE))] = hashlib.sha256(raw).hexdigest()
            return raw.decode()

        rules = read(PROFILE / "AGENTS.md")
        role = read(PROFILE / "agents/search.agent.md")
        prompt = read(PROFILE / "prompts/search-task.prompt.md")
        self.skills = {path.parent.name: read(path) for path in sorted((PROFILE / "skills").glob("*/SKILL.md"))}
        tools = copy.deepcopy(engine.tools)
        for tool in tools:
            fn = tool["function"]
            instruction = PROFILE / "instructions" / (fn["name"] + ".instructions.md")
            if instruction.is_file():
                fn["description"] += "\n" + read(instruction).strip()
        tools.append({"type": "function", "function": {
            "name": "load_skill",
            "description": "Read one optional procedure for the next experiment.",
            "parameters": {"type": "object", "required": ["name"], "additionalProperties": False,
                           "properties": {"name": {"type": "string", "enum": list(self.skills)}}}}})
        self.tools = tools
        self.names = {tool["function"]["name"] for tool in tools}
        self.messages = [{"role": "system", "content": rules + "\n" + role},
                         {"role": "user", "content": prompt + "\n" + json.dumps(engine.context, ensure_ascii=False)}]

    def request_tools(self, provider, engine):
        # The shared screen includes checker qualification. The first action can
        # therefore test an entire family before the first round-trip ends.
        if len(self.messages) == 2 and "screen_families" in self.names and (
                provider == "hse" or "read_submission" in self.names):
            return [tool for tool in self.tools if tool["function"]["name"] == "screen_families"]
        if self.retry_shared_screen and "screen_families" in self.names:
            self.focus = None
            return [tool for tool in self.tools if tool["function"]["name"] == "screen_families"]
        self.focus = next((sid for sid in getattr(engine, "targets_after_screen", ())
                           if sid not in self.attempted_targets), None)
        if self.focus is not None:
            names = {"run_family", "generate_family"} if self.focus in self.read_targets else {"read_submission"}
            selected = [copy.deepcopy(t) for t in self.tools if t["function"]["name"] in names]
            for tool in selected:
                fn = tool["function"]
                fn["description"] += f" This turn is reserved for {self.focus}."
                parameters = fn["parameters"]
                parameters["properties"]["target"] = {"type": "string", "enum": [self.focus]}
                if "target" not in parameters["required"]:
                    parameters["required"].append("target")
            return selected
        reducible = getattr(engine, "reducible_cases", None)
        if reducible is None or "shrink_case" not in self.names:
            return self.tools
        selected = [tool for tool in self.tools if tool["function"]["name"] != "shrink_case"]
        eligible = engine.targets_after_screen
        if not getattr(engine, "catalog_only", False) and self.read_targets:
            selected = copy.deepcopy(selected)
            for entry in selected:
                fn = entry["function"]
                if fn["name"] in ("run_family", "generate_family"):
                    properties = fn["parameters"]["properties"]
                    if eligible:
                        properties["target"] = {"type": "string", "enum": eligible}
                    else:
                        properties.pop("target", None)
                        fn["description"] += " Use the remaining shared budget; omit target."
        if reducible:
            shrink = copy.deepcopy(next(t for t in self.tools if t["function"]["name"] == "shrink_case"))
            fn = shrink["function"]
            fn["parameters"]["properties"]["target"]["enum"] = list(reducible)
            fn["parameters"]["properties"]["id"]["enum"] = sorted(set(reducible.values()))
            fn["description"] += " Current verified cases by target: " + json.dumps(reducible)
            selected.append(shrink)
        return selected

    def dispatch(self, engine, name, args):
        if name not in self.names:
            raise ValueError("unknown tool: " + name)
        if name == "load_skill":
            if set(args) != {"name"} or not isinstance(args["name"], str) or args["name"] not in self.skills:
                raise ValueError("expected one registered skill name")
            return {"name": args["name"], "procedure": self.skills[args["name"]]}
        result = engine.dispatch(name, args)
        if name == "screen_families":
            self.retry_shared_screen = False
        elif (name in ("run_family", "generate_family") and result.get("status") == "budget_exhausted"
              and args.get("target") is not None and getattr(engine, "shared_cases_remaining", 0) > 0):
            self.retry_shared_screen = True
        if name == "read_submission" and "source" in result:
            self.read_targets.add(args["target"])
        if self.focus is not None and name in ("run_family", "generate_family"):
            # A rejected proposal still used this target's model turn. Give
            # its siblings their turn before allowing further repairs.
            self.attempted_targets.add(self.focus)
        return result

    def experiment(self, engine, name, args, fingerprint, number):
        digest = hashlib.sha256(fingerprint.encode()).hexdigest()
        if digest in self.empty_requests:
            return {**self.empty_requests[digest], "status": "repeated_empty_experiment",
                    "next": "Select a different input or a new family."}
        result = self.dispatch(engine, name, args)
        rows = result.get("families", [result]) if name == "screen_families" else [result]
        if all(row.get("tested") == 0 for row in rows):
            reasons = [row["invalid_example"] for row in rows if row.get("invalid_example")]
            self.empty_requests[digest] = {"tested": 0, "first_call": number,
                                           "invalid_example": next(iter(reasons), None)}
            return {**result, "status": "empty_experiment",
                    "next": "No new valid input ran. Correct the validation error or change the input family."}
        return result


def validate_turn(reply):
    calls = reply.tool_calls
    if reply.finish_reason not in ("stop", "tool_calls") or not isinstance(calls, list) or not calls:
        raise ValueError("expected a complete native function call")
    ids = set()
    for call in calls:
        if not isinstance(call, dict) or call.get("type") != "function":
            raise ValueError("expected a function call")
        cid, fn = call.get("id"), call.get("function")
        if not isinstance(cid, str) or not cid or cid in ids:
            raise ValueError("missing or repeated tool_call_id")
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not isinstance(fn.get("arguments"), str):
            raise ValueError("malformed tool function")
        ids.add(cid)
    return calls


def provider_failure(exc):
    status = exc.http_status
    body = exc.response if isinstance(exc.response, dict) else {}
    detail = body.get("error", body)
    if status == 429:
        if isinstance(detail, dict) and "insufficient_quota" in (detail.get("code"), detail.get("type")):
            return "insufficient_quota"
        return "rate_limit"
    if status is None:
        return "transport_error"
    if status == 408:
        return "request_timeout"
    if status >= 500:
        return "service_error"
    return "provider_error"


def execute_turn(engine, profile, calls, text, number, parent, cache, stats, deadline, offered):
    profile.messages.append({"role": "assistant", "content": text, "tool_calls": calls})
    successes = 0
    for index, call in enumerate(calls, 1):
        cid, fn = call["id"], call["function"]
        name, raw = fn["name"], fn["arguments"]
        stats["tool_calls"] += 1
        record = {"call_id": number, "tool_call_id": cid, "name": name}
        started = time.time()
        try:
            if name not in offered:
                raise ValueError("tool not offered in this request: " + name)
            args = arguments(raw)
            if profile.focus is not None and args.get("target") != profile.focus:
                raise ValueError(f"This turn requires target={profile.focus}.")
            fingerprint = json.dumps([name, args], sort_keys=True, ensure_ascii=True)
            if cid in cache:
                saved, result = cache[cid]
                if saved != fingerprint:
                    raise ValueError("reused tool_call_id for a different experiment")
                record["replayed"] = True
            elif engine.complete or time.monotonic() >= deadline:
                result = {"skipped": "search stopped"}
            else:
                if name in ("run_family", "generate_family", "screen_families"):
                    result = profile.experiment(engine, name, args, fingerprint, number)
                else:
                    result = profile.dispatch(engine, name, args)
                cache[cid] = (fingerprint, result)
            if isinstance(result, dict) and "error" in result:
                stats["tool_errors"] += 1
            elif isinstance(result, dict) and result.get("status") in ("empty_experiment", "repeated_empty_experiment"):
                stats["empty_experiments"] += 1
            else:
                successes += 1
        except (ValueError, RecursionError) as exc:
            stats["tool_errors"] += 1
            result = {"error": str(exc)}
        result = sanitize(result, environment_secrets())
        artifact = Path("agent/calls") / f"{number:03}" / f"tool-{index:02}.json"
        engine.files.json(artifact, {**record, "arguments": raw, "result": result})
        profile.tool_artifacts[len(profile.messages)] = str(artifact)
        engine.trace.event("tool_completed", record, result, started=started, parent_id=parent)
        profile.messages.append({"role": "tool", "tool_call_id": cid,
                                 "content": json.dumps(result, ensure_ascii=False, allow_nan=False)})
    return successes


def run_agent(engine, *, max_calls, provider=None, model_config=None):
    """Run a bounded session; the engine owns execution, semantics and confirmed witnesses."""
    if type(max_calls) is not int or max_calls < 0:
        raise ValueError("expected a nonnegative physical request budget")
    cfg = {"provider": "openrouter", "model": MODEL, "timeout_seconds": 120, "retry_limit": 2,
           "temperature": .3, "max_tokens": 4096, "request_interval_seconds": 2, "max_wall_seconds": 600,
           **(model_config or {})}
    adapter = select_transport(cfg)
    started = time.monotonic()
    deadline = min(started + cfg["max_wall_seconds"], getattr(engine, "deadline", float("inf")))
    provider = provider if provider is not None else adapter
    profile = Profile(engine)
    engine.files.json("agent/profile.json", {"sha256": profile.versions, "tools": profile.tools})
    stats = {"model": adapter.model, "provider": provider.name, "max_calls": max_calls, "llm_calls": 0, "tool_calls": 0,
             "provider_errors": 0, "provider_failure_counts": {}, "protocol_errors": 0, "tool_errors": 0,
             "empty_experiments": 0, "token_usage": {}}
    for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
        stats["token_usage"][field] = {"known_sum": 0, "unknown_calls": 0}
    parent = engine.trace.event("harness_started", {}, stats)
    retry_of = None
    retries = bad_turns = 0
    earliest = started
    cache = {}
    reason = "cancelled"
    try:
        if isinstance(provider, ChatCompletions) and max_calls and not engine.complete:
            try:
                provider.load_key()
            except ProviderError as exc:
                stats["diagnostic"] = str(exc)
                reason = "provider_error"
                return stats
        while not engine.complete and stats["llm_calls"] < max_calls:
            delay = min(deadline, earliest) - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            if time.monotonic() >= deadline:
                reason = "wall_budget"
                break
            number = stats["llm_calls"] + 1
            messages, history = (hse_view(profile.messages, profile.tool_artifacts)
                                 if adapter.provider == "hse" else (list(profile.messages), None))
            tools = profile.request_tools(adapter.provider, engine)
            offered = {tool["function"]["name"] for tool in tools}
            max_tokens = cfg["max_tokens"]
            # A catalog selection needs only short arguments. Generated programs
            # and explicit candidate inputs retain the configured response limit.
            if adapter.provider == "hse" and not offered.intersection({"run_family", "generate_family", "register_contract"}):
                max_tokens = min(512, max_tokens)
            request = {"model": adapter.model, "temperature": cfg["temperature"], "max_tokens": max_tokens,
                       **adapter.request_options(), "tools": tools, "tool_choice": "required" if adapter.provider == "hse" else "auto",
                       "messages": messages}
            # Configuration credentials never enter the sandbox or model context.
            if sanitize(request, environment_secrets()) != request:
                reason = "sensitive_context"
                break
            folder = Path("agent/calls") / f"{number:03}"
            engine.files.json(folder / "request.json", request)
            now = time.time()
            meta = {"call_id": number, "retry_of": retry_of, "started_at": utc(now), "status": "started",
                    "model": adapter.model, "provider": provider.name, "usage": None}
            if profile.focus is not None:
                meta["reserved_target"] = profile.focus
            if history is not None:
                meta["history"] = history
            event = engine.trace.event("llm_request_started", meta, {"artifact": str(folder)}, parent_id=parent)
            engine.files.json(folder / "metadata.json", meta)
            stats["llm_calls"] = number
            earliest = time.monotonic() + cfg["request_interval_seconds"]
            reply = None
            try:
                timeout = min(cfg["timeout_seconds"], max(.001, deadline - time.monotonic()))
                reply = timed_request(provider, request, timeout)
                retries = 0
                retry_of = None
                meta.update(status="received", request_id=reply.request_id, finish_reason=reply.finish_reason,
                            http_status=reply.http_status, usage=reply.usage or None, retry_after=reply.retry_after)
                engine.files.json(folder / "response.json", reply.envelope)
            except ProviderError as exc:
                stats["provider_errors"] += 1
                cause = provider_failure(exc)
                counts = stats["provider_failure_counts"]
                counts[cause] = counts.get(cause, 0) + 1
                stats["last_provider_error"] = {"kind": cause, "http_status": exc.http_status,
                                                "retry_after": exc.retry_after, "call_id": number}
                meta.update(status="provider_error", failure_kind=cause, request_id=exc.request_id, http_status=exc.http_status,
                            error=str(exc), retry_after=exc.retry_after)
                if exc.response is not None:
                    engine.files.json(folder / "response.json", exc.response)
                temporary = cause in ("transport_error", "request_timeout", "rate_limit", "service_error")
                if adapter.provider != "hse" and cause == "insufficient_quota":
                    # Keep the legacy OpenRouter retry policy.
                    temporary = True
                if not temporary or retries >= cfg["retry_limit"]:
                    reason = cause if adapter.provider == "hse" else "provider_error"
                    break
                retries += 1
                retry_of = retry_of or number
                earliest = max(earliest, time.monotonic() + retry_delay(exc.retry_after))
                continue
            finally:
                meta.update(finished_at=utc(time.time()), duration_seconds=time.time() - now)
                for key, count in stats["token_usage"].items():
                    n = (meta["usage"] or {}).get(key)
                    if n is None:
                        count["unknown_calls"] += 1
                    else:
                        count["known_sum"] += n
                engine.files.json(folder / "metadata.json", meta)
                engine.trace.event("llm_request_completed", meta, {"artifact": str(folder)}, started=now,
                                   kind="generation", usage=meta["usage"], parent_id=event)
            previous_empty = stats["empty_experiments"]
            try:
                calls = validate_turn(reply)
                if sanitize([calls, reply.text], environment_secrets()) != [calls, reply.text]:
                    raise ValueError("sensitive model response")
                successful = execute_turn(engine, profile, calls, reply.text, number, event, cache, stats, deadline, offered)
            except ValueError as exc:
                stats["protocol_errors"] += 1
                engine.trace.event("tool_protocol_error", {"call_id": number}, {"error": str(exc)}, parent_id=event)
                profile.messages.append({"role": "user", "content": str(exc) + ". Use a declared native function."})
                successful = 0
            engine.files.json("agent/messages.json", profile.messages)
            # A valid experiment may produce only rejected inputs. Its
            # observation guides the next turn; protocol errors are separate.
            bad_turns = 0 if successful or stats["empty_experiments"] > previous_empty else bad_turns + 1
            if bad_turns >= 2:
                reason = "tool_protocol_error"
                break
        else:
            reason = "complete" if engine.complete else "llm_call_budget"
    except Exception as exc:
        reason = "harness_error"
        stats["diagnostic"] = sanitize(str(exc), environment_secrets())
        raise
    finally:
        stats.update(stop_reason=reason, wall_time_seconds=time.monotonic() - started)
        engine.files.json("agent/summary.json", stats)
        engine.trace.event("harness_finished", {}, stats, parent_id=parent)
    return stats
