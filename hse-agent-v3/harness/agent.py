"""Model-selected experiments with physical request accounting and native tool turns."""
import json
import time
from pathlib import Path

from harness.runtime.requests import RequestPacing, rate_limit_delay, retry_delay, timed_request
from harness.runtime.openrouter import MODEL, ChatCompletions, ProviderError
from harness.runtime.providers import select_transport
from harness.runtime.sandbox import Failure
from harness.runtime.trace import environment_secrets, sanitize, utc
from .arguments import validate
from .episodes import ProgressTracker, action_facts
from .history import request_view, wire_size
from .handoff import EpisodeMemory, HandoffContextError
from .profile import initial_messages
from .target_search import TargetSearch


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


def validate_turn(reply):
    calls = reply.tool_calls
    if reply.finish_reason == "length":
        raise ValueError("Response reached the token limit. Shorten the next call or Python code")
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
    if status == 200 and isinstance(detail, dict) and type(detail.get("code")) is int:
        status = detail["code"]
    if status == 402 and isinstance(detail, dict):
        metadata = detail.get("metadata")
        if (isinstance(metadata, dict) and metadata.get("limit_source") == "openrouter_in_flight_budget"
                and retry_delay(exc.retry_after) > 0):
            return "rate_limit"
    if status == 402 or isinstance(detail, dict) and "insufficient_quota" in (detail.get("code"), detail.get("type")):
        return "insufficient_quota"
    detail_text = json.dumps(exc.response, default=str).lower()
    context_errors = ("context_length_exceeded", "context_window_exceeded", "maximum context length",
                      "context length exceeded", "context window", "prompt is too long", "too many input tokens")
    if status == 413 or status in (400, 422) and any(word in detail_text for word in context_errors):
        return "context_budget"
    if status == 429:
        return "rate_limit"
    if status is None:
        return "transport_error"
    if status == 408:
        return "request_timeout"
    if status >= 500:
        return "service_error"
    return "provider_error"


def session_state(engine, remaining_calls, deadline, *, include_checker=False):
    state = {**engine.feedback()["state"], "remaining_physical_requests": remaining_calls,
             "remaining_task_seconds": max(0, round(deadline - time.monotonic(), 1))}
    if include_checker:
        core = getattr(engine, "engine", None)
        state["checker_sha256"] = getattr(core, "checker_sha256", None)
        state["checker_frozen"] = any(row["status"] == "verified" for row in getattr(core, "solutions", {}).values())
    if remaining_calls == 1 and state["pending_count"]:
        state["reminder"] = "Final physical request. Use verify_candidates for the pending open targets now."
    return state


