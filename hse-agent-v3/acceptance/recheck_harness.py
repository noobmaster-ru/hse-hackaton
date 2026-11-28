"""Audit the live run and re-execute one recorded input per solution with zero model calls."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness.runtime.artifacts import Artifacts
from harness.runtime.sandbox import Docker, Failure
from harness.batch import fingerprint
from harness.contracts import contract_for
from harness.dataset import TaskSet
from harness.execution import classify, perform, prepare


def read(path):
    return json.loads(path.read_bytes())


def ensure(value, message):
    if not value:
        raise ValueError(message)


def inspect_row(folder, sid, row, contract):
    expected = row.get("failure_type")
    target = folder / "solutions" / sid / "final_counterexample.in"
    if row["status"] == "verified":
        data = target.read_bytes()
        contract.validate(data)
        origin = folder / "observations" / row["case_id"]
        ensure(data == (origin / "input.txt").read_bytes(), "different search input")
        ensure(read(origin / "origin.json")["sha256"] == hashlib.sha256(data).hexdigest(), "wrong input hash")
        ensure(read(origin / sid / "comparison.json")["status"] == expected, "different search verdict")
        evidence = folder / row["verification"]
        result = read(evidence)
        checks = 3 if expected == "time_limit" else 1
        ensure(result["verified"] and len(result["observed"]) >= checks
               and all(x == expected for x in result["observed"]), "incomplete final verification")
        box = read(evidence.parent / "build/environment.json")["container_id"]
        for role in ("reference", sid):
            ensure(box != read(folder / "build" / role / "environment.json")["container_id"], "reused container")
        for i in range(1, len(result["observed"]) + 1):
            repeat = evidence.parent / str(i)
            ensure(data == (repeat / "input.txt").read_bytes(), "different verification input")
            ensure(read(repeat / "comparison.json")["status"] == expected, "different verification verdict")
            ref = read(repeat / "reference/execution.json")
            sub = read(repeat / "submission/execution.json")
            ensure(ref["container_id"] == sub["container_id"] == box and ref["status"] == "success",
                   "missing independent observation")
            if expected == "wrong_answer":
                decision = contract.judge(data, (repeat / "reference/stdout.txt").read_bytes(),
                                          (repeat / "submission/stdout.txt").read_bytes())
                ensure(sub["status"] == "success" and decision["status"] == expected, "semantic recheck failed")
            else:
                ensure(sub["status"] == expected, "execution evidence disagrees")
        return data, expected, "final"
    ensure(not target.exists() and bool(row.get("stop_reason")), "unverified input or missing stop reason")
    # One sample is a replay of an observation, not a proof of correctness over the domain.
    for p in sorted(folder.glob(f"observations/*/{sid}/comparison.json")):
        if read(p)["status"] == "match":
            return (p.parent.parent / "input.txt").read_bytes(), "match", "recorded_match"
    return contract.controls()[0][0], None, "control"


def recheck_one(task, sid, contract, data, files, cfg):
    with Docker(cfg["sandbox"], task.limits, time.monotonic() + 180) as box:
        files.json("environment.json", box.metadata)
        streams = {}
        for role, program in (("reference", task.reference), ("submission", task.submissions[sid])):
            try:
                prepare(box, role, program, files, Path("build") / role)
            except Failure as exc:
                return {"status": exc.status, "detail": str(exc)}
            streams[role] = perform(box, "run", role, program, data, files, Path(role))
        return classify(contract, data, streams["reference"], streams["submission"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--catalog", type=Path, help="optional offline completion with per-task reports")
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    live = read(args.run / "result.json")
    ensure(live["status"] != "running", "live batch is not finished")
    ensure(set(live["tasks"]) == set(live["planned_tasks"]), "partial task inventory")
    args.out.mkdir(parents=True, exist_ok=False)
    files = Artifacts(args.out)
    cfg = read(args.run / "config.json")
    report = {"run_id": live["run_id"], "live_source_sha256": live["source_sha256"],
              "recheck_source_sha256": fingerprint(), "model_calls": 0, "solutions": {}}
    total_calls = sum(len(list((args.run / "initial/tasks" / pid).glob("agent/calls/*/request.json")))
                      for pid in live.get("retired_tasks", ()))
    for pid in live["planned_tasks"]:
        task = TaskSet.load(args.dataset / pid, cfg, live.get("selected_submissions", {}).get(pid))
        folder = args.run / "tasks" / pid
        contract = contract_for(task.contract_id)
        r = read(folder / "result.json")
        ensure(set(task.submissions) == set(r["solutions"]), "different solution inventory")
        ensure(r["solutions"] == live["tasks"][pid]["solutions"], "different batch and task reports")
        calls = list(folder.glob("agent/calls/*/request.json"))
        total_calls += len(calls)
        ensure(r["llm_calls"] == len(calls), "inconsistent request count")
        for sid, program in {"reference": task.reference, **task.submissions}.items():
            ensure(program.source == (folder / "input" / f"{sid}.{program.language}").read_bytes(), "source changed")
        extra_dir = args.catalog / "tasks" / pid if args.catalog else None
        extra = read(extra_dir / "result.json").get("solutions", {}) if extra_dir and (extra_dir / "result.json").is_file() else {}
        for sid, live_row in r["solutions"].items():
            row = live_row
            evidence_dir = folder
            if live_row["status"] != "verified" and sid in extra:
                row = extra[sid]
                evidence_dir = extra_dir
            data, expected, origin = inspect_row(evidence_dir, sid, row, contract)
            path = args.out / sid
            path.mkdir()
            one = Artifacts(path)
            one.bytes("input.in", data)
            result = recheck_one(task, sid, contract, data, one, cfg)
            item = {"origin": origin, "expected": expected, "recheck": result, "live_status": live_row["status"],
                    "selected_stage": "live" if evidence_dir == folder else "catalog",
                    "consistent": None if expected is None else result["status"] == expected,
                    "sha256": hashlib.sha256(data).hexdigest()}
            report["solutions"][sid] = item
            one.json("result.json", item)
        print(pid, len(task.submissions), flush=True)
        files.json("result.json", report)
    ensure(total_calls == live["llm_calls"] <= live["budgets"]["max_calls"], "incorrect global call accounting")
    report["consistent"] = dict(Counter(str(r["consistent"]) for r in report["solutions"].values()))
    files.json("result.json", report)
    return int(any(r["consistent"] is False for r in report["solutions"].values()))


if __name__ == "__main__":
    sys.exit(main())
