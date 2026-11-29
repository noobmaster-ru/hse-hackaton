"""Bound the serialized provider body while keeping native groups and source records intact."""
import json

from .handoff import HandoffContextError, deduplicate_notes, digest_episode, digest_memory, failure_sample
from .history import message_groups, wire_size


def summarized_group(group):
    observations = []
    comments = []
    for message in group:
        if message["role"] == "tool":
            result = json.loads(message["content"])
            short = {k: v for k, v in result.items() if k in (
                "status", "error", "reason", "tested", "duplicates", "reference_issues", "requested", "returned",
                "new_unique_inputs", "reference_successes", "executed_target_pairs", "reference_failures")}
            if result.get("reference_failure_samples"):
                short["reference_failure_example"] = failure_sample(result["reference_failure_samples"][0])
            short["tool_call_id"] = message["tool_call_id"]
            if result.get("results"):
                short["checks"] = [{k: row[k] for k in ("candidate_id", "target", "status") if k in row}
                                   for row in result["results"]]
            observations.append(short)
        elif message.get("content"):
            comments.append(message["content"])
    return {"observations": observations, "notes": comments}


def smaller_views(request):
    messages = request["messages"]
    task = json.loads(messages[1]["content"])
    groups = message_groups(messages[2:])
    # Deduplication is exact. Use explicit references where provenance matters.
    if "episode_memory" in task:
        deduplicate_notes(task["episode_memory"])
    seen = set()
    unique = []
    for group in groups:
        key = json.dumps(group, ensure_ascii=False, sort_keys=True)
        if key not in seen:
            unique.append(group)
            seen.add(key)

    def body(history):
        task_message = {**messages[1], "content": json.dumps(task, ensure_ascii=False, allow_nan=False)}
        return {**request, "messages": [messages[0], task_message, *history]}

    yield body([m for group in unique for m in group]), "deduplicated"
    if "episode_memory" in task:
        task["episode_memory"] = digest_memory(task["episode_memory"])
    if "completed_episode" in task and "facts" in task["completed_episode"]:
        task["completed_episode"] = digest_episode(task["completed_episode"])
    for keep in (2, 0):
        cut = max(0, len(unique) - keep)
        summaries = [summarized_group(group) for group in unique[:cut]]
        if summaries:
            task["prior_turns"] = summaries
        yield body([m for group in unique[cut:] for m in group]), "digest_recent" if keep else "digest_all"


def fit_request(request, cap, *, rejected_bytes=None):
    size = wire_size(request)
    if size <= cap and rejected_bytes is None:
        return request, size, "full"
    smallest = size
    for view, mode in smaller_views(request):
        reduced = wire_size(view)
        if reduced >= smallest:
            continue
        smallest = reduced
        # A provider rejection must produce a genuinely different representation.
        if reduced <= cap and (rejected_bytes is None or reduced < rejected_bytes):
            return view, reduced, mode
    raise HandoffContextError(f"context_budget: smallest complete request with retained evidence is {smallest} bytes; "
                              f"effective limit {cap} bytes")
