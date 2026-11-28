"""Model-selected experiments with physical request accounting and native tool turns."""
import copy
import hashlib
import json
import time
from pathlib import Path

from agent_v3.logic import retry_delay, timed_request
from agent_v3.openrouter import MODEL, ChatCompletions, ProviderError
from agent_v3.providers import select_transport
from agent_v3.trace import environment_secrets, sanitize, utc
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

    def request_tools(self, provider):
        # The shared screen includes checker qualification. The first action can
        # therefore test an entire family before the first round-trip ends.
        if provider == "hse" and len(self.messages) == 2 and "screen_families" in self.names:
            return [tool for tool in self.tools if tool["function"]["name"] == "screen_families"]
        return self.tools

    def dispatch(self, engine, name, args):
        if name not in self.names:
            raise ValueError("unknown tool: " + name)
        if name == "load_skill":
            if set(args) != {"name"} or not isinstance(args["name"], str) or args["name"] not in self.skills:
                raise ValueError("expected one registered skill name")
            return {"name": args["name"], "procedure": self.skills[args["name"]]}
        return engine.dispatch(name, args)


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
            fingerprint = json.dumps([name, args], sort_keys=True, ensure_ascii=True)
            if cid in cache:
                saved, result = cache[cid]
                if saved != fingerprint:
                    raise ValueError("reused tool_call_id for a different experiment")
                record["replayed"] = True
            elif engine.complete or time.monotonic() >= deadline:
                result = {"skipped": "search stopped"}
            else:
                result = profile.dispatch(engine, name, args)
                cache[cid] = (fingerprint, result)
            if isinstance(result, dict) and "error" in result:
                stats["tool_errors"] += 1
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
             "provider_errors": 0, "provider_failure_counts": {}, "protocol_errors": 0, "tool_errors": 0, "token_usage": {}}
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
            tools = profile.request_tools(adapter.provider)
            offered = {tool["function"]["name"] for tool in tools}
            max_tokens = cfg["max_tokens"]
            # A catalog selection needs only short arguments. Generated programs
            # and explicit candidate inputs retain the configured response limit.
            if adapter.provider == "hse" and not offered.intersection({"run_family", "generate_family", "register_contract"}):
                max_tokens = min(512, max_tokens)
            request = {"model": adapter.model, "temperature": cfg["temperature"], "max_tokens": max_tokens,
                       **adapter.request_options(), "tools": tools, "tool_choice": "auto",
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
            bad_turns = 0 if successful else bad_turns + 1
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
