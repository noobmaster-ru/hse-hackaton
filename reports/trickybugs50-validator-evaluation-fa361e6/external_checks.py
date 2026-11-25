"""Exercise the native validator APIs using official and archived positive controls."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time

from v2.sandbox import Sandbox
from v2.validators import save_json

# Reuse the dataset parsing and hash checks from the first experiment.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trickybugs50-validator-evaluation"))
from check_official_samples import dataset_tasks, heldout_tasks, load, sha


def observe(sandbox, code, stdin, stdout, directory):
    # None is the input-only ABI. Empty bytes are a real output validator argument.
    identity = {"code_sha256": sha(code.encode()), "stdin_sha256": sha(stdin),
                "stdout_sha256": sha(stdout) if stdout is not None else None}
    name = sha(json.dumps(identity, sort_keys=True).encode())
    path = directory / (name + ".json")
    if not path.is_file():
        observed = (sandbox.validate_input(code, stdin) if stdout is None
                    else sandbox.validate(code, stdin, stdout))
        save_json(path, {"arguments": identity, "result": observed})
    record = load(path)
    if record["arguments"] != identity:
        raise ValueError(f"changed probe identity at {path}")
    result = record["result"]
    observation = result["observation"]
    expected_phase = "validator_input" if stdout is None else "validator"
    if observation["image_id"] != sandbox.validator_runtime_id() or observation["phase"] != expected_phase:
        raise ValueError(f"wrong runtime or phase at {path}")
    return {**identity, "status": result["status"], "observation_sha256": sha(path.read_bytes()),
            "container": observation["container"]}


def check(row, official, fixed, clean, kind, run, sandbox):
    task = row["task"]
    role = run / "results" / task / kind
    path = role / "result.json"
    if not path.is_file():
        return None
    result = load(path)
    if (result["task"], result["kind"], result["statement_sha256"]) != (task, kind, row["sha256"]["statement"]):
        raise ValueError(f"unrelated stage result: {task}/{kind}")
    record = {"task": task, "kind": kind, "stage_status": result["status"], "accepted_attempt": None,
              "result_sha256": sha(path.read_bytes()), "statement_sha256": result["statement_sha256"],
              "official_expected_count": len(official), "official": [],
              "fixed_archive": None, "clean_archive": None, "nbsp": None}
    if result["status"] != "accepted":
        return record
    artifact = role / "accepted-validator.json"
    if sha(artifact.read_bytes()) != result["artifact_sha256"]:
        raise ValueError(f"accepted artifact mismatch: {task}/{kind}")
    accepted = load(artifact)
    if accepted["iteration"] != result["accepted_iteration"]:
        raise ValueError(f"acceptance attempt mismatch: {task}/{kind}")
    record["accepted_attempt"] = 1 + accepted["iteration"]
    directory = run / "external-evidence" / task / kind
    directory.mkdir(exist_ok=True, parents=True)

    def dispatch(pair):
        stdin, stdout = pair
        return observe(sandbox, accepted["code"], stdin, None if kind == "input" else stdout, directory)

    record["official"] = [dispatch(pair) for pair in official]
    record["fixed_archive"] = dispatch(fixed)
    if clean is not None:
        record["clean_archive"] = dispatch(clean)
    if kind == "input" and record["fixed_archive"]["status"] == "accept" and b" " in fixed[0]:
        edited = fixed[0].replace(b" ", "\u00a0".encode(), 1)
        record["nbsp"] = dispatch((edited, fixed[1]))
    return record


def summary(rows):
    out = {}
    for kind in ("input", "output"):
        group = [r for r in rows if r["kind"] == kind]
        accepted = [r for r in group if r["stage_status"] == "accepted"]
        def passes_official(record):
            return all(c["status"] == "accept" for c in record["official"])

        s = {"requested": len(group), "pipeline_accepted": len(accepted),
             "official_checks": Counter(c["status"] for r in accepted for c in r["official"]),
             "official_skipped_no_artifact": sum(r.get("official_expected_count", 0) for r in group
                                                 if r["stage_status"] != "accepted"),
             "passed_all_official": sum(passes_official(r) for r in accepted)}
        for name in ("fixed_archive", "clean_archive"):
            passed = [r for r in accepted if r[name] and r[name]["status"] == "accept" and passes_official(r)]
            s[name] = {"archived_checks": Counter(r[name]["status"] for r in accepted if r[name]),
                       "passed_official_and_archived": len(passed),
                       "passing_by_acceptance_attempt": Counter(r["accepted_attempt"] for r in passed),
                       "passing_tasks": [r["task"] for r in passed]}
        if kind == "input":
            s["nbsp_after_accepted_archive_with_ascii_space"] = Counter(
                r["nbsp"]["status"] for r in accepted if r["nbsp"])
        out[kind] = s
    for name in ("fixed_archive", "clean_archive"):
        successful = [set(out[k][name]["passing_tasks"]) for k in ("input", "output")]
        out[name + "_both_roles"] = sorted(successful[0] & successful[1])
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "run", "fixed", "out"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--clean", type=Path)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--jobs", type=int, default=3)
    args = parser.parse_args()
    tasks = dataset_tasks(args.dataset)
    fixed = dict((r["task"], pairs[0]) for r, pairs in heldout_tasks(tasks, args.fixed))
    clean = dict((r["task"], pairs[0]) for r, pairs in heldout_tasks(tasks, args.clean)) if args.clean else {}
    meta = load(args.run / "metadata.json")
    for filename, key in (("manifest.json", "manifest_sha256"), ("provenance.json", "provenance_sha256")):
        if meta[key] != sha((args.dataset / filename).read_bytes()):
            raise ValueError(f"dataset {filename} differs from generation")
    sandbox = Sandbox(meta["config"])
    if sandbox.validator_runtime_id() != meta["image"]:
        raise ValueError("changed sandbox image")
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        while True:
            futures = [pool.submit(check, row, pairs, fixed[row["task"]], clean.get(row["task"]),
                                   kind, args.run, sandbox)
                       for row, pairs in tasks for kind in ("input", "output")]
            rows = [r for f in futures if (r := f.result()) is not None]
            if len(rows) == 100:
                break
            if not args.watch:
                raise ValueError(f"only {len(rows)} generation records available")
            time.sleep(15)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "external-checks.jsonl").write_text(
        "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows), encoding="utf-8")
    save_json(args.out / "external-summary.json", summary(rows))


if __name__ == "__main__":
    main()
