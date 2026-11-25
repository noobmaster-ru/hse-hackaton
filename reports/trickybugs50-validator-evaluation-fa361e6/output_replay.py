"""Check every accepted new output validator and recompute paired historical verdicts."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys


def read(path):
    return json.loads(path.read_bytes())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def signals(rows):
    return dict(Counter(f"{r['expected']}_expected/{r['observed']}" for r in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--reports", type=Path, default=Path(__file__).resolve().parents[1],
                        help="report tree containing historic control definitions and sample parser")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    meta = read(args.run / "metadata.json")
    if meta["source_git_revision"] != "fa361e6f12f77fe8bb4c49e487b6685b4440d5d9":
        raise ValueError("expected the fa361e6 run")
    sys.path.insert(0, str(args.run / "code"))
    from v2.sandbox import Sandbox
    from v2.validators import SINGLE_INTEGER
    sys.path.insert(0, str(args.reports / "trickybugs50-validator-evaluation"))
    from check_official_samples import dataset_tasks
    rules_dir = args.reports / "trickybugs50-followup-20261126"
    sys.path.insert(0, str(rules_dir))
    from output_probe import CUSTOM, controls
    history = read(rules_dir / "output_checks.json")
    if history["probe_sha256"] != sha((rules_dir / "output_probe.py").read_bytes()):
        raise ValueError("control definitions changed since the first measurement")
    old = {(r["task"], r["case"]): r for r in history["results"]}
    sandbox = Sandbox(meta["config"])
    if sandbox.validator_runtime_id() != meta["image"]:
        raise ValueError("wrong image for current validator runtime")
    args.out.mkdir(parents=True, exist_ok=True)
    raw = args.out / "raw"
    raw.mkdir(exist_ok=True)
    jobs, roles = [], []
    for row, samples in dataset_tasks(args.dataset):
        task = row["task"]
        location = args.run / "results" / task / "output"
        res = read(location / "result.json")
        role = {"task": task, "stage_status": res["status"], "statement_sha256": row["sha256"]["statement"]}
        if role["statement_sha256"] != res["statement_sha256"] or res["kind"] != "output" or res["task"] != task:
            raise ValueError(f"result identity mismatch: {task}")
        roles.append(role)
        if res["status"] != "accepted":
            continue
        art = (location / "accepted-validator.json").read_bytes()
        log = (location / "events.jsonl").read_bytes()
        if sha(art) != res["artifact_sha256"] or sha(log) != res["trace_sha256"]:
            raise ValueError(f"trace or artifact digest mismatch: {task}")
        events = [json.loads(line) for line in log.splitlines()]
        code = json.loads(art)["code"]
        code_sha = sha(code.encode())
        construction = [e["output"]["construction"] for e in events if e["name"] == "validator.construction"][-1]
        if (construction == "compile_builder_recipe") != (code == SINGLE_INTEGER):
            raise ValueError(f"unexpected construction provenance: {task}")
        accepted_code = [e["input"]["code_sha256"] for e in events
                         if e["name"] == "validator.syntax" and e["output"]["status"] == "ok"][-1]
        if code_sha != accepted_code:
            raise ValueError(f"accepted source differs from final passed syntax check: {task}")
        role.update(construction=construction, code_sha256=code_sha)
        stdin, stdout = samples[0]
        for case, expected, payload in controls(task, stdout, task not in CUSTOM):
            record = {"task": task, "case": case, "expected": expected, "stdout": payload,
                      "official_stdin_sha256": sha(stdin), "validator_sha256": code_sha}
            prior = old.get((task, case))
            if prior:
                if any(record[k] != prior[k] for k in ("expected", "stdout", "official_stdin_sha256")):
                    raise ValueError(f"paired controls differ: {task}/{case}")
                record["previous_observed"] = prior["observed"]
            jobs.append((record, code, stdin))

    def run(job):
        record, code, stdin = job
        verdict = sandbox.validate(code, stdin, record["stdout"].encode())
        evidence = json.dumps(verdict, indent=2, ensure_ascii=False).encode() + b"\n"
        (raw / (record["task"] + "-" + record["case"] + ".json")).write_bytes(evidence)
        return {**record, "observed": verdict["status"], "rule": verdict.get("rule"),
                "observation_sha256": sha(evidence)}

    with ThreadPoolExecutor(max_workers=args.workers) as workers:
        results = list(workers.map(run, jobs))
    matched = [r for r in results if "previous_observed" in r]
    groups = {}
    for construction in ("compile_builder_recipe", "builder_python"):
        tasks = {r["task"] for r in roles if r.get("construction") == construction}
        groups[construction] = {"validators_executed": len(tasks), "verdicts": signals([r for r in results if r["task"] in tasks])}
    paired = {"historical_cells": len(old), "comparable_cells": len(matched),
              "historical_verdicts_on_matched": dict(Counter(f"{r['expected']}_expected/{r['previous_observed']}" for r in matched)),
              "current_verdicts_on_matched": signals(matched),
              "changes": [[r["task"], r["case"], r["previous_observed"], r["observed"]]
                          for r in matched if r["observed"] != r["previous_observed"]]}
    bundle = {"revision": meta["source_git_revision"], "image_id": meta["image"],
              "probe_sha256": sha(Path(__file__).read_bytes()), "control_definitions_sha256": history["probe_sha256"],
              "groups": groups, "paired": paired, "roles": roles, "results": results}
    (args.out / "output_checks.json").write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"groups": groups, "paired": paired}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
