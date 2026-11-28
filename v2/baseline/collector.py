"""Run independent one-shot generations; evaluate only previously saved inputs."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import signal
import time

from ..cli import add_profile_arguments, load_profile
from v2.dataset_io import INPUTS, load_manifest, write_jsonl
from v2.contracts import statement_limits
from v2.language import Language
from v2.sandbox import Sandbox, SandboxUnavailable
from v2.validators import save_json

from .inference import infer


ROOT = Path(__file__).resolve().parents[2]


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def evaluate(directory, source, candidate, config, sandbox_factory, limits=None, *, language=Language.CPP):
    directory.mkdir(mode=0o700)
    try:
        result = sandbox_factory(config).submit(source, candidate, limits or {}, directory, language=language)
    except (SandboxUnavailable, OSError) as error:
        # A dispatch can fail after starting a process. Never repeat an uncertain job.
        result = {"status": "infrastructure_error", "execution_count": None,
                  "error_type": type(error).__name__, "artifacts": {}}
        for name in ("compiler.output", "compiler.stderr", "program.output", "program.stderr"):
            if (directory / name).is_file():
                result["artifacts"][name] = name
    data = None
    output = result.get("artifacts", {}).get("program.output")
    if output is not None and result.get("execution_count") != 0:
        try:
            data = (directory / output).read_bytes()
        except OSError as error:
            result["output_read_error"] = type(error).__name__
    save_json(directory / "report.json", result)
    return data


def collect_case(job, *, config, state, cases, inference=infer, sandbox_factory=Sandbox):
    index, task, entry = job
    directory = cases / f"{index:04d}"
    directory.mkdir(mode=0o700)
    row = {"statement": entry.statement, "candidate_input": None, "hypothesis": None,
           "reference_output": None, "submission_output": None}

    # The reference and all evaluator state stay on this side of the boundary.
    report = inference(entry.statement, entry.submission, config, state, language=entry.submission_language)
    run_dir = state / "runs" / report["run_id"]
    saved_report = json.loads((run_dir / "report.json").read_bytes())
    if saved_report != report:
        raise ValueError(f"Inference report disagrees with saved evidence for row {index}")

    case = {"index": index, "task": task, "run_id": report["run_id"],
            "inference_status": report["status"], "llm_calls": report["llm_calls"],
            "usage": report["usage"], "generation_seconds": report["generation_seconds"],
            "inference_report": os.path.relpath(run_dir / "report.json", directory),
            "source_sha256": {field: digest(value.encode()) if value is not None else None
                              for field, value in vars(entry).items() if field in INPUTS},
            "evaluation_seconds": 0.0, "evaluation_status": "no_candidate"}
    if report["status"] == "candidate_generated":
        started = time.monotonic()
        candidate = (run_dir / report["artifacts"]["candidate"]).read_bytes()
        row.update(candidate_input=candidate.decode("utf-8"), hypothesis=report["hypothesis"])
        limits = statement_limits(entry.statement)
        sandbox = sandbox_factory(config)
        case.update(candidate_sha256=digest(candidate), evaluation_status="evaluated")
        evaluate_role = partial(evaluate, candidate=candidate, config=config,
                                sandbox_factory=lambda _: sandbox, limits=limits)
        row["submission_output"] = evaluate_role(directory / "submission", entry.submission,
                                                 language=entry.submission_language)
        if entry.reference is None:
            case["evaluation_status"] = "missing_reference"
        else:
            row["reference_output"] = evaluate_role(directory / "reference", entry.reference,
                                                    language=entry.reference_language)
        case["evaluation_seconds"] = time.monotonic() - started
    write_jsonl(directory / "observation.jsonl", [row])
    save_json(directory / "case.json", case)
    print(index, task, report["status"], case["evaluation_status"], flush=True)
    return row


def collect(manifest, output, config, state, *, workers=1, inference=infer, sandbox_factory=Sandbox):
    from .metrics import write_summary

    started, started_at = time.monotonic(), utc()
    directory = output.parent
    cases = directory / "cases"
    batch_path = directory / "batch.json"
    if workers < 1:
        raise ValueError("workers must be positive")
    if output.exists() or cases.exists() or batch_path.exists() or (directory / "summary.json").exists():
        raise FileExistsError("Choose a new experiment directory and output file")
    if output.name in {"cases", "batch.json", "summary.json", "summary.md"}:
        raise ValueError("The output name is reserved for batch evidence")
    source_manifest = manifest.read_bytes()
    entries = list(load_manifest(manifest, output))
    declared = json.loads(source_manifest.decode("utf-8-sig"))
    jobs = [(i, Path(fields.get("statement") or "").parent.name or f"row-{i}", entry)
            for i, (fields, entry) in enumerate(zip(declared, entries, strict=True), 1)]
    directory.mkdir(parents=True, exist_ok=True)
    cases.mkdir(mode=0o700)
    sources = [*Path(__file__).parent.glob("*.py"), *(ROOT / "v2").glob("*.py")]
    batch = {"started_at": started_at, "expected_pairs": len(jobs), "workers": workers,
             "status": "running", "observations": output.name, "config": config,
             "state": os.path.relpath(state, directory),
             "manifest_sha256": digest(source_manifest),
             "sources": {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in sorted(sources)}}
    save_json(batch_path, batch)
    run_case = partial(collect_case, config=config, state=state, cases=cases,
                       inference=inference, sandbox_factory=sandbox_factory)
    rows = [None] * len(jobs)
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        scheduled = {pool.submit(run_case, job): job[0] - 1 for job in jobs}
        for future in as_completed(scheduled):
            rows[scheduled[future]] = future.result()
    except BaseException:
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    else:
        pool.shutdown(wait=True)
    write_jsonl(output, rows)
    batch.update(status="complete", finished_at=utc(), wall_seconds=time.monotonic() - started,
                 observations_sha256=digest(output.read_bytes()))
    save_json(batch_path, batch)
    return write_summary(directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path, help="new JSONL file in a new batch directory")
    add_profile_arguments(parser)
    parser.add_argument("--state", type=Path, help="default: state/ in the batch directory")
    parser.add_argument("--image", help="sandbox image ID for offline evaluation")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        config = load_profile(args)
        if args.image:
            config["sandbox"]["image"] = args.image
        collect(args.manifest, args.output, config, args.state or args.output.parent / "state",
                workers=args.workers)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(2, f"Collection failed: {error}\n")
    return 0


def stop(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    raise SystemExit(main())
