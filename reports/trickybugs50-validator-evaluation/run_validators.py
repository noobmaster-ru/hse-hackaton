"""Run only the production builder, syntax gate, evaluator and fixture checks."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time
import uuid

from v2.pipeline import check_config
from v2.provider import ProviderError, ResponseError
from v2.roles import Agents, VALIDATOR_VERSION
from v2.sandbox import Sandbox
from v2.trace import Trace
from v2.validators import StageFailure, accepted_validator, save_json


def utc():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def generate(record, kind, statement, config, root):
    directory = root / "results" / record["task"] / kind
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    result_path = directory / "result.json"
    if result_path.exists():
        return json.loads(result_path.read_bytes())
    if (directory / "events.jsonl").exists():
        raise RuntimeError(f"Unfinished trace in {directory}; preserve it before retrying")
    run_id = uuid.uuid4().hex
    trace = Trace(run_id, directory, config)
    started = time.monotonic()
    result = {
        **record, "kind": kind, "run_id": run_id, "started_utc": utc(),
        "status": None, "error": None, "accepted_iteration": None,
        "cache": None, "artifact_sha256": None,
    }
    trace.event("experiment.validator.start", record, {"kind": kind})
    try:
        artifact, cache = accepted_validator(
            kind, statement, config, Agents(config, trace), Sandbox(config),
            trace, directory / "cache",
        )
        if cache.get("status") != "built":
            raise RuntimeError(f"Unexpected cache outcome {cache.get('status')}")
        artifact_path = directory / "accepted-validator.json"
        save_json(artifact_path, artifact)
        result.update(status="accepted", cache=cache, accepted_iteration=artifact["iteration"],
                      artifact_sha256=sha(artifact_path))
    except (ProviderError, ResponseError, StageFailure) as exc:
        result["status"] = (exc.status if isinstance(exc, StageFailure) else
                            "provider_error" if isinstance(exc, ProviderError) else "malformed_response")
        result["error"] = {"type": type(exc).__name__, "message": str(exc)}
    except Exception as exc:
        result["status"] = "infrastructure_error"
        result["error"] = {"type": type(exc).__name__, "message": str(exc)}
    trace.event("experiment.validator.end", {"kind": kind}, {"status": result["status"]})
    result["trace_delivery"] = trace.finish(result["status"])
    result["trace_sha256"] = sha(directory / "events.jsonl")
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    result["finished_utc"] = utc()
    save_json(result_path, result)
    return result


def run(args):
    root, project, dataset = args.output.resolve(), args.project.resolve(), args.dataset.resolve()
    config = json.loads((project / "profile.json").read_bytes())
    config["sandbox"]["image"] = args.image
    check_config(config)
    sandbox = Sandbox(config)
    config["sandbox"]["image"] = sandbox.validator_runtime_id()
    syntax_ok = sandbox.check_validator_syntax("def validate(stdin, stdout):\n    return None\n")
    syntax_bad = sandbox.check_validator_syntax("def validate(stdin, stdout):\n    return None\n}\n")
    if syntax_ok.get("status") != "ok" or syntax_bad.get("error", {}).get("message") != "unmatched '}'":
        raise RuntimeError(f"Sandbox syntax probes failed: {syntax_ok}, {syntax_bad}")
    manifest = json.loads((dataset / "manifest.json").read_bytes())
    passports = json.loads((dataset / "provenance.json").read_bytes())["pairs"]
    tasks, statements = [], {}
    if len(manifest) != 50 or len(passports) != 50:
        raise ValueError("Expected all 50 tasks")
    for row, (entry, passport) in enumerate(zip(manifest, passports), 1):
        path = dataset / entry["statement"]
        task = path.parent.name
        checksum = sha(path)
        if (task != passport["task"] or row != passport["row"] or
                checksum != passport["sha256"]["statement"] or task in statements):
            raise ValueError(f"Statement or provenance mismatch on row {row}")
        tasks.append({"row": row, "task": task, "statement_sha256": checksum})
        statements[task] = path.read_bytes().decode("utf-8")
    code = [*(project / "v2").glob("*.py"), *(project / "sandbox").glob("*"), project / "profile.json"]
    metadata = {
        "source_git_revision": args.revision, "runner_sha256": sha(Path(__file__)),
        "profile_sha256": sha(project / "profile.json"), "source_sha256":
        {str(p.relative_to(project)): sha(p) for p in sorted(code) if p.is_file()},
        "manifest_sha256": sha(dataset / "manifest.json"), "provenance_sha256": sha(dataset / "provenance.json"),
        "image": config["sandbox"]["image"], "config": config, "prompt_schema_sha256": VALIDATOR_VERSION,
        "syntax_probe_good": syntax_ok, "syntax_probe_bad": syntax_bad, "ordered_tasks": tasks,
        "workers": args.workers, "entrypoint": "v2.validators.accepted_validator",
    }
    meta_path = root / "metadata.json"
    if meta_path.exists():
        old = json.loads(meta_path.read_bytes())
        for key in ("source_sha256", "runner_sha256", "config", "manifest_sha256", "ordered_tasks"):
            if old[key] != metadata[key]:
                raise ValueError(f"Cannot resume with a changed {key}")
    else:
        save_json(meta_path, {**metadata, "started_utc": utc()})
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(generate, row, kind, statements[row["task"]], config, root)
                   for row in tasks for kind in ("input", "output")]
        rows = []
        for future in as_completed(futures):
            row = future.result()
            rows.append(row)
            print(row["task"], row["kind"], row["status"], row["accepted_iteration"], flush=True)
    rows.sort(key=lambda r: (r["row"], r["kind"]))
    save_json(root / "completion.json", {"finished_utc": utc(), "records": len(rows),
              "results": [f"results/{r['task']}/{r['kind']}/result.json" for r in rows]})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--workers", type=int, default=10)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("workers must be positive")
    os.umask(0o077)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (args.output / "runner.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args)
