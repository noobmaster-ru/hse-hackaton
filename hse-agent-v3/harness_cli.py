#!/usr/bin/env python3
"""Standalone entry point. Resolves packages beside this file under python -I."""
import os
from pathlib import Path
import signal
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))


def cancel(*_):
    raise KeyboardInterrupt()


if __name__ == "__main__":
    from harness.batch import main
    signal.signal(signal.SIGTERM, cancel)
    os.umask(0o077)
    sys.exit(main())
