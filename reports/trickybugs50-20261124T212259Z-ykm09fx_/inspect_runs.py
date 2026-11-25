"""Summarize explicitly selected, same-experiment run directories without invoking workloads."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path


def load(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


def summarize(directories):
    counts = defaultdict(Counter)
    runs = {}
    containers = {}
    coverage = []
    token_usage = defaultdict(Counter)

    def container(run_id, context, observation):
        name = observation.get("container")
        if not name:
            return
        entry = containers.setdefault(name, {"run": run_id, "context": context, "observation": {}})
        if entry["run"] != run_id or entry["context"] != context:
            raise ValueError(f"conflicting ownership of container {name}")
        entry["observation"].update(observation)

    def program(run_id, context, sandbox):
        for phase in ("compile", "execute"):
            container(run_id, f"{context}.{phase}", sandbox.get(phase) or {})

    def validator(run_id, context, result):
        container(run_id, f"validator.{context}", result.get("observation") or {})

    for directory in directories:
        report = load(directory / "report.json")
        run_id = report.get("run_id", directory.name)
        if run_id in runs:
            raise ValueError(f"duplicate run {run_id}")
        if not report:
            coverage.append([run_id, "missing run report"])
        reference = load(directory / "reference" / "report.json")
        sb = report.get("sandbox") or {}
        final = report.get("status", "unknown")
        counts["pipeline_status"][final] += 1
        counts["submission_status"][sb.get("status", "no_result")] += 1
        counts["reference_status"][reference.get("status", "no_report")] += 1
        if report.get("error"):
            error = report["error"]
            counts["run_error_detail"][error.get("detail", error.get("type", "unknown"))] += 1
        if report.get("trace"):
            counts["trace_delivery"][report["trace"].get("status", "unknown")] += 1
        for name, stage in report.get("stages", {}).items():
            counts["final_stage_states"][f'{name}/{stage["status"]}'] += 1
        program(run_id, "submission", sb)
        program(run_id, "reference", reference)
        for kind, data in report.get("validation", {}).items():
            validator(run_id, kind, data)
        for draft in report.get("drafts", []):
            validator(run_id, "input", draft.get("validation") or {})
        counts["submission_jobs"][str(report.get("submission_jobs"))] += 1
        events = 0
        disposition = False
        event_path = directory / "events.jsonl"
        if event_path.is_file():
            with event_path.open("rb") as file:
                for line, raw in enumerate(file, 1):
                    try:
                        e = json.loads(raw)
                    except ValueError as error:
                        coverage.append([run_id, f"unreadable event line {line}: {error}"])
                        continue
                    if e.get("run_id") != run_id:
                        raise ValueError(f"event run ID mismatch: {event_path}, line {line}")
                    events += 1
                    name = e["name"]
                    data, out = e.get("input") or {}, e.get("output") or {}
                    disposition |= name == "run.disposition"
                    if e.get("kind") == "generation":
                        role = f'{name}/{data.get("validator_kind") or "candidate"}'
                        counts["llm_status"][f'{role}/{out.get("status", "unknown")}'] += 1
                        counts["finish_reason"][f'{role}/{out.get("finish_reason")}'] += 1
                        counts["prompt_fingerprint"][str(data.get("prompt_sha256"))] += 1
                        if out.get("error"):
                            counts["llm_error"][f'{role}/{out["error"]}'] += 1
                        usage = e.get("usage") or {}
                        token_usage[role]["calls"] += 1
                        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                            if isinstance(usage.get(key), int):
                                token_usage[role][key] += usage[key]
                                token_usage[role][f"{key}_measured_calls"] += 1
                    elif name == "validator.cache":
                        counts["validator_cache"][f'{data.get("kind")}/{out.get("status")}'] += 1
                    elif name == "validator.evaluation":
                        side = data.get("kind")
                        counts["validator_rounds"][f'{side}/accepted={out.get("accepted")}'] += 1
                        for label in ("mismatches", "label_errors", "findings"):
                            counts["review_items"][f"{side}/{label}"] += len(out.get(label) or [])
                    elif name in ("validator.fixture", "validator.fixture_label"):
                        side = data.get("kind")
                        validator(run_id, f"{side}.fixture", out.get("observed") or {})
                    elif name in ("input.check", "output.check"):
                        side = name.partition(".")[0]
                        validator(run_id, side, out)
                        counts["live_checks"][f'{side}/{out.get("status")}'] += 1
                    elif name == "sandbox.result":
                        program(run_id, "submission", out)
        else:
            coverage.append([run_id, "missing event journal"])
        if not disposition:
            coverage.append([run_id, "no run.disposition event"])
        inputs = report.get("inputs") or {}
        runs[run_id] = {"statement": (inputs.get("statement") or {}).get("sha256"),
                        "submission": (inputs.get("submission") or {}).get("sha256"),
                        "status": final, "submission_status": sb.get("status"),
                        "reference_status": reference.get("status"), "event_lines": events,
                        "started_epoch": report.get("created_at"), "pipeline_end_epoch": report.get("finished_at"),
                        "containers_named": 0, "containers_started_with_evidence": 0}

    for name, entry in containers.items():
        obs, ctx, run = entry["observation"], entry["context"], runs[entry["run"]]
        state = obs.get("docker_state") or {}
        stamp = state.get("StartedAt")
        started = bool(stamp and not stamp.startswith("0001-")) or obs.get("elapsed_seconds") is not None
        run["containers_named"] += 1
        run["containers_started_with_evidence"] += int(started)
        counts["named_containers"][ctx] += 1
        counts["start_evidence" if started else "start_unknown"][ctx] += 1
        for flag in ("oom_kill", "wall_timeout", "pids_exhausted", "stdout_truncated", "stderr_truncated", "oversized_binary"):
            counts["resource_flags"][f'{ctx}/{flag}/{obs.get(flag, "unobserved")}'] += 1
        counts["docker_oom_killed"][f'{ctx}/{state.get("OOMKilled", "unobserved")}'] += 1
        if obs.get("failure"):
            counts["sandbox_failures"][f'{ctx}/{obs["failure"]}'] += 1
        if obs.get("cleanup_error"):
            counts["cleanup_failures"][ctx] += 1
    return {"run_count": len(runs), "counts": counts, "llm_usage": token_usage,
            "coverage_issues": coverage, "runs": runs}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    args = parser.parse_args()
    for path in args.directories:
        if not path.is_dir():
            parser.error(f"missing run directory: {path}")
    print(json.dumps(summarize(args.directories), ensure_ascii=False, indent=2, sort_keys=True))
