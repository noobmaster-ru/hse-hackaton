"""Build validators on TrickyBugs50, independently of search, submission and judge.

Dataset checks and run layout are adapted from the experiment's run_validators.py
and check_official_samples.py (experiment branch, commit b980714).
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

from v2.pipeline import check_config
from v2.provider import ProviderError, ResponseError
from v2.roles import Agents, VALIDATOR_VERSION
from v2.sandbox import Sandbox, SandboxUnavailable
from v2.trace import Trace
from v2.validators import StageFailure, accepted_validator, save_json


ROOT = Path(__file__).resolve().parents[1]
HEADER = re.compile(rb"^Sample (Input|Output) ([1-9][0-9]*)[ \t]*\n", re.M)
KINDS = ("input", "output")


def utc():
    return datetime.now(timezone.utc).isoformat()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def lines(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def official_pairs(statement, count):
    headers = list(HEADER.finditer(statement))
    expected = [(role, i) for i in range(1, count + 1) for role in (b"Input", b"Output")]
    if [(m[1], int(m[2])) for m in headers] != expected or not expected:
        raise ValueError("Official sample headers differ from dataset provenance")
    blocks = []
    for i, header in enumerate(headers):
        block = statement[header.end():headers[i + 1].start() if i + 1 < len(headers) else None]
        if i + 1 < len(headers):
            if not block.endswith(b"\n\n"):
                raise ValueError("Missing official sample display separator")
            block = block[:-1]
        if not block.endswith(b"\n"):
            raise ValueError("Missing official sample newline")
        blocks.append(block)
    return list(zip(blocks[::2], blocks[1::2]))


def dataset_tasks(dataset, *, expected_pairs=50):
    manifest = load(dataset / "manifest.json")
    pairs = load(dataset / "provenance.json")["pairs"]
    tasks = {}
    sample_totals = {50: 161, 250: 764}
    if expected_pairs not in sample_totals or len(manifest) != expected_pairs or len(pairs) != expected_pairs:
        raise ValueError(f"Expected {expected_pairs} TrickyBugs pairs")
    for i, (entry, passport) in enumerate(zip(manifest, pairs), 1):
        task = passport["task"]
        if (not re.fullmatch(r"[a-z0-9_]+", task) or task in tasks or i != passport["row"]
                or entry["statement"] != f"tasks/{task}/statement.txt"):
            raise ValueError(f"Dataset task identity mismatch on row {i}")
        raw = (dataset / entry["statement"]).read_bytes()
        if sha(raw) != passport["sha256"]["statement"]:
            raise ValueError(f"Statement digest mismatch for {task}")
        tasks[task] = (raw.decode("utf-8"), official_pairs(raw, passport["sample_pairs"]))
    if sum(len(samples) for _, samples in tasks.values()) != sample_totals[expected_pairs]:
        raise ValueError(f"Expected {sample_totals[expected_pairs]} official sample pairs")
    return tasks


def selected_roles(tasks, names=None, kinds=None, failed_from=None):
    roles = [(name, kind) for name in tasks for kind in KINDS]
    if names and set(names) - tasks.keys():
        raise ValueError("Unknown task filter")
    if failed_from:
        previous = lines(failed_from)
        if len(previous) != len(roles) or {(r["task"], r["kind"]) for r in previous} != set(roles):
            raise ValueError("Previous trace summary does not cover the dataset")
        failed = {(r["task"], r["kind"]) for r in previous if r["status"] != "accepted"}
        roles = [r for r in roles if r in failed]
    roles = [(n, k) for n, k in roles if (not names or n in names) and (not kinds or k in kinds)]
    if not roles:
        raise ValueError("No matching roles")
    return roles


def trace_metrics(events, *, review_enabled=True):
    calls = [e for e in events if e.get("kind") == "generation"]
    allowed = {"builder.extract", "builder.build"}
    if review_enabled:
        allowed.add("evaluator.review")
    if any(e["name"] not in allowed for e in calls):
        raise ValueError("Unexpected model operation in validator-only run")
    groups, usage = {}, Counter()
    for e in calls:
        inp = e["input"]
        groups.setdefault((e["name"], inp["iteration"]), []).append(e)
        usage.update(e.get("usage") or {})
    revisions = {e["input"]["iteration"] for e in events
                 if e["name"] in {"validator.construction", "builder.build", "evaluator.review"}}
    checks = [e for e in events if e["name"] in {"validator.syntax", "validator.fixture"}]
    if any(e["name"].startswith(("candidate.", "submission.", "reference.", "gcc.", "stress.",
                                  "sandbox.dispatch", "sandbox.result")) for e in events):
        raise ValueError("Unexpected search or submission stage in validator-only run")
    return {
        "calls": len(calls), "by_operation": dict(Counter(e["name"] for e in calls)),
        "review_calls": sum(e["name"] == "evaluator.review" for e in calls),
        "usage": dict(usage), "calls_without_usage": sum(not e.get("usage") for e in calls),
        "response_retries": sum(len(g)-1 for g in groups.values()),
        "operations_retried": sum(len(g)>1 for g in groups.values()),
        "retry_recoveries": sum(len(g)>1 and g[-1]["output"]["status"] == "ok" for g in groups.values()),
        "malformed_operations_exhausted": [op for (op, _), g in groups.items()
                                          if g[-1]["output"]["status"] == "malformed_response"],
        "code_repairs": max(revisions, default=0),
        "automatic_syntax_repairs": sum(e["name"] == "validator.syntax" and e["input"]["automatic_repair"]
                                         for e in checks),
        "sandbox_executions": len(checks),
    }


def generate(role, tasks, config, root, *, review_enabled=True):
    task, kind = role
    statement, samples = tasks[task]
    directory = root / "results" / task / kind
    directory.mkdir(parents=True)
    trace = Trace(uuid.uuid4().hex, directory, config)
    started = time.monotonic()
    record = {"task": task, "kind": kind, "review_enabled": review_enabled, "statement_sha256": sha(statement.encode()),
              "trace_id": trace.run_id, "accepted_attempt": None, "started_utc": utc()}
    try:
        artifact, cache = accepted_validator(kind, statement, config, Agents(config, trace), Sandbox(config),
                                             trace, directory / "cache", official_samples=samples,
                                             review_enabled=review_enabled)
        if cache["status"] not in {"built", "skipped"}:
            raise ValueError("Unexpected cache reuse in a cold experiment")
        path = directory / "accepted-validator.json"
        save_json(path, artifact)
        record.update(status="accepted", accepted_attempt=1 + artifact["iteration"],
                      artifact_sha256=sha(path.read_bytes()))
    except (ProviderError, ResponseError, StageFailure, SandboxUnavailable) as error:
        if isinstance(error, StageFailure):
            status = error.status
        elif isinstance(error, ResponseError):
            status = "malformed_response"
        elif isinstance(error, ProviderError):
            status = "provider_error"
        else:
            status = "infrastructure_error"
        record.update(status=status, error=str(error))
    elapsed = time.monotonic() - started
    trace.event("experiment.validator.end", {"kind": kind, "review_enabled": review_enabled},
                {"status": record["status"]})
    delivery = trace.finish(record["status"])["status"]
    events = lines(trace.path)
    record.update(delivery=delivery, elapsed_seconds=round(elapsed, 3),
                  trace_sha256=sha(trace.path.read_bytes()), **trace_metrics(events, review_enabled=review_enabled))
    if record["status"] == "validator_failure":
        last = next((e for e in reversed(events) if e["name"] in {"validator.evaluation", "validator.syntax"}), {})
        detail = last.get("output", {})
        record["last_gate"] = {"stage": last.get("name"), "findings": detail.get("findings", []),
                               "mismatches": detail.get("mismatches", []), "error": detail.get("error")}
    save_json(directory / "result.json", record)
    print(task, kind, record["status"], record["accepted_attempt"], flush=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New private run directory")
    parser.add_argument("--profile", type=Path, default=ROOT / "profile.json")
    parser.add_argument("--image", help="Freshly built production sandbox image")
    parser.add_argument("--task", action="append")
    parser.add_argument("--kind", action="append", choices=KINDS)
    parser.add_argument("--failed-from", type=Path, help="Historical roles.jsonl for a smoke run")
    parser.add_argument("--code-repairs", type=int)
    parser.add_argument("--response-retries", type=int)
    parser.add_argument("--no-review", action="store_false", dest="review_enabled",
                        help="Build validators with syntax and deterministic checks only; skip the LLM reviewer")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("workers must be positive")
    os.umask(0o077)
    config = check_config(load(args.profile))
    if args.image:
        config["sandbox"]["image"] = args.image
    if args.code_repairs is not None:
        config["repairs"]["validator"] = args.code_repairs
    if args.response_retries is not None:
        config["repairs"]["validator_response"] = args.response_retries
    config = check_config(config)
    tasks = dataset_tasks(args.dataset)
    roles = selected_roles(tasks, args.task, args.kind, args.failed_from)
    config["sandbox"]["image"] = Sandbox(config).validator_runtime_id()
    sources = [*sorted((ROOT / "v2").glob("*.py")), *sorted((ROOT / "sandbox").glob("*")), Path(__file__)]
    args.output.mkdir(parents=True, exist_ok=False)
    metadata = {
        "started_utc": utc(), "selected_roles": roles, "dataset_roles": 2 * len(tasks),
        "profile_sha256": sha(args.profile.read_bytes()), "config": config, "workers": args.workers,
        "sources": {str(p.relative_to(ROOT)): sha(p.read_bytes()) for p in sources if p.is_file()},
        "review_enabled": args.review_enabled, "validator_version": VALIDATOR_VERSION, "dataset": {
            n: sha((args.dataset / n).read_bytes()) for n in ("manifest.json", "provenance.json")},
    }
    save_json(args.output / "metadata.json", metadata)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda r: generate(r, tasks, config, args.output,
                                                  review_enabled=args.review_enabled), roles))
    save_json(args.output / "completion.json", {"finished_utc": utc(), "selected": len(roles),
              "dataset_roles": 2 * len(tasks), "results": results})


if __name__ == "__main__":
    main()
