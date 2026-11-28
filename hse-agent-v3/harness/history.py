"""Bound HSE's dynamic history, keeping task sources and complete native turns."""
import json


HISTORY_BYTES = 20 * 1024


def wire_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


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
            fact = {k: result[k] for k in ("status", "tested", "duplicates", "remaining_cases", "open_targets",
                                           "verified_targets", "error") if k in result}
            ids = [c.get("candidate_id", c.get("id")) for c in result.get("new_candidates", []) if isinstance(c, dict)]
            if ids:
                fact["candidate_ids"] = ids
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
