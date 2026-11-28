"""Single-pair command for the one-call baseline."""
import argparse
import json
import os
from pathlib import Path
import signal
import sys

from ..language import Language
from ..cli import add_profile_arguments, dispatch_collection, load_profile
from .inference import infer


def _read_input(path):
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def main(argv=None):
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Propose one contest test with one Logic Generator call.")
    parser.add_argument("statement", type=Path)
    parser.add_argument("submission", type=Path)
    add_profile_arguments(parser)
    parser.add_argument("--state", type=Path, default=root / ".state-baseline")
    args = parser.parse_args(argv)
    os.umask(0o077)
    signal.signal(signal.SIGTERM, _interrupt)
    try:
        config = load_profile(args)
        report = infer(_read_input(args.statement), _read_input(args.submission), config, args.state,
                       language=Language.from_path(args.submission))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Configuration or input error: {error}\n")
    directory = args.state.resolve() / "runs" / report["run_id"]
    print(json.dumps({"run_id": report["run_id"], "status": report["status"],
                      "llm_calls": report["llm_calls"], "report": str(directory / "report.json"),
                      "log": str(directory / "events.jsonl"),
                      "candidate": str(directory / "candidate.input") if "candidate" in report["artifacts"] else None}))
    return 0 if report["status"] in {"candidate_generated", "no_candidate"} else 2


if __name__ == "__main__":
    dispatch_collection(__package__)
    sys.exit(main())
