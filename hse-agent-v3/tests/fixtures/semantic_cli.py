"""Run the production CLI with a deterministic provider for a synthetic Docker exercise."""
from functools import partial
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from harness.agent import run_agent
from tests.test_harness_agent import QueueProvider, answer, call


STATEMENT = b"""Count occurrences of the letter x in a lowercase ASCII word of 1 to 32 letters.
The word may be followed by LF or CRLF. Print a single decimal integer.
Time limit: 1 second
Memory limit: 96 MiB
"""
CONTRACT = """def contract(mode, stdin, ref, out):
    word = stdin.removesuffix('\\n').removesuffix('\\r') if stdin.endswith('\\n') else stdin
    if mode == 'valid':
        return 1 <= len(word) <= 32 and all('a' <= c <= 'z' for c in word)
    def number(s):
        s = s.strip()
        if not s or not s.removeprefix('+').isascii() or not s.removeprefix('+').isdecimal():
            return None
        return int(s)
    expected = word.count('x')
    if number(ref) != expected:
        return {'status': 'inconclusive', 'detail': 'reference does not give requested count'}
    return {'status': 'match' if number(out) == expected else 'wrong_answer', 'detail': 'letter count'}
"""
GENERATOR = """def generate(seed, count, scale):
    return ['a' * scale + ('x' if (seed + i) % 2 else '') + '\\n' for i in range(count)]
"""


def scripted_provider():
    controls = [{"stdin": "b\n", "valid": "0", "invalid": "2"},
                {"stdin": "x\n", "valid": "1", "invalid": "2"}]
    turns = [
        ("register_contract", {"source": CONTRACT, "controls": controls}),
        ("check_contract", {}),
        ("generate_family", {"source": GENERATOR, "count": 2, "seed": 0}),
        ("read_submission", {"target": "letters-variant"}),
        ("run_family", {"family": "explicit", "inputs": ["xx\n"], "target": "letters-variant"}),
    ]
    return QueueProvider(*(answer(call(f"turn-{i}", name, args))
                           for i, (name, args) in enumerate(turns, 1)))


if __name__ == "__main__":
    with patch("harness.batch.run_agent", partial(run_agent, provider=scripted_provider())):
        runpy.run_path(str(ROOT / "harness_cli.py"), run_name="__main__")
