"""Replay saved contest witnesses against the current statement, binaries and limits."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from acceptance.recheck_harness import read, recheck_one
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import configuration
from harness.contracts import contract_for
from harness.dataset import TaskSet

FINDINGS = {"wrong_answer", "runtime_error", "memory_limit", "time_limit"}


def inventory(roots):
    cases = {}
    for root in roots:
        if not root.is_dir():
            raise ValueError(f"missing witness directory: {root}")
        for path in root.glob("*/final_counterexample.in"):
            sid = path.parent.name
            if not re.fullmatch(r"[0-9]+-[0-9]+", sid):
                raise ValueError(f"invalid submission ID: {sid}")
            record = read(path.with_name("verification.json"))
            expected = record["expected"]
            if (expected not in FINDINGS or record.get("verified") is not True or not record.get("observed")
                    or any(v != expected for v in record["observed"])):
                raise ValueError(f"{sid}: inconsistent saved verification record")
            if sid in cases:
                raise ValueError(f"multiple selected witnesses for {sid}")
            cases[sid] = (path, expected)
    if not cases:
        raise ValueError("no final_counterexample.in witnesses")
    return cases


def validate_case(task, sid, path, expected, root, cfg, resource_repeats):
    data = path.read_bytes()
    contract = contract_for(task.contract_id)
    files = Artifacts(root)
    files.bytes("input.in", data)
    row = {"expected": expected, "input_sha256": sha256(data).hexdigest(), "input_bytes": len(data),
           "solution_sha256": sha256(task.submissions[sid].source).hexdigest(), "repeats": []}
    try:
        contract.validate(data)
    except ValueError as exc:
        return {**row, "status": "input_rejected", "detail": str(exc)}
    repeats = resource_repeats if expected in ("time_limit", "memory_limit") else 1
    for i in range(1, repeats + 1):
        dest = root / str(i)
        observation = recheck_one(task, sid, contract, data, Artifacts(dest), cfg)
        metrics = {}
        for role in ("reference", "submission"):
            stream = dest / role / "execution.json"
            if stream.exists():
                raw = read(stream)
                metrics[role] = {k: raw.get(k) for k in ("status", "cpu_seconds", "cpu_limit_seconds",
                                                         "peak_memory_bytes", "exit_code", "signal", "container_id")}
        if observation["status"] in FINDINGS:
            ref = (dest/"reference/stdout.txt").read_bytes()
            reference_check = contract.judge(data, ref, ref)
            if reference_check["status"] != "match":
                observation = {"status":"inconclusive", "detail":reference_check.get("detail","reference/checker conflict")}
        row["repeats"].append({"decision": observation, "metrics": metrics})
        files.json("progress.json", row)
    row["status"] = "verified" if all(v["decision"]["status"] == expected for v in row["repeats"]) else "unconfirmed"
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--witness-dir", action="append", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--resource-repeats", type=int, default=5)
    args = parser.parse_args(argv)
    if args.resource_repeats < 3:
        parser.error("resource witnesses require at least three independent replays")
    cfg = configuration(ROOT / "config.json")
    cases = inventory(args.witness_dir)
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    files = Artifacts(args.out)
    report = {"status":"running","llm_calls":0,"resource_repeats":args.resource_repeats,"tasks":{},"solutions":{}}
    files.json("result.json", report)
    for pid in sorted({sid.split("-")[0] for sid in cases}, key=int):
        task = TaskSet.load(args.dataset / pid, cfg)
        if not task.contract_id:
            raise ValueError(f"{pid}: no reviewed checker for current statement")
        report["tasks"][pid] = {"statement_sha256":sha256(task.statement).hexdigest(),"limits":task.limits,
                                "reference_sha256":sha256(task.reference.source).hexdigest()}
        for sid in sorted(set(task.submissions) & cases.keys()):
            path, expected = cases[sid]
            try:
                row = validate_case(task, sid, path, expected, args.out / sid, cfg, args.resource_repeats)
            except (OSError, ValueError, RuntimeError) as exc:
                row = {"status":"error","expected":expected,"diagnostic":str(exc)}
            report["solutions"][sid] = row
            files.json(f"{sid}/result.json", row)
            files.json("result.json", report)
            print(sid,row["status"],flush=True)
    if set(cases) != set(report["solutions"]):
        raise ValueError(f"missing updated solutions: {sorted(cases.keys()-report['solutions'].keys())}")
    report["counts"] = dict(Counter(x["status"] for x in report["solutions"].values()))
    report["status"] = "completed_with_errors" if "error" in report["counts"] else "completed"
    files.json("result.json", report)
    return int(report["status"] != "completed")


if __name__ == "__main__":
    sys.exit(main())