def execute_turn(engine, messages, calls, text, number, parent, cache, stats, deadline, offered, episode, track, phase):
    actions = []
    messages.append({"role": "assistant", "content": text, "tool_calls": calls})
    for index, call in enumerate(calls, 1):
        cid, fn = call["id"], call["function"]
        name, raw = fn["name"], fn["arguments"]
        stats["tool_calls"] += 1
        record = {"call_id": number, "tool_call_id": cid, "name": name, "episode_id": episode, **phase}
        case_count = len(getattr(getattr(engine, "engine", None), "cases", {})) if track else 0
        artifact = Path("agent/calls") / f"{number:03}" / f"tool-{index:02}.json"
        started = time.time()
        fingerprint = (name, raw)
        try:
            if cid in cache:
                saved, result = cache[cid]
                if saved != fingerprint:
                    raise ValueError("reused tool_call_id for different arguments")
                record["replayed"] = True
                result = {**result, "replayed": True}
            else:
                if name not in offered:
                    raise ValueError("unknown tool: " + name)
                args = arguments(raw)
                validate(offered[name], args)
                if time.monotonic() >= deadline:
                    result = {"status": "skipped", "reason": "wall_budget"}
                elif engine.complete and name != "verify_candidates":
                    reason = getattr(engine, "stop_reason", "complete")
                    result = {"status": "case_budget_exhausted" if reason == "case_budget" else "skipped",
                              "reason": reason}
                else:
                    engine.call_origin = {**record, "tool_artifact": str(artifact)}
                    result = engine.dispatch(name, args)
        except (ValueError, RecursionError) as exc:
            result = {"status": "invalid_request", "error": str(exc)}
        except BaseException as exc:
            # The partial operation can have saved evidence. Close the archived
            # native group without inventing results for interrupted or later calls.
            reason = "cancelled" if isinstance(exc, KeyboardInterrupt) else getattr(exc, "status", "interrupted")
            for offset, unfinished in enumerate(calls[index-1:]):
                messages.append({"role": "tool", "tool_call_id": unfinished["id"], "content": json.dumps(
                    {"status": "interrupted" if offset == 0 else "skipped", "reason": reason})})
            raise
        cache.setdefault(cid, (fingerprint, result))
        if result.get("status") == "invalid_request":
            stats["argument_errors"] += 1
        if "error" in result:
            stats["tool_errors"] += 1
        # A cached operation replays the observation; its session state is always live.
        result = {**result, "state": {**session_state(engine, stats["max_calls"] - number, deadline, include_checker=track), **phase}}
        result = sanitize(result, environment_secrets())
        engine.files.json(artifact, {**record, "arguments": raw, "result": result})
        engine.trace.event("tool_completed", record, result, started=started, parent_id=parent)
        messages.append({"role": "tool", "tool_call_id": cid,
                         "content": json.dumps(result, ensure_ascii=False, allow_nan=False)})
        if track:
            actions.append(action_facts(engine, name, raw, result, case_count))
    return actions


