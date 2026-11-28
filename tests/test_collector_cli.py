"""Exercise the collector CLI with deterministic model replies and real Docker jobs."""

import json
import hashlib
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
SUBMISSION = 'print("0")\n'
REFERENCE = """// Offline reference fixture
#include <iostream>
int main() { std::cout << std::cin.rdbuf(); }
"""
ACCEPTED = " \t07\r\n"
REASON = 'The fixed "0" misses the nonzero input.  '
SPEC = {"rules": ["One decimal integer."], "time_seconds": None, "memory_mib": None,
        "time_clause": None, "memory_clause": None}
INPUT_VALIDATOR = """def validate_input(input):
    token = input.strip()
    return None if token.isdigit() and 0 <= int(token) <= 9 else "Expected an integer from 0 to 9."
"""


class CollectorCliTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("V2_DOCKER_TESTS") == "1", "requires the v2 Docker sandbox")
    def test_repair_and_cache_confirmation_in_manifest_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = root / "inputs"
            inputs.mkdir()
            sources = {"statement.txt": STATEMENT, "wrong.py": SUBMISSION,
                       "other.cpp": "int main() {}", "reference.cpp": REFERENCE}
            for filename, value in sources.items():
                (inputs / filename).write_bytes(value.encode("utf-8"))
            manifest = inputs / "manifest.json"
            entries = [{"statement": "statement.txt", "submission": name, "reference": "reference.cpp", "comparison": "tokens"}
                       for name in ("wrong.py", "other.cpp")]
            manifest.write_text(json.dumps(entries), encoding="utf-8")
            config = json.loads((ROOT / "profile.json").read_bytes())
            config["sandbox"]["image"] = os.environ.get("V2_TEST_IMAGE", config["sandbox"]["image"])
            config["modules"].update(input_validation=True, output_validation=True)
            config["tracing"]["enabled"] = False
            config["generation"] = {"strategies": {"logic": True, "boundary": False},
                                    "max_rounds": 1, "max_unique_inputs": 2, "local_attempts": 1}
            profile = root / "profile.json"
            profile.write_text(json.dumps(config), encoding="utf-8")
            output = root / "result.jsonl"

            scripted = iter([SPEC, {"code": INPUT_VALIDATOR}, {"findings": []},
                             dict(SPEC, form="single_integer"), {"findings": []},
                             {"input": "-1", "hypothesis": "The rejected input exercises a sign assumption."},
                             {"input": ACCEPTED, "hypothesis": REASON},
                             {"selected_candidate_id": "c0002"}])
            def complete(transport, request):
                if request["response_format"]["json_schema"]["name"] == "round_feedback":
                    return Reply(json.dumps({"comment": "c0002 ran. Which boundary changes the answer?"
                                             if ACCEPTED.strip() in request["messages"][-1]["content"] else
                                             "No records. Which boundary is legal?"}), {})
                return Reply(json.dumps(next(scripted)), {})

            with patch.object(OpenRouter, "complete", autospec=True, side_effect=complete) as calls, \
                 patch.object(Sandbox, "_execute", autospec=True, side_effect=Sandbox._execute) as jobs:
                status = main([str(manifest), str(output), "--config", str(profile), "--state", str(root / "state")])
            self.assertEqual(status, 0)
            launched = [(call.args[1].report["source_sha256"], call.args[2]) for call in jobs.call_args_list]
            self.assertEqual(launched, [(hashlib.sha256(src.encode()).hexdigest(), ACCEPTED.encode())
                                        for src in (SUBMISSION, REFERENCE) * 2 + (sources["other.cpp"], REFERENCE) * 2])
            self.assertNotEqual(jobs.call_args_list[0].args[4], jobs.call_args_list[1].args[4])
            self.assertEqual([c.args[1].report["language"] for c in jobs.call_args_list], ["py", "cpp"] * 2 + ["cpp"] * 4)
            self.assertEqual(calls.call_count, 9)
            for call in calls.call_args_list:
                request = call.args[1]
                if request["response_format"]["json_schema"]["name"] == "generate":
                    self.assertIn(REFERENCE, request["messages"][-1]["content"])
                else:
                    self.assertNotIn("Offline reference fixture", str(request["messages"]))

            lines = output.read_bytes().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual([json.loads(line) for line in lines], [
                {"statement": STATEMENT, "candidate_input": ACCEPTED, "hypothesis": REASON,
                 "reference_output": ACCEPTED, "submission_output": "0\n"},
                {"statement": STATEMENT, "candidate_input": ACCEPTED, "hypothesis": REASON,
                 "reference_output": ACCEPTED, "submission_output": ""},
            ])
