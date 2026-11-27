"""Thin two-file adapter for the development profile."""

import argparse
import json
import os
from pathlib import Path
import signal
import sys

from .cli import add_profile_arguments, dispatch_collection, load_profile
from .pipeline import run


def interrupt(signum, frame):
    raise KeyboardInterrupt


def main():
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Propose one countertest for a C++ submission.")
    parser.add_argument("statement", type=Path, help="UTF-8 problem statement")
    parser.add_argument("source", type=Path, help="UTF-8 C++ source")
    add_profile_arguments(parser)
    parser.add_argument("--state", type=Path, default=root / ".state")
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupt)
    try:
        statement = args.statement.read_bytes().decode("utf-8")
        source = args.source.read_bytes().decode("utf-8")
        config = load_profile(args)
        report = run(statement, source, config, args.state)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Configuration or input error: {error}\n")
    directory = args.state.resolve() / "runs" / report["run_id"]
    print(json.dumps({"run_id": report["run_id"], "status": report["status"],
                      "report": str(directory / "report.json"), "log": str(directory / "events.jsonl"),
                      "candidate": str(directory / "candidate.input") if "candidate" in report["artifacts"] else None,
                      "trace": report["trace"]}, ensure_ascii=False))
    return 2 if report["status"] in {"provider_error", "malformed_response", "validator_failure",
                                    "infrastructure_error", "interrupted"} else 0


if __name__ == "__main__":
    dispatch_collection(__package__)
    sys.exit(main())
