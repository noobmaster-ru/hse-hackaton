#!/usr/bin/env python3
"""Offline follow-up on unresolved contest solutions using the tested family catalog."""
import argparse
from collections import Counter
from dataclasses import replace
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import configuration
from harness.runtime.trace import Trace
from harness.contracts import contract_for
from harness.dataset import TaskSet
from harness.engine import ExperimentEngine


def read(path):
    return json.loads(path.read_bytes())


def audit_prior(folder, record):
    """Reconstruct charged candidate budgets from append-only input origins, including shrinks."""
    shared = 0
    targets = Counter()
    hashes = set()
    for path in sorted((folder / "observations").glob("*/origin.json")):
        case = read(path)
        digest = case["sha256"]
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError(f"missing input digest at {path}")
        hashes.add(digest)
        if case.get("target") is None:
            shared += 1
        else:
            targets[case["target"]] += 1
    # Charge the larger count if an interrupted run published only part of its state.
    shared = max(shared, record.get("shared_inputs", 0))
    for target, n in record.get("target_inputs", {}).items():
        targets[target] = max(targets[target], n)
    if shared + sum(targets.values()) > len(hashes):
        raise ValueError("prior observations incomplete; cannot exclude all previously charged inputs")
    elapsed = record.get("agent", {}).get("wall_time_seconds")
    log = folder / "events.jsonl"
    if log.exists():
        first = last = None
        with log.open() as stream:
            for line in stream:
                stamp = datetime.fromisoformat(json.loads(line)["timestamp"])
                first = stamp if first is None else min(first, stamp)
                last = stamp if last is None else max(last, stamp)
        if first is not None and last > first:
            elapsed = max(elapsed or 0, (last - first).total_seconds())
    if elapsed is None or elapsed < 0:
        raise ValueError("missing reliable prior task duration")
    return shared, dict(targets), hashes, elapsed


def open_ids(rows):
    return [key for key, row in rows.items() if row["status"] in ("open", "inconclusive") or
            (row["status"] != "verified" and not row.get("observations"))]


def schedule(engine, family_names, target_caps):
    """Cycle across families and scales before increasing samples in a family."""
    if not engine.check_contract()["ok"]:
        return "contract_controls_failed"
    families = sorted(family_names)
    if not families:
        return "no_catalog_families"
    sequence = [(family, scale) for scale in (1, 10, 100) for family in families]
    groups = [None, *sorted(target_caps)]
    campaign = 0
    for target in groups:
        limit = engine.max_shared if target is None else target_caps[target]
        misses = 0
        sequence_index = 0
        while True:
            if time.monotonic() >= engine.deadline:
                return "wall_budget"
            if engine.complete:
                return "case_budget" if engine.case_budget_exhausted else "complete"
            if target is not None and engine.solutions[target]["status"] != "open":
                break
            used = engine.shared if target is None else engine.target_counts[target]
            if used >= limit:
                break
            # A fixed small batch gives each profile a turn before a quota runs out.
            family, scale = sequence[sequence_index % len(sequence)]
            count = min(4, limit - used)
            seed = 17011 + campaign
            result = engine.run_family(family, seed=seed, scale=scale, count=count, target=target)
            campaign += 1
            sequence_index += 1
            misses = 0 if result["tested"] else misses + 1
            if misses >= len(sequence) * 3:
                break
    return "case_budget" if engine.case_budget_exhausted else "families_exhausted"


