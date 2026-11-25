"""Check accepted validators on the published sample pairs using the production sandbox."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from v2.sandbox import Sandbox
from v2.validators import save_json


KINDS = ("input", "output")
HEADER = re.compile(rb"^Sample (Input|Output) ([1-9][0-9]*)[ \t]*\n", re.M)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def extract(statement, count):
    headers = list(HEADER.finditer(statement))
    expected = [(kind, i) for i in range(1, count + 1) for kind in (b"Input", b"Output")]
    if [(m[1], int(m[2])) for m in headers] != expected or not expected:
        raise ValueError("sample headers differ from provenance")
    blocks = []
    for i, header in enumerate(headers):
        following = headers[i + 1] if i + 1 < len(headers) else None
        block = statement[header.end():following.start() if following else len(statement)]
        if following:
            if not block.endswith(b"\n\n"):
                raise ValueError("missing statement display separator")
            block = block[:-1]  # Remove exactly the blank line separating two sections.
        if not block.endswith(b"\n"):
            raise ValueError("missing terminal newline in sample")
        blocks.append(block)
    return list(zip(blocks[::2], blocks[1::2]))


def dataset_tasks(dataset):
    manifest = load(dataset / "manifest.json")
    rows = load(dataset / "provenance.json")["pairs"]
    if len(manifest) != 50 or len(rows) != 50 or len({r["task"] for r in rows}) != 50:
        raise ValueError("expected 50 distinct tasks")
    tasks = []
    for i, (paths, row) in enumerate(zip(manifest, rows), 1):
        relative = Path("tasks") / row["task"] / "statement.txt"
        if paths["statement"] != relative.as_posix() or row["row"] != i:
            raise ValueError("statement path or order differs")
        statement = (dataset / relative).read_bytes()
        if sha(statement) != row["sha256"]["statement"]:
            raise ValueError(f"statement digest differs for {row['task']}")
        tasks.append((row, extract(statement, row["sample_pairs"])))
    if sum(len(samples) for _, samples in tasks) != 161:
        raise ValueError("expected 161 sample pairs")
    return tasks


def heldout_tasks(tasks, directory):
    manifest = load(directory / "manifest.json")
    entries = manifest["pairs"] if isinstance(manifest, dict) else manifest
    if [e["task"] for e in entries] != [row["task"] for row, _ in tasks]:
        raise ValueError("held-out task list differs from the official dataset")
    heldout = []
    for (row, samples), entry in zip(tasks, entries):
        folder = directory / row["task"]
        stdin, stdout = (folder / "stdin").read_bytes(), (folder / "stdout").read_bytes()
        if (sha(stdin), sha(stdout)) != (entry["input_sha256"], entry["output_sha256"]):
            raise ValueError(f"held-out bytes differ for {row['task']}")
        if any(stdin.split() == sin.split() for sin, _ in samples):
            raise ValueError(f"held-out input also appears in statement: {row['task']}")
        heldout.append((row, [(stdin, stdout)]))
    return heldout


def invoke(sandbox, code, stdin, stdout, path):
    observed = sandbox.validate(code, stdin, stdout)
    save_json(path, observed)
    result = {"status": observed["status"], "rule": observed.get("rule"),
              "supplied_stdout_sha256": sha(stdout), "container": observed["observation"]["container"]}
    if observed["status"] not in {"accept", "reject"}:
        result["diagnostics"] = observed.get("diagnostics") or observed["observation"].get("detail")
    return result


def check(task, kind, run, sandbox, image_id, suite):
    row, samples = task
    name = row["task"]
    location = run / "results" / name / kind
    status_file = location / "result.json"
    if not status_file.exists():
        return None
    result_bytes = status_file.read_bytes()
    result = json.loads(result_bytes)
    stage = result["status"]
    if (result["task"], result["kind"], result["statement_sha256"]) != (name, kind, row["sha256"]["statement"]):
        raise ValueError(f"mismatched generation record for {name}/{kind}")
    accepted = None
    if stage == "accepted":
        artifact = (location / "accepted-validator.json").read_bytes()
        if sha(artifact) != result["artifact_sha256"]:
            raise ValueError(f"accepted artifact hash mismatch for {name}/{kind}")
        accepted = json.loads(artifact)
        if accepted["iteration"] != result["accepted_iteration"]:
            raise ValueError(f"generation attempt mismatch for {name}/{kind}")
    directory = run / (suite + "-evidence") / name / kind
    directory.mkdir(parents=True, exist_ok=True)
    record = {"row": row["row"], "task": name, "kind": kind, "stage_status": stage,
              "result_sha256": sha(result_bytes), "statement_sha256": row["sha256"]["statement"],
              "image_id": image_id, "suite": suite, "case_count": len(samples),
              "case_hashes": [[sha(stdin), sha(stdout)] for stdin, stdout in samples],
              "accepted_attempt": accepted["iteration"] + 1 if accepted else None,
              "validator_sha256": sha(accepted["code"].encode()) if accepted else None}
    if suite == "heldout" and accepted:
        stdin, stdout = samples[0]
        retained = [item for item in accepted["fixtures"] if item["stdin"].encode().split() == stdin.split()]
        record["retained_fixtures_with_same_input"] = len(retained)
        record["retained_fixtures_with_same_input_and_output"] = sum(
            item["stdout"].encode().split() == stdout.split() for item in retained
        )
    checkpoint = directory / "checks.json"
    if checkpoint.exists():
        prior = load(checkpoint)
        if all(prior.get(k) == v for k, v in record.items()):
            return prior
    checks = []
    if accepted:
        code = accepted["code"]
        for number, (stdin, stdout) in enumerate(samples, 1):
            supplied = b"" if kind == "input" else stdout
            probe = invoke(sandbox, code, stdin, supplied, directory / f"sample-{number}.json")
            item = {"number": number, "input_sha256": sha(stdin), "expected_stdout_sha256": sha(stdout), **probe}
            if suite == "official" and kind == "input" and probe["status"] == "reject":
                item["with_official_stdout_control"] = invoke(
                    sandbox, code, stdin, stdout, directory / f"sample-{number}-with-output.json"
                )
            checks.append(item)
    statuses = {item["status"] for item in checks}
    passed = None
    if statuses == {"accept"}:
        passed = True
    elif statuses & {"reject", "crash"}:
        passed = False
    record.update(sample_checks=checks, all_samples_passed=passed)
    save_json(checkpoint, record)
    return record


def summarize(rows, suite):
    summary = {"task_count": len({r["task"] for r in rows}), "test_pairs_available": 161 if suite == "official" else 50, "suite": suite,
               "role_count": len(rows), "roles": {}}
    for kind in KINDS:
        group = [r for r in rows if r["kind"] == kind]
        accepted = [r for r in group if r["stage_status"] == "accepted"]
        passing = [r for r in accepted if r["all_samples_passed"] is True]
        failing = [r for r in accepted if r["all_samples_passed"] is False]
        checks = [c for r in accepted for c in r["sample_checks"]]
        controls = [c["with_official_stdout_control"] for c in checks if "with_official_stdout_control" in c]
        changed_tasks = [r["task"] for r in accepted if any(
            c.get("with_official_stdout_control", {}).get("status") == "accept" for c in r["sample_checks"]
        )]
        summary["roles"][kind] = {
            "pipeline_accepted": len(accepted), "all_samples_passed": len(passing),
            "failed_at_least_one_sample": len(failing), "inconclusive": len(accepted) - len(passing) - len(failing),
            "passing_by_acceptance_attempt": dict(Counter(r["accepted_attempt"] for r in passing)),
            "sample_statuses": dict(Counter(c["status"] for c in checks)),
            "paired_stdout_control_statuses": dict(Counter(c["status"] for c in controls)),
            "tasks_with_reject_to_accept_on_filled_stdout": changed_tasks,
        }
    passed_tasks = [{r["task"] for r in rows if r["kind"] == kind and r["all_samples_passed"] is True}
                    for kind in KINDS]
    summary["tasks_with_both_validators_passing"] = len(set.intersection(*passed_tasks))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--heldout", type=Path, help="use the separately archived labeled base cases")
    parser.add_argument("--watch", action="store_true", help="process completed roles until all 100 are available")
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    tasks = dataset_tasks(args.dataset)
    suite = "official"
    if args.heldout is not None:
        tasks, suite = heldout_tasks(tasks, args.heldout), "heldout"
    metadata = load(args.run / "metadata.json")
    if (sha((args.dataset / "manifest.json").read_bytes()), sha((args.dataset / "provenance.json").read_bytes())) != (
            metadata["manifest_sha256"], metadata["provenance_sha256"]):
        raise ValueError("dataset differs from generation")
    sandbox = Sandbox(metadata["config"])
    image_id = sandbox.validator_runtime_id()
    if image_id != metadata["image"]:
        raise ValueError("sample sandbox image differs from generation")
    with ThreadPoolExecutor(max_workers=args.workers) as workers:
        while True:
            jobs = [workers.submit(check, task, kind, args.run, sandbox, image_id, suite)
                    for task in tasks for kind in KINDS]
            rows = [r for job in jobs if (r := job.result()) is not None]
            if len(rows) == 100:
                break
            if not args.watch:
                raise RuntimeError(f"expected 100 results, observed {len(rows)}")
            time.sleep(20)
    out = args.out or args.run
    out.mkdir(parents=True, exist_ok=True)
    rows_name = "official-samples.jsonl" if suite == "official" else "heldout-checks.jsonl"
    summary_name = "official-samples-summary.json" if suite == "official" else "heldout-summary.json"
    (out / rows_name).write_text(
        "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows), encoding="utf8"
    )
    report = summarize(rows, suite)
    save_json(out / summary_name, report)
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
