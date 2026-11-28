"""Keep one authoritative state and complete native turns in the provider view."""
import json


HISTORY_BYTES = 20 * 1024


def wire_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


EXACT_SEARCH_REPEATS = {"duplicate_input", "duplicate_generator"}
NO_NEW_CASES = EXACT_SEARCH_REPEATS | {"no_new_inputs"}


def message_groups(history):
    groups = []
    for message in history:
        if message["role"] != "tool":
            groups.append([])
        groups[-1].append(message)
    return groups


def request_view(transcript, state, provider):
    # The archived transcript stays exact. Suppress only complete, historical
    # groups in which each native action was an already executed search.
    task = {**json.loads(transcript[1]["content"]), "state": state}
    messages = [transcript[0], {"role": "user", "content": json.dumps(task, ensure_ascii=False, allow_nan=False)}]
    groups = message_groups(transcript[2:])
    omitted = 0
    last_empty = False
    for index, group in enumerate(groups):
        latest = index == len(groups) - 1
        results = [json.loads(m["content"]) for m in group if m["role"] == "tool"]
        statuses = {r.get("status") for r in results}
        if not latest and statuses and statuses <= EXACT_SEARCH_REPEATS:
            omitted += 1
            continue
        last_empty = latest and bool(statuses) and statuses <= NO_NEW_CASES
        it = iter(results)
        for message in group:
            if message["role"] == "tool":
                result = next(it)
                result.pop("state", None)
                if latest and message is group[-1] and state["pending_count"]:
                    result["next_action"] = ("Call verify_candidates with {} to check the recommended batch."
                        if state.get("checker_ready") else
                        "Call verify_candidates with python_code for the task checker to check the recommended batch.")
                message = {**message, "content": json.dumps(result, ensure_ascii=False, allow_nan=False)}
            messages.append(message)

    if last_empty and not state["pending_count"]:
        messages.append({"role": "user", "content": (
            "The last search added zero inputs. Choose an open submission and compare a specific "
            "algorithmic decision with the statement or reference. Test a different legal hypothesis. "
            "For a family of cases, vary the relevant parameters in the generator itself. "
            "Repeating the same input or a generator that returns it gives no new evidence.")})
    metadata = {"omitted_duplicate_groups": omitted, "last_search_without_progress": last_empty}
    if provider == "hse":
        messages, bounded = hse_view(messages)
        metadata.update(bounded)
    return messages, metadata


def hse_view(messages, budget=HISTORY_BYTES):
    history = messages[2:]
    metadata = {"full_dynamic_bytes": wire_size(history), "budget_bytes": budget, "omitted_groups": 0}
    if metadata["full_dynamic_bytes"] <= budget:
        return list(messages), {**metadata, "sent_dynamic_bytes": metadata["full_dynamic_bytes"]}

    groups = message_groups(history)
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
