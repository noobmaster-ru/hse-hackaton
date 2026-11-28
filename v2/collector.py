"""Collect offline observations for a manifest of programming problems."""

import argparse
import os
from pathlib import Path
import signal
import sys

from .cli import SHIPPED_PROFILE, add_profile_arguments, load_profile
from .dataset_io import load_manifest, write_jsonl
from .dataset_run import collect_entry


def main(argv=None):
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Collect one JSONL observation per manifest entry.")
    parser.add_argument("manifest", type=Path, help="UTF-8 JSON array of file paths")
    parser.add_argument("output", type=Path, help="destination JSONL file")
    add_profile_arguments(parser)
    parser.add_argument("--state", type=Path, default=root / ".state")
    args = parser.parse_args(argv)
    try:
        if args.output.is_dir():
            raise ValueError("Output must be a JSONL file path")
        if args.output.exists() and args.output.samefile(args.config or SHIPPED_PROFILE):
            raise ValueError("Output would replace the runtime configuration")
        config = load_profile(args)
        entries = load_manifest(args.manifest, args.output)
        rows = (collect_entry(entry.statement, entry.submission, entry.reference, config, args.state,
                              submission_language=entry.submission_language, reference_language=entry.reference_language,
                              problem_id=entry.problem_id, target_id=entry.target_id, peers=entry.peers, comparison=entry.comparison)
                for entry in entries)
        write_jsonl(args.output, rows)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Collection failed: {error}\n")
    return 0


def stop(signum, frame):
    # Exit the whole batch even when the pipeline handles KeyboardInterrupt locally.
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    sys.exit(main())
