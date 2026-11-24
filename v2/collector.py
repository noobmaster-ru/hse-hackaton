"""Collect offline observations for a manifest of programming problems."""

import argparse
import json
import os
from pathlib import Path
import signal
import sys

from .dataset_io import load_manifest, write_jsonl
from .dataset_run import collect_entry
from .pipeline import check_config


def main(argv=None):
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Collect one JSONL observation per manifest entry.")
    parser.add_argument("manifest", type=Path, help="UTF-8 JSON array of file paths")
    parser.add_argument("output", type=Path, help="destination JSONL file")
    parser.add_argument("--config", type=Path, default=root / "profile.json")
    parser.add_argument("--state", type=Path, default=root / ".state")
    args = parser.parse_args(argv)
    try:
        if args.output.is_dir():
            raise ValueError("Output must be a JSONL file path")
        if args.output.exists() and args.output.samefile(args.config):
            raise ValueError("Output would replace the runtime configuration")
        config = json.loads(args.config.read_bytes())
        check_config(config)
        entries = load_manifest(args.manifest, args.output)
        rows = (collect_entry(entry.statement, entry.submission, entry.reference, config, args.state)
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
