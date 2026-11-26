"""Run the main pipeline on TrickyBugs50 with public sample fixtures and no model review."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import time

from v2.dataset_io import load_manifest, write_jsonl
from v2.dataset_run import collect_entry
from v2.pipeline import check_config, run
from v2.roles import Agents
from v2.sandbox import Sandbox
from v2.validators import StageFailure, save_json


ROOT = Path(__file__).resolve().parents[1]
HEADER = re.compile(rb"^Sample (Input|Output) ([1-9][0-9]*)[ \t]*\n", re.M)


def utc():
    return datetime.now(timezone.utc).isoformat()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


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


class OfficialSampleAgents(Agents):
    """Replace the review role with a source of labeled fixtures for main's native checker."""

    def __init__(self, config, trace, *, samples, transport=None):
        super().__init__(config, trace, transport)
        self.samples = samples

    def review(self, kind, statement, spec, code, iteration, feedback=None):
        if not self.samples:
            raise StageFailure("validator_failure", "No official sample fixtures supplied")
        fixtures = []
        for number, (stdin, stdout) in enumerate(self.samples, 1):
            fixture = {"category": "official_sample", "stdin": stdin.decode("utf-8"),
                       "expected": True, "clause": f"Sample Input {number}"}
            if kind == "output":
                fixture.update(stdout=stdout.decode("utf-8"), clause=f"Sample Output {number}")
            fixtures.append(fixture)
        self.trace.event("validator.official_fixtures", {"kind": kind, "iteration": iteration},
                         {"source": "statement", "sample_count": len(fixtures), "llm_review": False})
        # No reviewer veto. The native syntax, conflict and fixture checks still decide acceptance.
        return {"accepted": True, "findings": [], "fixtures": fixtures}


def collect_pair(pair, config, output):
    number, task, samples, entry = pair
    directory = output / "pairs" / task
    directory.mkdir(parents=True)
    record = {"row": number, "task": task, "started_utc": utc()}
    started = time.monotonic()
    make_agents = partial(OfficialSampleAgents, samples=samples)

    def run_submission(statement, source, profile, state):
        report = run(statement, source, profile, state, agent_factory=make_agents)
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
    manifest = load(dataset / "manifest.json")
    passports = load(dataset / "provenance.json")["pairs"]
    entries = load_manifest(dataset / "manifest.json", args.output / "observations.jsonl")
    if len(manifest) != 50 or len(passports) != 50:
        raise ValueError("Expected 50 manifest entries and 50 passports")
    pairs, hashes = [], []
    seen = set()
    for number, (raw, entry, passport) in enumerate(zip(manifest, entries, passports, strict=True), 1):
        task = passport["task"]
        if (not re.fullmatch(r"[a-z0-9_]+", task) or task in seen or number != passport["row"]
                or raw["statement"] != f"tasks/{task}/statement.txt"):
            raise ValueError(f"Dataset task identity mismatch on row {number}")
        seen.add(task)
        if any(getattr(entry, field) is None for field in ("statement", "submission", "reference")):
            raise ValueError(f"Incomplete dataset entry {number}")
        digests = {f: sha(getattr(entry, f).encode()) for f in ("statement", "submission", "reference")}
        if digests != passport["sha256"]:
            raise ValueError(f"Source digest mismatch on row {number} ({task})")
        samples = official_pairs(entry.statement.encode(), passport["sample_pairs"])
        pairs.append((number, task, samples, entry))
        hashes.append({"row": number, "task": task, "sample_pairs": len(samples),
                       **{k + "_sha256": v for k, v in digests.items()}})
    if sum(h["sample_pairs"] for h in hashes) != 161:
        raise ValueError("Expected 161 official sample pairs")

    sources = [*sorted((ROOT / "v2").glob("*.py")), *sorted((ROOT / "sandbox").glob("*")), Path(__file__)]
    args.output.mkdir(parents=True, exist_ok=False)
    save_json(args.output / "metadata.json", {
        "started_utc": utc(), "config": config, "review_enabled": False, "workers": args.workers,
        "fixture_source": "official_statement_samples", "base_commit": "7ac138bbe977f386ec42781a0855556bdb24ff8b",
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
