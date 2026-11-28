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
CHECKER = """def validate_input(stdin):
    word = stdin.removesuffix('\\n').removesuffix('\\r') if stdin.endswith('\\n') else stdin
    return 1 <= len(word) <= 32 and all('a' <= c <= 'z' for c in word)

def compare_outputs(stdin, reference_stdout, submission_stdout):
    def number(s):
        token = s.strip().removeprefix('+')
        return int(token) if token.isascii() and token.isdecimal() else None
    expected = stdin.count('x')
    if number(reference_stdout) != expected:
        return 'inconclusive'
    return 'match' if number(submission_stdout) == expected else 'wrong_answer'
"""
GENERATOR = """def generate(seed, count):
    return ['x' * (2 + seed) + '\\n']
"""


def scripted_provider():
    turns = [
        ("run_generator", {"python_code": "task_statement", "seed": 0, "count": 1}),
        ("test_input", {"stdin": "a\n"}),
        ("run_generator", {"python_code": GENERATOR, "count": 1, "seed": 0}),
        ("verify_candidate", {"candidate_id": "candidate-0001", "python_code": CHECKER}),
        ("verify_candidate", {"candidate_id": "candidate-0003", "python_code": CHECKER}),
    ]
    return QueueProvider(*(answer(call(f"turn-{i}", name, args))
                           for i, (name, args) in enumerate(turns, 1)))


if __name__ == "__main__":
    with patch("harness.batch.run_agent", partial(run_agent, provider=scripted_provider())):
        runpy.run_path(str(ROOT / "harness_cli.py"), run_name="__main__")
