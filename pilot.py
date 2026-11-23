"""Load pilot inputs, identify the run and acquire its state lock."""

import argparse
import fcntl
import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from benchmark import Benchmark
from data_pilot.loader import MANIFEST, REVISION, iter_bundle, load_custom
from generation import Engine, Ledger, Limits, OpenRouter
from generation.ledger import digest
from generation.transport import MODEL

STATE = Path("/var/lib/codehacker")


def benchmark(tasks, engine, directory, identity):
    Benchmark(tasks, engine, directory, identity).run()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--approved", action="store_true", required=True)
    parser.add_argument("--custom", type=Path)
    args = parser.parse_args()
    tasks = [load_custom(args.custom)] if args.custom else list(iter_bundle())
    root = Path(__file__).resolve().parent
    supplements = root / "data_pilot/calibration.json"
    if not args.custom and supplements.exists():
        labelled = json.loads(supplements.read_text())
        for t in tasks:
            t["negative_probes"] = labelled.get(t["id"], {})
    files = [
        root / "judge.py",
        root / "pilot.py",
        root / "benchmark.py",
        root / "data_pilot/loader.py",
        root / "data_pilot/metrics.py",
        root / "executor/worker.py",
        root / "requirements.txt",
        root / "executor/Dockerfile",
        root / "executor/broker.py",
        root / "executor/scoped-runsc.py",
        *sorted((root / "generation").glob("*.py")),
    ]
    identity = {
        "revision": REVISION if not args.custom else "custom",
        "manifest": (
            digest(tasks)
            if args.custom
            else hashlib.sha256(MANIFEST.read_bytes()).hexdigest()
        ),
        "upstream": "0e6b42ce56348dbbb2dc237b9a0c6d7d0d5544cc",
        "image": (root / "executor/image.id").read_text().strip(),
        "model": MODEL,
        "temperature": 0,
        "reasoning": "none",
        "limits": asdict(Limits()),
        "max_rounds": 2,
        "code": digest([p.read_text() for p in files]),
        "calibration": digest([t.get("negative_probes") for t in tasks]),
    }
    directory = STATE / ("pilot-" + digest(identity)[:20])
    directory.mkdir(exist_ok=True)
    with (directory / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        benchmark(
            tasks,
            Engine(Ledger(directory / "state.sqlite"), OpenRouter()),
            directory,
            identity,
        )


if __name__ == "__main__":
    main()