class PhysicalRequests:
    """One task-wide clock, accounting ledger and backoff for both request kinds."""

    def __init__(self, engine, adapter, provider, config, stats, deadline, parent, pacing):
        self.engine, self.adapter, self.provider = engine, adapter, provider
        self.config, self.stats, self.deadline, self.parent = config, stats, deadline, parent
        self.pacing = pacing
        self.first_search = {}
        self.focus = None

    def ask(self, kind, episode, make, *, reserve=0, summary_limit=0):
        stats, cfg = self.stats, self.config
        retry_of = None
        last_number = last_event = None
        retries = 0
        while stats["llm_calls"] + reserve < stats["max_calls"]:
            if kind == "episode_summary" and stats["summary_calls"] >= summary_limit:
                return None, last_number, "summary_overhead", last_event
            if self.pacing.earliest >= self.deadline:
                return None, last_number, "wall_budget", last_event
            before_wait = time.monotonic()
            delay = self.pacing.earliest - before_wait
            if delay > 0:
                time.sleep(delay)
                stats["provider_wait_seconds"] += time.monotonic() - before_wait
            if time.monotonic() >= self.deadline:
                return None, last_number, "wall_budget", last_event
            number = stats["llm_calls"] + 1
            try:
                messages, options, history = make(number)
            except HandoffContextError as exc:
                cause = "context_budget" if str(exc).startswith("context_budget") else "handoff_context_error"
                stats["last_handoff_diagnostic"] = sanitize(str(exc), environment_secrets())
                return None, last_number, cause, last_event
            if time.monotonic() >= self.deadline:
                return None, last_number, "wall_budget", last_event
            request = {"model": self.adapter.model, "temperature": cfg["temperature"], "max_tokens": cfg["max_tokens"],
                       **self.adapter.request_options(), **options, "messages": messages}
            if sanitize(request, environment_secrets()) != request:
                return None, last_number, "sensitive_context", last_event
            folder = Path("agent/calls") / f"{number:03}"
            self.engine.files.json(folder / "request.json", request)
            now = time.time()
            size = wire_size(request)
            meta = {"call_id": number, "episode_id": episode, "request_kind": kind, "retry_of": retry_of,
                    "search_mode": "target" if self.focus else "general", "focused_target": self.focus,
                    "started_at": utc(now), "status": "started", "provider": self.provider.name,
                    "model": self.adapter.model, "usage": None, "request_bytes": size}
            if history is not None:
                meta["history"] = history
            if isinstance(options.get("tool_choice"), dict):
                meta["forced_tool"] = options["tool_choice"]["function"]["name"]
            if number == 1:
                stats.update(initial_request_bytes=size, initial_context_bytes=wire_size(messages))
            first_search = kind == "search" and episode not in self.first_search
            if first_search:
                meta["first_search_in_episode"] = True
            trace = self.engine.trace
            event = trace.event("llm_request_started", meta, {"artifact": str(folder)}, parent_id=self.parent)
            self.engine.files.json(folder / "metadata.json", meta)
            last_number, last_event = number, event
            if first_search:
                self.first_search[episode] = number
                stats["fresh_search_episodes"] += int(episode > 1)
                stats["restarts"] = stats["fresh_search_episodes"]
            stats["llm_calls"] = number
            stats["summary_calls" if kind == "episode_summary" else "search_calls"] += 1
            records = stats["request_kinds"][kind]
            records["request_bytes"] += size
            self.pacing.earliest = time.monotonic() + cfg["request_interval_seconds"]
            if retry_of is not None:
                stats["retry_calls"] += 1
            try:
                timeout = min(cfg["timeout_seconds"], max(.001, self.deadline - time.monotonic()))
                reply = timed_request(self.provider, request, timeout)
                meta.update(status="received", request_id=reply.request_id, finish_reason=reply.finish_reason,
                            http_status=reply.http_status, usage=reply.usage or None, retry_after=reply.retry_after)
                if retry_of is not None:
                    stats["recovered_requests"] += 1
                self.engine.files.json(folder / "response.json", reply.envelope)
                if number == 1:
                    stats["initial_prompt_tokens"] = reply.usage.get("prompt_tokens")
                cost = (reply.envelope or {}).get("usage") or {}
                if type(cost.get("cost")) in (float, int):
                    records["known_cost"] += cost["cost"]
                    records["calls_with_cost"] += 1
                return reply, number, None, event
            except ProviderError as exc:
                cause = provider_failure(exc)
                stats["provider_errors"] += 1
                counts = stats["provider_failure_counts"]
                counts[cause] = counts.get(cause, 0) + 1
                stats["last_provider_error"] = {"kind": cause, "http_status": exc.http_status,
                                                "retry_after": exc.retry_after, "call_id": number}
                meta.update(status="provider_error", failure_kind=cause, request_id=exc.request_id, http_status=exc.http_status,
                            error=str(exc), retry_after=exc.retry_after)
                if exc.response is not None:
                    self.engine.files.json(folder / "response.json", exc.response)
                temporary = cause in ("transport_error", "request_timeout", "rate_limit", "service_error")
                if temporary:
                    pause = retry_delay(exc.retry_after)
                    if cause == "rate_limit":
                        meta["rate_limit_reset_ms"] = exc.rate_limit_reset_ms
                        pause = max(pause, rate_limit_delay(retries, exc.rate_limit_reset_ms))
                    now_mono = time.monotonic()
                    self.pacing.earliest = max(self.pacing.earliest, now_mono + pause)
                    meta["cooldown_seconds"] = self.pacing.earliest - now_mono
                retry_limit = cfg["retry_limit"]
                budget = (number + reserve < stats["max_calls"] and
                          (kind == "search" or stats["summary_calls"] < summary_limit))
                if temporary and retries < retry_limit and budget:
                    if self.pacing.earliest >= self.deadline:
                        meta["retry_skipped"] = "cooldown_exceeds_deadline"
                        return None, number, "wall_budget", event
                    retries += 1
                    retry_of = retry_of or number
                    continue
                if time.monotonic() >= self.deadline:
                    cause = "wall_budget"
                elif temporary and retries < retry_limit and number == stats["max_calls"] and kind == "search":
                    cause = "llm_call_budget"
                return None, number, cause, event
            except KeyboardInterrupt:
                meta["status"] = "cancelled"
                raise
            finally:
                meta.update(finished_at=utc(time.time()), duration_seconds=time.time() - now)
                for key, total in stats["token_usage"].items():
                    n = (meta["usage"] or {}).get(key)
                    for counter in (total, records["token_usage"][key]):
                        if n is None:
                            counter["unknown_calls"] += 1
                        else:
                            counter["known_sum"] += n
                self.engine.files.json(folder / "metadata.json", meta)
                trace.event("llm_request_completed", meta, {"artifact": str(folder)}, started=now,
                            kind="generation", usage=meta["usage"], parent_id=event)
        return None, last_number, "llm_call_budget", last_event


