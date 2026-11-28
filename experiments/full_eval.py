"""Collect selected inputs and both observed outputs for a verified TrickyBugs cohort."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import os
import re
from pathlib import Path
import time
from urllib.parse import urlsplit

from experiments.validator_eval import ROOT, dataset_tasks, load, sha, utc
from v2.dataset_io import load_manifest, write_jsonl
from v2.dataset_run import collect_entry
from v2.pipeline import check_config, run
from v2.sandbox import Sandbox
from v2.validators import accepted_validator, save_json


KNOWLEDGE_ARMS = {"knowledge-hybrid": "hybrid", "knowledge-tags": "tags_only", "knowledge-bm25": "bm25_only"}
LEGACY_STRATEGIES = ("logic", "boundary", "compiler_guided", "stress")


def experiment_config(profile, arm, knowledge_path):
    config = check_config(profile)
    flags = config["generation"]["strategies"]
    config["modules"].update(input_validation=True, output_validation=True)
    flags["differential"] = False
    if not all(config["modules"].values()):
        raise ValueError("Official-sample experiments require all pipeline modules")
    if arm == "full" and not all(flags[key] for key in LEGACY_STRATEGIES):
        raise ValueError("Full control requires all four original generation strategies")
    enable_knowledge = arm != "full"
    if not enable_knowledge and knowledge_path:
        raise ValueError("--knowledge-path requires a knowledge arm")
    for key in LEGACY_STRATEGIES:
        flags[key] = arm in ("full", "full-knowledge")
    flags["knowledge_guided"] = enable_knowledge
    if enable_knowledge:
        policy = config.setdefault("knowledge", {})
        if knowledge_path:
            policy["path"] = str(knowledge_path.resolve())
        policy["retrieval_mode"] = KNOWLEDGE_ARMS.get(arm, "hybrid")
    return check_config(config)


def knowledge_identity(passport, strict):
    url = urlsplit(passport["task_url"])
    task = passport["task"]
    if (url.hostname != "atcoder.jp" or
            not re.fullmatch(r"/contests/[a-zA-Z0-9_-]+/tasks/" + re.escape(task), url.path)):
        raise ValueError(f"Unknown platform identity for {task}")
    return {"canonical_id": "atcoder:" + task, "title": passport["title"],
            "aliases": [passport["task_url"], "trickybugs:" + passport["trickybugs_id"]],
            "strict_benchmark": strict}


def collect_pair(pair, config, output, targets=None):
    number, task, samples, entry = pair
    directory = output / "pairs" / task
    directory.mkdir(parents=True)
    record = {"row": number, "task": task, "started_utc": utc()}
    started = time.monotonic()
    make_validator = partial(accepted_validator, official_samples=samples, review_enabled=False)

    def run_submission(statement, source, profile, state, *, language, **search_options):
        identity = {"knowledge_target": targets[task]} if targets is not None else {}
        report = run(statement, source, profile, state, validator_factory=make_validator, language=language, **identity, **search_options)
        record.update(run_id=report["run_id"], status=report["status"])
        return report

    row = collect_entry(entry.statement, entry.submission, entry.reference, config, output / "state",
                        pipeline_run=run_submission, submission_language=entry.submission_language,
                        reference_language=entry.reference_language)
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
    parser.add_argument("--expected-pairs", choices=(50, 250), type=int, default=50)
    parser.add_argument("--arm", choices=("full", "full-knowledge", *KNOWLEDGE_ARMS), default="full")
    parser.add_argument("--knowledge-path", type=Path)
    parser.add_argument("--split-mode", choices=("strict", "exploratory"), default="strict",
                        help="Strict knowledge retrieval needs documented pre-extraction exclusion per target")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("workers must be positive")
    os.umask(0o077)
    try:
        config = experiment_config(load(args.profile), args.arm, args.knowledge_path)
    except ValueError as exc:
        parser.error(str(exc))
    if args.image:
        config["sandbox"]["image"] = args.image
    config["sandbox"]["image"] = Sandbox(config).validator_runtime_id()
    dataset = args.dataset
    task_samples = dataset_tasks(dataset, expected_pairs=args.expected_pairs)
    entries = list(load_manifest(dataset / "manifest.json", args.output / "observations.jsonl"))
    passports = load(dataset / "provenance.json")["pairs"]
    targets = None
    if args.arm != "full":
        targets = {p["task"]: knowledge_identity(p, args.split_mode == "strict") for p in passports}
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

    sources = [*sorted((ROOT / "v2").rglob("*.py")), *sorted((ROOT / "sandbox").glob("*")),
               ROOT / "experiments/validator_eval.py", Path(__file__)]
    snapshot = None
    if targets:
        manifest = (ROOT / config["knowledge"]["path"] / "manifest.json").resolve()
        if manifest.is_file():
            snapshot = {"manifest_sha256": sha(manifest.read_bytes())}
    args.output.mkdir(parents=True, exist_ok=False)
    save_json(args.output / "metadata.json", {
        "started_utc": utc(), "arm": args.arm, "split_mode": args.split_mode if targets else None,
        "config": config, "knowledge_snapshot": snapshot, "review_enabled": False, "workers": args.workers,
        "profile_sha256": sha(args.profile.read_bytes()), "pairs": hashes,
        "dataset": {name: sha((dataset / name).read_bytes()) for name in ("manifest.json", "provenance.json")},
        "sources": {str(p.relative_to(ROOT)): sha(p.read_bytes()) for p in sources if p.is_file()}})
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(partial(collect_pair, config=config, output=args.output, targets=targets), pairs))
    write_jsonl(args.output / "observations.jsonl", (row for _, row in results))
    save_json(args.output / "completion.json", {"finished_utc": utc(), "selected": len(results),
              "results": [record for record, _ in results],
              "observations_sha256": sha((args.output / "observations.jsonl").read_bytes())})


if __name__ == "__main__":
    main()
