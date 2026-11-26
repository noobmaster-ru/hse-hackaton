"""Exercise the collector CLI with deterministic model replies and real Docker jobs."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from v2.collector import main
from v2.provider import OpenRouter, Reply
from v2.sandbox import Sandbox


ROOT = Path(__file__).resolve().parents[1]
STATEMENT = "Ввод: одно целое число от 0 до 9.\r\nВыведите это число.  \r\n"
SUBMISSION = '#include <cstdio>\nint main() { std::puts("0"); }\n'
REFERENCE = """// Offline reference fixture
#include <iostream>
int main() { std::cout << std::cin.rdbuf(); }
"""
ACCEPTED = " \t07\r\n"
REASON = 'The fixed "0" misses the nonzero input.  '
SPEC = {"rules": ["One decimal integer."], "time_seconds": None, "memory_mib": None,
        "time_clause": None, "memory_clause": None}
INPUT_VALIDATOR = """def validate_input(stdin):
    token = stdin.strip()
    return None if token.isdigit() and 0 <= int(token) <= 9 else "Expected an integer from 0 to 9."
"""


def review(input_check):
    fixtures = {}
    for name, value, expected in (("normal", "5", True), ("boundary", "0", True), ("malformed", "x", False)):
        fixtures[name] = {"stdin": value if input_check else "5",
                          "expected": expected, "clause_id": 1 if input_check else 2}
        if not input_check:
            fixtures[name]["stdout"] = value
    return {"accepted": True, "findings": [], "fixtures": fixtures}


class CollectorCliTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("V2_DOCKER_TESTS") == "1", "requires the v2 Docker sandbox")
    def test_repair_and_abstention_in_manifest_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = root / "inputs"
            inputs.mkdir()
            sources = {"statement.txt": STATEMENT, "wrong.cpp": SUBMISSION,
                       "other.cpp": "int main() {}", "reference.cpp": REFERENCE}
            for filename, value in sources.items():
                (inputs / filename).write_bytes(value.encode("utf-8"))
            manifest = inputs / "manifest.json"
            entries = [{"statement": "statement.txt", "submission": name, "reference": "reference.cpp"}
                       for name in ("wrong.cpp", "other.cpp")]
            manifest.write_text(json.dumps(entries), encoding="utf-8")
            config = json.loads((ROOT / "profile.json").read_bytes())
            config["tracing"]["enabled"] = False
            config["generation"] = {"strategies": {"logic": True, "boundary": False},
                                    "max_rounds": 1, "max_unique_inputs": 2}
            profile = root / "profile.json"
            profile.write_text(json.dumps(config), encoding="utf-8")
            output = root / "result.jsonl"

            scripted = iter([SPEC, {"code": INPUT_VALIDATOR}, review(True),
                             dict(SPEC, form="single_integer"), review(False),
                             {"stdin": "-1", "hypothesis": "The rejected input exercises a sign assumption."},
                             {"stdin": ACCEPTED, "hypothesis": REASON},
                             {"selected_candidate_id": "c0002"},
                             {"stdin": None, "hypothesis": None}])
            def complete(transport, request):
                return Reply(json.dumps(next(scripted)), {})

            with patch.object(OpenRouter, "complete", autospec=True, side_effect=complete) as calls, \
                 patch.object(Sandbox, "submit", autospec=True, side_effect=Sandbox.submit) as jobs:
                status = main([str(manifest), str(output), "--config", str(profile), "--state", str(root / "state")])
            self.assertEqual(status, 0)
            launched = [(call.args[1], call.args[2]) for call in jobs.call_args_list]
            self.assertEqual(launched, [(SUBMISSION, ACCEPTED.encode()), (REFERENCE, ACCEPTED.encode())])
            self.assertNotEqual(jobs.call_args_list[0].args[4], jobs.call_args_list[1].args[4])
            self.assertEqual(calls.call_count, 9)
            for call in calls.call_args_list:
                self.assertNotIn("Offline reference fixture", str(call.args[1]["messages"]))

            lines = output.read_bytes().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual([json.loads(line) for line in lines], [
                {"statement": STATEMENT, "candidate_stdin": ACCEPTED, "hypothesis": REASON,
                 "reference_stdout": ACCEPTED, "submission_stdout": "0\n"},
                {"statement": STATEMENT, "candidate_stdin": None, "hypothesis": None,
                 "reference_stdout": None, "submission_stdout": None},
            ])
