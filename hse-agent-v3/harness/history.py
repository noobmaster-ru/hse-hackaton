"""HSE request view of the complete, locally retained tool transcript."""
import json


HISTORY_BYTES = 20 * 1024
RECENT_GROUPS = 4


def wire_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def facts(obj, keys, max_field=512):
    # Omit oversized fields as a whole. Truncating an observation ID or a
    # numeric value could point the model to a different experiment.
    if not isinstance(obj, dict):
        return {}
    return {key: obj[key] for key in keys if key in obj and wire_size(obj[key]) <= max_field}


RESULT_FIELDS = ("family", "family_id", "generator_id", "status", "tested", "invalid", "duplicates", "open",
                 "verified", "reference_issues", "verdict_counts", "shared_remaining", "target",
                 "ok", "error", "registered", "version", "sha256", "validation_inconclusive", "validation_diagnostic", "selected", "original", "coverage", "first_call", "invalid_example", "next")


def replayed_disagreements(result):
    diagnostics = {}
    families = result.get("families")
    for row in [result, *(families if isinstance(families, list) else [])]:
        if not isinstance(row, dict):
            continue
        example = row.get("example", row)
        if not isinstance(example, dict):
            continue
        for sid, outcome in example.get("outcomes", {}).items():
            replay = outcome.get("diagnostic_replay", {})
            if replay.get("status") == "reproduced_reference_disagreement":
                evidence = facts(replay, ("status", "case_id", "verification"))
                for role in ("reference", sid):
                    streams = facts(example.get(role), ("stdout",), max_field=128)
                    if streams:
                        evidence[role] = streams
                diagnostics[sid] = evidence
    return diagnostics


def observation(call, message, path):
    fn = call["function"]
    summary = {"tool_call_id": call["id"], "name": fn["name"], "artifact": path}
    try:
        inputs = json.loads(fn["arguments"])
    except (ValueError, RecursionError):
        inputs = {}
    summary.update(facts(inputs, ("target", "id", "family", "families", "count", "count_per_family",
                                  "scale", "seed", "name")))
    result = json.loads(message["content"])
    summary["result"] = facts(result, RESULT_FIELDS)
    if isinstance(result, dict):
        diagnostics = replayed_disagreements(result)
        if diagnostics:
            summary["reproduced_disagreements"] = diagnostics
        example = result.get("example", result)
        if isinstance(example, dict):
            summary["result"].update(facts(example.get("case"), ("id", "sha256", "reference_resources")))
            if isinstance(example.get("outcomes"), dict):
                summary["result"]["outcomes"] = {sid: facts(row, ("status", "ambiguity", "outputs_equal_tokens", "resources"))
                                                 for sid, row in example["outcomes"].items()}
        if isinstance(result.get("families"), list):
            summary["result"]["families"] = [facts(row, RESULT_FIELDS) for row in result["families"]]
    return summary


def groups_of(messages):
    groups = []
    for index in range(2, len(messages)):
        message = messages[index]
        if message["role"] == "assistant" or not groups:
            groups.append([])
        groups[-1].append(index)
    return groups


def tool_records(messages, group, paths):
    first = messages[group[0]]
    calls = {call["id"]: call for call in first.get("tool_calls", [])}
    for i in group[1:]:
        message = messages[i]
        if message["role"] == "tool":
            yield i, observation(calls[message["tool_call_id"]], message, paths[i])


def preview_latest(messages, group, paths, available):
    recent = [messages[i] for i in group]
    if wire_size(recent) <= available:
        return recent, []
    previews = []
    # Keep the latest requested source intact. Batch outputs have an exact
    # local artifact plus compact factual summaries; start with the largest.
    records = sorted(tool_records(messages, group, paths),
                     key=lambda item: len(messages[item[0]]["content"]), reverse=True)
    for i, record in records:
        if record["name"] == "read_submission":
            continue
        content = json.dumps({"preview": "Recorded fields only; full tool output in artifact",
                              **record}, ensure_ascii=False)
        if len(content.encode()) >= len(messages[i]["content"].encode()):
            continue
        recent[i - group[0]] = {**messages[i], "content": content}
        previews.append(record["tool_call_id"])
        if wire_size(recent) <= available:
            break
    return recent, previews


def hse_view(messages, paths, budget=HISTORY_BYTES):
    groups = groups_of(messages)
    original = wire_size(messages[2:])
    metadata = {"budget_bytes": budget, "full_dynamic_bytes": original,
                "archive": "agent/messages.json", "omitted_groups": 0, "preview_tool_ids": []}
    if not groups or len(groups) <= RECENT_GROUPS and original <= budget:
        return list(messages), {**metadata, "sent_dynamic_bytes": original}

    # A group contains the original assistant call(s), every matching tool
    # result, and any subsequent protocol-repair instruction.
    available = budget - 4096 if len(groups) > 1 else budget
    start = len(groups) - 1
    recent, previews = preview_latest(messages, groups[start], paths, available)
    while start > 0 and len(groups) - start < RECENT_GROUPS:
        before = [messages[i] for i in groups[start - 1]]
        if wire_size(before + recent) > available:
            break
        recent = before + recent
        start -= 1

    if start:
        brief = {"summary": "Selected facts from older harness tool turns. Full transcript in agent/messages.json.",
                 "omitted_groups": start, "recent_observations": []}
        # Count the JSON escaping of the summary as it appears on the wire.
        def summary_message():
            return {"role": "user", "content": json.dumps(brief, ensure_ascii=False)}

        summary_budget = max(256, min(4096, budget - wire_size(recent) - 2))
        records = [record for group in groups[:start] for _, record in tool_records(messages, group, paths)]
        # Retain a saved witness even when its original screen is too large
        # for the digest or many later matching experiments have occurred.
        saved = {}
        for record in reversed(records):
            for sid, evidence in record.pop("reproduced_disagreements", {}).items():
                if sid not in saved:
                    saved[sid] = evidence
                    brief["reproduced_disagreements"] = saved
                    if wire_size(summary_message()) > summary_budget:
                        del saved[sid]
        for record in reversed(records):
            brief["recent_observations"].insert(0, record)
            if wire_size(summary_message()) > summary_budget:
                brief["recent_observations"].pop(0)
        recent.insert(0, summary_message())
    sent = wire_size(recent)
    metadata.update(omitted_groups=start, preview_tool_ids=previews, sent_dynamic_bytes=sent)
    if sent > budget:
        metadata["budget_exception"] = "Retained latest complete call envelope, tool IDs and requested source"
    return [*messages[:2], *recent], metadata