def catalog_task(pid, prior, live, dataset, out, cfg, budgets, factory=None, selected=None):
    start = time.monotonic()
    source = live / "tasks" / pid
    files = Artifacts(out / "tasks" / pid)
    files.root.mkdir(parents=True)
    trace = Trace(f"catalog-{pid}", files.root, cfg)
    old_rows = prior["solutions"]
    pending = open_ids(old_rows)
    result = {"problem_id": pid, "targets": pending, "original_status": {sid: x["status"] for sid,x in old_rows.items()},
              "llm_calls": 0, "status": "completed", "solutions": {}, "shared_inputs": 0,
              "target_inputs": {}, "unique_inputs": 0, "reference_executions": 0,
              "submission_executions": 0, "verification_pairs": 0,
              "prior": {"shared_inputs": prior.get("shared_inputs", 0),
                        "target_inputs": prior.get("target_inputs", {}),
                        "llm_calls": prior.get("llm_calls")}}
    engine = None
    reason = "no_open_targets"
    try:
        if pending:
            shared, targeted, hashes, elapsed = audit_prior(source, prior)
            result["prior"].update(shared_inputs=shared, target_inputs=targeted,
                                   excluded_hashes=len(hashes), wall_seconds=elapsed)
            remaining = max(0, min(600, budgets["task_seconds"]) - elapsed)
            max_shared = max(0, budgets["shared_cases"] - shared)
            caps = {sid: max(0, budgets["target_cases"] - targeted.get(sid, 0)) for sid in pending}
            result["remaining_at_start"] = {"shared_inputs": max_shared, "target_inputs": caps, "wall_seconds": remaining}
            if time.monotonic() >= start + remaining:
                reason = "wall_budget"
            elif not max_shared and not any(caps.values()):
                reason = "case_budget"
            else:
                task = TaskSet.load(dataset / pid, cfg, selected)
                if set(task.submissions) != set(old_rows) or not task.contract_id:
                    raise ValueError("catalog problem identity or submission list disagrees with prior run")
                # Verify source identity without reading any prior counterexample or answer.
                if (source / "input/statement.md").read_bytes() != task.statement:
                    raise ValueError("statement identity changed")
                for sid, prog in {"reference": task.reference, **task.submissions}.items():
                    if (source / "input" / f"{sid}.{prog.language}").read_bytes() != prog.source:
                        raise ValueError(f"source identity changed: {sid}")
                task = replace(task, submissions={sid: task.submissions[sid] for sid in pending})
                contract = contract_for(task.contract_id)
                task.save(files)
                engine = ExperimentEngine(task, cfg, files, trace, contract=contract, max_shared=max_shared,
                                          max_target=budgets["target_cases"], target_limits=caps,
                                          exclude_sha256=hashes, deadline=start+remaining,
                                          **({"factory": factory} if factory else {}))
                with engine:
                    reason = schedule(engine, contract.describe()["families"], caps)
    except Exception as exc:
        reason = getattr(exc, "status", "infrastructure_error")
        result.update(status="completed" if reason == "wall_budget" else "error", diagnostic=str(exc))
    if engine:
        result.update(engine.report(reason))
    for sid in pending:
        result["solutions"].setdefault(sid, {"status": old_rows[sid]["status"], "stop_reason": reason,
                                             "failure_type": None, "artifact": None})
    result.update(stop_reason=reason, elapsed_seconds=time.monotonic()-start)
    result["langfuse"] = trace.finish(result["status"])
    files.json("result.json", result)
    return result


def cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    live, dataset, out = (p.resolve() for p in (args.run, args.dataset, args.out))
    if any(out == p or p in out.parents for p in (live, dataset)):
        parser.error("--out must be a new directory outside the original run and dataset")
    original = read(live/"result.json")
    if original.get("status") in ("running", None):
        parser.error("--run must have a final result.json")
    cfg = configuration(live/"config.json", harness=True)
    cfg["tracking"]["langfuse"]["enabled"] = False
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = Artifacts(out)
    script = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    result = {"mode": "offline_catalog", "llm_calls": 0, "original_run": str(live), "original_id": original["run_id"],
              "script_sha256": script, "budgets": original["budgets"], "tasks": {}, "status": "running"}
    files.json("config.json", cfg)
    files.json("result.json", result)
    for pid, prior in original["tasks"].items():
        if not pid.isascii() or not pid.isdigit():
            raise ValueError("unsafe problem ID")
        t = catalog_task(pid, prior, live, dataset, out, cfg, original["budgets"],
                         selected=original.get("selected_submissions", {}).get(pid))
        result["tasks"][pid] = t
        files.json("result.json", result)
        print(json.dumps({"task": pid, "stop": t["stop_reason"], "new_verified": sum(
            v["status"]=="verified" for v in t["solutions"].values())}), flush=True)
    all_rows = [v for t in result["tasks"].values() for v in t["solutions"].values()]
    original_rows = [v for t in original["tasks"].values() for v in t["solutions"].values()]
    result["prior_verified"] = sum(v["status"]=="verified" for v in original_rows)
    result["new_verified"] = sum(v["status"]=="verified" for v in all_rows)
    result["combined_verified"] = result["prior_verified"] + result["new_verified"]
    result["status"] = "completed_with_errors" if any(t["status"]=="error" for t in result["tasks"].values()) else "completed"
    files.json("result.json", result)
    return int(result["status"]!="completed")


if __name__ == "__main__":
    sys.exit(cli())
