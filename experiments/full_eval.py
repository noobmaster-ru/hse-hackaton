"""Collect selected inputs and both observed outputs for all 50 TrickyBugs50 pairs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import os
from pathlib import Path
import time

from experiments.validator_eval import ROOT, dataset_tasks, load, sha, utc
from v2.dataset_io import load_manifest, write_jsonl
from v2.dataset_run import collect_entry
from v2.pipeline import check_config, run
from v2.sandbox import Sandbox
from v2.validators import accepted_validator, save_json


def collect_pair(pair, config, output):
    number, task, samples, entry = pair
    directory = output / "pairs" / task
    directory.mkdir(parents=True)
    record = {"row": number, "task": task, "started_utc": utc()}
    started = time.monotonic()
    make_validator = partial(accepted_validator, official_samples=samples, review_enabled=False)

    def run_submission(statement, source, profile, state):
        report = run(statement, source, profile, state, validator_factory=make_validator)
        record.update(run_id=report["run_id"], status=report["status"])
        return report

    row = collect_entry(entry.statement, entry.submission, entry.reference, config, output / "state",
                        pipeline_run=run_submission)
    write_jsonl(directory / "observation.jsonl", [row])
    record.update(finished_utc=utc(), elapsed_seconds=round(time.monotonic() - started, 3))
    save_json(directory / "result.json", record)
    print(number, task, record["run_id"], record["status"], flush=True)
    return record, row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New private experiment directory")
    parser.add_argument("--profile", type=Path, default=ROOT / "profile.json")
    parser.add_argument("--image", help="Pinned sandbox tag or image ID")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("workers must be positive")
    os.umask(0o077)
    config = check_config(load(args.profile))
    if args.image:
        config["sandbox"]["image"] = args.image
    if not all(config["modules"].values()) or not all(config["generation"]["strategies"].values()):
        parser.error("The full experiment requires all pipeline modules and generation strategies")
    config["sandbox"]["image"] = Sandbox(config).validator_runtime_id()
    dataset = args.dataset
    task_samples = dataset_tasks(dataset)
    entries = list(load_manifest(dataset / "manifest.json", args.output / "observations.jsonl"))
    passports = load(dataset / "provenance.json")["pairs"]
    pairs = []
    hashes = []
    for number, ((task, (statement, samples)), entry) in enumerate(zip(task_samples.items(), entries, strict=True), 1):
        if entry.statement != statement or entry.submission is None or entry.reference is None:
            raise ValueError(f"Incomplete or inconsistent dataset entry {number}")
        digests = {field: sha(getattr(entry, field).encode()) for field in ("statement", "submission", "reference")}
        if digests != passports[number - 1]["sha256"]:
            raise ValueError(f"Source digest mismatch on row {number} ({task})")
        pairs.append((number, task, samples, entry))
        hashes.append({"row": number, "task": task, **{k + "_sha256": v for k, v in digests.items()}})

    sources = [*sorted((ROOT / "v2").glob("*.py")), *sorted((ROOT / "sandbox").glob("*")),
               ROOT / "experiments/validator_eval.py", Path(__file__)]
    args.output.mkdir(parents=True, exist_ok=False)
    save_json(args.output / "metadata.json", {
        "started_utc": utc(), "config": config, "review_enabled": False, "workers": args.workers,
        "profile_sha256": sha(args.profile.read_bytes()), "pairs": hashes,
        "dataset": {name: sha((dataset / name).read_bytes()) for name in ("manifest.json", "provenance.json")},
        "sources": {str(p.relative_to(ROOT)): sha(p.read_bytes()) for p in sources if p.is_file()}})
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(partial(collect_pair, config=config, output=args.output), pairs))
    write_jsonl(args.output / "observations.jsonl", (row for _, row in results))
    save_json(args.output / "completion.json", {"finished_utc": utc(), "selected": len(results),
              "results": [record for record, _ in results],
              "observations_sha256": sha((args.output / "observations.jsonl").read_bytes())})


if __name__ == "__main__":
    main()
