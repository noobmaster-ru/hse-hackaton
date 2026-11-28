"""Aggregate transport, sandbox and verification costs from a closed v4 run."""
import argparse
from collections import Counter
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


def measured(records, field):
    values = [row[field] for row in records if isinstance(row.get(field), (float, int))]
    return {"known_sum": round(sum(values), 9) if values else None,
            "known": len(values), "unknown": len(records) - len(values)}


def requests_summary(records):
    usage = [row.get("usage") or {} for row in records]
    return {"physical": len(records), "retry_requests": sum(r.get("retry_of") is not None for r in records),
            "forced_verify": sum(r.get("forced_tool") == "verify_candidates" for r in records),
            "http": dict(Counter(str(r.get("http_status")) for r in records)),
            "finish_reason": dict(Counter(str(r.get("finish_reason")) for r in records)),
            "transport_status": dict(Counter(r["status"] for r in records)),
            "request_bytes": measured(records, "request_bytes"),
            "archived_response_bytes": measured(records, "response_bytes"),
            "duration_seconds": measured(records, "duration_seconds"),
            "usage": {key: measured(usage, key) for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cost")}}


def calculate(root):
    result = read(root / "result.json")
    if result["status"] == "running":
        raise ValueError("Analysis requires a closed run")
    rows = []
    for metadata_file in sorted(root.glob("tasks/*/agent/calls/*/metadata.json")):
        row = read(metadata_file)
        response_file = metadata_file.with_name("response.json")
        if response_file.is_file():
            row["response_bytes"] = response_file.stat().st_size
            envelope = read(response_file)
            usage = envelope.get("usage") if isinstance(envelope, dict) else None
            if isinstance(usage, dict):
                row["usage"] = {**(row.get("usage") or {}), **usage}
        rows.append(row)
    if len(rows) != result["llm_calls"]:
        raise ValueError("Physical request count does not match saved metadata")
    stable = ("format", "run_id", "source_sha256", "config_sha256", "route", "model", "started_at",
              "finished_at", "elapsed_seconds", "status", "stop_reason", "planned_pairs", "processed_pairs",
              "executed_pairs", "tasks_reaching_search", "raw_candidate_pairs", "locally_verified_pairs",
              "pending_count", "pairs_with_verification_attempt", "verification_pairs", "unique_inputs",
              "reference_executions", "submission_executions", "helper_executions", "execution_counts", "milestones")
    out = {key: result.get(key) for key in stable}
    out["provider"] = {kind: requests_summary([row for row in rows if row["request_kind"] == kind])
                       for kind in ("search", "episode_summary")}
    out["all_requests"] = requests_summary(rows)
    out["tasks"] = {}
    for task_id, task in result["tasks"].items():
        folder = root / "tasks" / task_id
        checks = [read(p) for p in folder.glob("verification/*/attempt-*/summary.json")]
        executions = [read(p) for p in folder.glob("observations/*/*/execution.json")]
        costs = measured(executions, "cpu_seconds")
        agent = task.get("agent") or {}
        out["tasks"][task_id] = {"cpu_search_seconds": costs, "elapsed_seconds": task.get("elapsed_seconds"),
            "stop": task.get("stop_reason"), "calls": task.get("llm_calls"), "inputs": task.get("unique_inputs"),
            "pending": task.get("pending_count"), "candidate_checks": dict(Counter(x["status"] for x in checks)),
            "fallbacks": agent.get("summary_fallbacks"), "protocol_errors": agent.get("protocol_errors"),
            "argument_errors": agent.get("argument_errors"), "tool_errors": agent.get("tool_errors")}
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    print(json.dumps(calculate(args.run), indent=2, ensure_ascii=False, allow_nan=False))
