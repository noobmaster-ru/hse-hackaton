"""Thin two-file adapter for the development profile."""

import argparse
import json
import os
from pathlib import Path
import signal
import sys

from .cli import add_profile_arguments, dispatch_collection, load_profile
from .language import Language
from .pipeline import run


def interrupt(signum, frame):
    raise KeyboardInterrupt


def main():
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Propose one countertest for a C++ or Python submission.")
    parser.add_argument("statement", type=Path, help="UTF-8 problem statement")
    parser.add_argument("source", type=Path, help="UTF-8 C++ or Python source")
    parser.add_argument("--problem-id", help="shared problem identifier used by grouped manifests")
    parser.add_argument("--target-id", help="label for this submission in the problem history")
    parser.add_argument("--reference", type=Path, help="reference source for in-search comparison")
    parser.add_argument("--comparison", choices=("unknown", "exact", "tokens"), default="unknown")
    add_profile_arguments(parser)
    parser.add_argument("--state", type=Path, default=root / ".state")
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupt)
    try:
        statement = args.statement.read_bytes().decode("utf-8")
        source = args.source.read_bytes().decode("utf-8")
        config = load_profile(args)
        options = {"comparison": args.comparison} if args.comparison != "unknown" else {}
        if args.problem_id is not None:
            options["problem_id"] = args.problem_id
        if args.target_id is not None:
            options["target_id"] = args.target_id
        if args.reference:
            options.update(reference=args.reference.read_bytes().decode("utf-8"),
                           reference_language=Language.from_path(args.reference))
        report = run(statement, source, config, args.state, language=Language.from_path(args.source), **options)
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