def token_counters():
    return {k: {"known_sum": 0, "unknown_calls": 0} for k in ("prompt_tokens", "completion_tokens", "total_tokens")}


def run_agent(engine, *, max_calls, provider=None, model_config=None, restart_config=None, pacing=None, target_config=None):
    """Run one task. A restart replaces only the provider view and its native ID namespace."""
    if type(max_calls) is not int or max_calls < 0:
        raise ValueError("expected a nonnegative physical request budget")
    cfg = {"provider": "openrouter", "model": MODEL, "timeout_seconds": 120, "retry_limit": 4,
           "temperature": .3, "max_tokens": 4096, "request_interval_seconds": 2, "max_wall_seconds": 600,
           **(model_config or {})}
    policy = {"enabled": False, "hard_turns": 3, "soft_turns": 7, "min_episode_turns": 4,
              "min_remaining_calls": 3, "min_remaining_seconds": 15, "max_context_bytes": 262144,
              **(restart_config or {})}
    adapter = select_transport(cfg)
    provider = adapter if provider is None else provider
    started = time.monotonic()
    deadline = min(started + cfg["max_wall_seconds"], getattr(engine, "deadline", float("inf")))
    target = TargetSearch(target_config)
    core = getattr(engine, "engine", None)

    def state(focus=None):
        live = session_state(engine, max_calls - stats["llm_calls"], deadline, include_checker=policy["enabled"])
        if target.enabled:
            alias = focus or target.focus
            live.update(search_mode="target" if alias else "general", focused_target=alias)
        return live

    stats = {"model": adapter.model, "provider": provider.name, "max_calls": max_calls, "llm_calls": 0, "tool_calls": 0,
             "retry_calls": 0, "recovered_requests": 0, "provider_wait_seconds": 0.0,
             "provider_errors": 0, "provider_failure_counts": {}, "protocol_errors": 0, "tool_errors": 0,
             "argument_errors": 0, "finish_reminders": 0, "token_usage": token_counters(),
             "summary_calls": 0, "search_calls": 0, "restarts": 0, "fresh_search_episodes": 0, "restart_attempts": 0,
             "restart_contexts_prepared": 0, "restart_skips": {}, "summary_fallbacks": 0,
             "fallback_reasons": {}, "pending_verification_graces": 0, "request_kinds": {k: {
                 "request_bytes": 0, "known_cost": 0, "calls_with_cost": 0, "token_usage": token_counters()}
                 for k in ("search", "episode_summary")}}
    transcript = initial_messages(engine.context, state())
    stats["initial_context_bytes"] = wire_size(transcript)
    tools = engine.tools
    offered = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
    parent = engine.trace.event("harness_started", {}, stats)
    transport = PhysicalRequests(engine, adapter, provider, cfg, stats, deadline, parent, pacing or RequestPacing())
    memory = EpisodeMemory(engine, max_context_bytes=policy["max_context_bytes"]) if policy["enabled"] else None
    tracker = ProgressTracker(policy) if memory else None
    if memory:
        engine.files.json("agent/hypotheses.json", {"episodes": []})
    summary_limit = max(1, max_calls // 10)
    stats["summary_call_limit"] = summary_limit if memory else 0
    cache, previous = {}, []
    episode, last_search = 1, None
    trigger = None
    grace = False
    disabled_reason = None
    transitions = []
    episode_turns = 0
    reminded_to_continue = False

    def archive(status, boundary_state=None):
        engine.files.json("agent/messages.json", previous + transcript)
        if memory:
            folder = Path("agent/episodes") / f"{episode:03}"
            engine.files.json(folder / "messages.json", transcript)
            engine.files.json(folder / "progress.json", tracker.turns)
            engine.files.json(folder / "episode.json", {"episode_id": episode, "status": status, **target.metadata(),
                "first_search_call": transport.first_search.get(episode), "last_search_call": last_search,
                "trigger": trigger, "transitions": transitions, "state": boundary_state or state()})

    def restart_blocker():
        live = state()
        if disabled_reason:
            return disabled_reason
        if engine.complete or live.get("remaining_cases", 1) <= 0:
            return "no_search_capacity"
        if live["remaining_physical_requests"] < max(3, policy["min_remaining_calls"]):
            return "call_reserve"
        if deadline - max(time.monotonic(), transport.pacing.earliest) < policy["min_remaining_seconds"]:
            return "wall_reserve"
        if stats["summary_calls"] >= summary_limit or stats["restart_attempts"] >= summary_limit:
            return "summary_overhead"
        return None

    def skip(cause):
        counts = stats["restart_skips"]
        counts[cause] = counts.get(cause, 0) + 1
        transitions.append({"decision": "skipped", "reason": cause, "at_call": stats["llm_calls"], "trigger": trigger})

    def search_request(number):
        live = state()
        messages, history = request_view(transcript, live, adapter.provider)
        choice = "auto"
        if (live["pending_count"] and "verify_candidates" in offered
                and (number == max_calls or grace or history["last_search_without_progress"]
                     or target.focus and episode not in target.target_episodes)):
            choice = {"type": "function", "function": {"name": "verify_candidates"}}
        return messages, {"tools": tools, "tool_choice": choice}, history

    reason = "cancelled"
    try:
        if isinstance(provider, ChatCompletions) and max_calls and not engine.complete:
            try:
                provider.load_key()
            except ProviderError as exc:
                stats["diagnostic"] = str(exc)
                reason = "provider_error"
                return stats
        while True:
            closing_state = None
            if target.eligible(trigger, grace, tracker) and not disabled_reason and core.open_targets:
                # The detector and verification grace finished in general mode.
                # Only now can the next phase spend its separate allowance.
                closing_state = state()
                now = time.monotonic()
                target.switch = {"calls": stats["llm_calls"], "cases": len(core.cases),
                                 "seconds": now - started, "episode_id": episode, "reason": trigger["reason"]}
                max_calls = stats["llm_calls"] + target.config["max_calls"]
                deadline = now + target.config["task_seconds"]
                engine.set_search_limits(len(core.cases) + target.config["max_cases_per_task"], deadline)
                stats["max_calls"] = max_calls
                transport.deadline = deadline
                summary_limit += max(1, target.config["max_calls"] // 3)
                stats["summary_call_limit"] = summary_limit
            if engine.complete or stats["llm_calls"] >= max_calls:
                reason = getattr(engine, "stop_reason", "complete") if engine.complete else "llm_call_budget"
                break
            if time.monotonic() >= deadline:
                reason = "wall_budget"
                break
            if trigger is not None and not grace:
                if not target.switch and trigger["reason"] == "invalid_tool_arguments" and memory.entries:
                    previous_episode = memory.entries[-1]
                    if (previous_episode["trigger"]["reason"] == trigger["reason"]
                            and not any(turn["new_inputs"] or turn["signals"] for turn in tracker.turns)):
                        reason = "repeated_invalid_tool_arguments"
                        transitions.append({"decision": "stopped", "reason": reason, "trigger": trigger})
                        break
                unavailable = restart_blocker()
                if unavailable and not target.switch:
                    skip(unavailable)
                    trigger = None
                else:
                    next_focus = target.next_focus(core.open_targets) if target.switch else None
                    summary_focus = target.focus or next_focus
                    transport.focus = summary_focus
                    stats["restart_attempts"] += 1
                    boundary = {"episode_id": episode, "transcript": transcript, "trigger": trigger,
                                "first_call": transport.first_search[episode], "last_call": last_search}
                    def summary_request(_):
                        return memory.summary_messages(**boundary, state=state(summary_focus), focus=summary_focus), {}, None
                    before_summary = stats["llm_calls"]
                    try:
                        if unavailable:
                            # Spend the final requests on experiments or pending checks.
                            reply, summary_call, error = None, None, unavailable
                        else:
                            reply, summary_call, error, _ = transport.ask("episode_summary", episode, summary_request,
                                reserve=2, summary_limit=summary_limit)
                    except KeyboardInterrupt:
                        attempted = stats["llm_calls"] if stats["llm_calls"] > before_summary else None
                        transitions.append({"decision": "stopped", "reason": "cancelled", "summary_call": attempted})
                        raise
                    if reply is not None and sanitize([reply.tool_calls, reply.text], environment_secrets()) != [reply.tool_calls, reply.text]:
                        reply, error = None, "sensitive_response"
                    try:
                        entry = memory.record(**boundary, state=closing_state or state(), summary_call=summary_call, reply=reply, error=error)
                    except HandoffContextError as exc:
                        stats["last_handoff_diagnostic"] = sanitize(str(exc), environment_secrets())
                        if error in ("insufficient_quota", "wall_budget"):
                            reason = error
                            break
                        disabled_reason = "handoff_unavailable"
                        if target.switch:
                            reason = disabled_reason
                            break
                        skip(disabled_reason)
                        trigger = None
                        continue
                    if entry["fallback"]:
                        stats["summary_fallbacks"] += 1
                        counts = stats["fallback_reasons"]
                        cause = entry.get("fallback_reason") or "unspecified"
                        counts[cause] = counts.get(cause, 0) + 1
                    if error in ("insufficient_quota", "wall_budget"):
                        transitions.append({"decision": "stopped", "reason": error, "summary_call": summary_call})
                        reason = error
                        break
                    try:
                        fresh = memory.restart_messages(state=state(next_focus), trigger=trigger, focus=next_focus)
                    except HandoffContextError as exc:
                        stats["last_handoff_diagnostic"] = sanitize(str(exc), environment_secrets())
                        disabled_reason = "restart_context_budget" if str(exc).startswith("context_budget") else "handoff_unavailable"
                        if target.switch:
                            reason = "context_budget" if disabled_reason == "restart_context_budget" else disabled_reason
                            break
                        skip(disabled_reason)
                        trigger = None
                    else:
                        if not target.switch and deadline - max(time.monotonic(), transport.pacing.earliest) < policy["min_remaining_seconds"]:
                            skip("wall_reserve_after_summary")
                            trigger = None
                        else:
                            transitions.append({"decision": "prepared", "summary_call": summary_call,
                                                "fallback": entry["fallback"], "next_episode": episode + 1,
                                                "next_focused_target": next_focus})
                            archive("closed_for_restart", closing_state)
                            previous.extend(transcript)
                            transcript = fresh
                            episode += 1
                            if next_focus:
                                target.choose(next_focus)
                                transport.focus = next_focus
                            episode_turns = 0
                            reminded_to_continue = False
                            cache, transitions = {}, []
                            tracker.reset()
                            stats["restart_contexts_prepared"] += 1
                            trigger, last_search = None, None
            before = state()
            reply, number, failure, event = transport.ask("search", episode, search_request)
            if number is not None:
                last_search = number
            if failure:
                if (failure == "context_budget" and tracker and tracker.search_turns and not restart_blocker()
                        and not grace):
                    trigger = tracker.trigger("context_budget", before.get("open_targets", []), [number])
                    continue
                reason = failure
                break
            was_grace = grace
            target.received(episode, number)
            episode_turns += 1
            try:
                wire_size([reply.tool_calls, reply.text])
                if sanitize([reply.tool_calls, reply.text], environment_secrets()) != [reply.tool_calls, reply.text]:
                    raise ValueError("sensitive model response")
                if reply.finish_reason == "stop" and not reply.tool_calls and reply.text and reply.text.strip():
                    transcript.append({"role": "assistant", "content": reply.text})
                    if was_grace:
                        grace = False
                        archive("active")
                        continue
                    if before["pending_count"] and number < max_calls and not stats["finish_reminders"]:
                        stats["finish_reminders"] += 1
                        transcript.append({"role": "user", "content":
                            "Open targets have pending candidates. Check the current state and use "
                            "verify_candidates before finishing if the evidence permits."})
                        archive("active")
                        continue
                    if target.enabled and tracker and number < max_calls:
                        if (tracker.turns and not restart_blocker()) or (target.focus and (tracker.turns or reminded_to_continue)):
                            trigger = tracker.trigger("model_finished", before["open_targets"], [number])
                            grace = bool(before["pending_count"]) and not was_grace
                            archive("active")
                            continue
                        if not reminded_to_continue:
                            reminded_to_continue = True
                            transcript.append({"role": "user", "content": "There are still open submissions. "
                                               "Use a new valid experiment or verify pending evidence."})
                            archive("active")
                            continue
                    reason = "model_finished"
                    break
                calls = validate_turn(reply)
            except (ValueError, RecursionError) as exc:
                stats["protocol_errors"] += 1
                engine.trace.event("tool_protocol_error", {"call_id": number}, {"error": str(exc)}, parent_id=event)
                transcript.append({"role": "user", "content": str(exc) + ". Use one complete native function call."})
                if was_grace:
                    grace = False
            else:
                actions = execute_turn(engine, transcript, calls, reply.text, number, event, cache, stats,
                                       deadline, offered, episode, tracker is not None, target.metadata() if target.enabled else {})
                if tracker:
                    after = state()
                    all_open = getattr(getattr(engine, "engine", None), "open_targets", after.get("open_targets", []))
                    detected = tracker.observe(number, actions, before, after, all_open)
                    if target.focus:
                        confirmed = [r["target"] for a in actions for r in a["verification"]
                                     if r.get("status") == "locally_verified_under_generated_check"]
                        tracker.turns[-1]["focused_confirmations"] = [a for a in confirmed if a == target.focus]
                        tracker.turns[-1]["incidental_confirmations"] = [a for a in confirmed if a != target.focus]
                    if target.focus and detected and (target.focus not in detected["targets"]
                            or target.focus in tracker.turns[-1]["signal_targets"]):
                        detected = None
                    if was_grace:
                        grace = False
                        outcomes = tracker.turns[-1]["signals"]
                        if outcomes.get("newly_verified") or not after["pending_count"] and outcomes:
                            transitions.append({"decision": "resolved_by_verification", "at_call": number})
                            trigger = None
                    else:
                        trigger = detected
                        if (trigger and after["pending_count"] and "verify_candidates" in offered
                                and (trigger["reason"] == "invalid_tool_arguments" or not restart_blocker()
                                     or number < max_calls and target.eligible(trigger, False, tracker))):
                            grace = True
                            stats["pending_verification_graces"] += 1
                            transitions.append({"decision": "verify_first", "at_call": number, "trigger": trigger})
            if target.focus and core.open_targets:
                rotation = None
                if target.focus not in core.open_targets:
                    rotation = "target_closed"
                elif episode_turns >= target.config["max_episode_turns"]:
                    rotation = "target_episode_limit"
                if rotation:
                    trigger = tracker.trigger(rotation, core.open_targets, [number])
                    grace = (rotation != "target_closed" and not was_grace and bool(state()["pending_count"])
                             and episode_turns == target.config["max_episode_turns"])
            archive("active")
    except Failure as exc:
        reason = exc.status
        stats["diagnostic"] = sanitize(str(exc), environment_secrets())
        if reason != "wall_budget":
            raise
    except Exception as exc:
        reason = "harness_error"
        stats["diagnostic"] = sanitize(str(exc), environment_secrets())
        raise
    finally:
        archive(reason)
        stats.update(stop_reason=reason, wall_time_seconds=time.monotonic() - started)
        if target.enabled:
            stats["target_search"] = target.report(reason, stats["llm_calls"], len(core.cases), stats["wall_time_seconds"])
        engine.files.json("agent/summary.json", stats)
        engine.trace.event("harness_finished", {}, stats, parent_id=parent)
    return stats
