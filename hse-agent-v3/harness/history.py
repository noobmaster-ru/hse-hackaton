"""Keep one authoritative state and complete native turns in the provider view."""
import json


HISTORY_BYTES = 20 * 1024


def wire_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def request_view(transcript, state, provider):
    # Replacing a snapshot only in the wire view preserves the original tool
    # observations and replay provenance on disk. Both routes keep the task message.
    messages = list(transcript)
    task = json.loads(messages[1]["content"])
    task["state"] = state
    messages[1] = {"role": "user", "content": json.dumps(task, ensure_ascii=False, allow_nan=False)}
    for index in range(2, len(messages)):
        message = messages[index]
        if message["role"] == "tool":
            result = json.loads(message["content"])
            result.pop("state", None)
            if index == len(messages) - 1 and state["pending_count"]:
                result["next_action"] = ("Call verify_candidates with {} to check the recommended batch."
                    if state.get("checker_ready") else
                    "Call verify_candidates with python_code for the task checker to check the recommended batch.")
            messages[index] = {**message, "content": json.dumps(result, ensure_ascii=False, allow_nan=False)}
    if provider == "hse":
        return hse_view(messages)
    return messages, None


def hse_view(messages, budget=HISTORY_BYTES):
    history = messages[2:]
    metadata = {"full_dynamic_bytes": wire_size(history), "budget_bytes": budget, "omitted_groups": 0}
    if metadata["full_dynamic_bytes"] <= budget:
        return list(messages), {**metadata, "sent_dynamic_bytes": metadata["full_dynamic_bytes"]}

    groups = []
    for message in history:
        if message["role"] != "tool":
            groups.append([])
        groups[-1].append(message)
    # A group consists of a complete assistant+tools turn or a protocol-repair message.
    recent = []
    cut = len(groups)
    while cut and wire_size(groups[cut - 1] + recent) <= budget - 2048:
        cut -= 1
        recent = groups[cut] + recent

    facts = []
    for group in reversed(groups[:cut]):
        for message in reversed(group):
            if message["role"] != "tool":
                continue
            result = json.loads(message["content"])
            fact = {k: result[k] for k in ("status", "tested", "duplicates", "error") if k in result}
            checked = [r["candidate_id"] for r in result.get("results", []) if "candidate_id" in r]
            if checked:
                fact["checked_candidate_ids"] = checked
            if fact and wire_size(fact) < 1400:
                facts.insert(0, fact)
            if len(facts) >= 3:
                break
        if len(facts) >= 3:
            break
    while True:
        summary = {"omitted_turns": cut, "last_recorded_observations": facts}
        view = [{"role": "user", "content": json.dumps(summary, ensure_ascii=False)}, *recent]
        if not facts or wire_size(view) <= budget:
            break
        facts.pop(0)
    return [*messages[:2], *view], {**metadata, "sent_dynamic_bytes": wire_size(view), "omitted_groups": cut}
