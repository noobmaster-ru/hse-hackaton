"""Run the real CLI with a synthetic contract and a single offline tool response."""
from functools import partial
from hashlib import sha256
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from harness.agent import run_agent
from harness.contracts import CONTRACTS
from harness.dataset import KNOWN_STATEMENTS
from tests.test_harness_agent import QueueProvider, answer, call
from tests.test_harness_engine import NumberContract

statement = b"Print the positive integer. Time limit: 1 s"
if __name__ == "__main__":
    provider = QueueProvider(answer(call("screen", "screen_families", {"count_per_family": 1})))
    with patch.dict(KNOWN_STATEMENTS, {sha256(statement).hexdigest(): "synthetic"}), \
            patch.dict(CONTRACTS, {"synthetic": NumberContract()}), \
            patch("harness.batch.run_agent", partial(run_agent, provider=provider)):
        runpy.run_path(str(ROOT / "harness_cli.py"), run_name="__main__")
