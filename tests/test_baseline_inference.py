"""Verify the one-call experiment independently of Docker and a live model."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

from test_roles import RecordingTransport
from v2.baseline.inference import infer
from v2.provider import ProviderError, Reply
from v2.roles import Agents


ROOT = Path(__file__).resolve().parents[1]
STATEMENT = "Read two integers and print their sum.\r\n"
SOURCE = "// submitted sum.cpp\r\nint main(){}"


class BaselineInferenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "baseline"
        self.config = json.loads((ROOT / "profile.json").read_bytes())
        self.config["tracing"]["enabled"] = False

    def observe(self, transport, statement=STATEMENT, submission=SOURCE):
        report = infer(statement, submission, self.config, self.state, transport=transport)
        directory = self.state / "runs" / report["run_id"]
        saved = json.loads((directory / "report.json").read_bytes())
        self.assertEqual(saved, report)
        events = [json.loads(line) for line in (directory / "events.jsonl").read_bytes().splitlines()]
        calls = [event for event in events if event.get("kind") == "generation"]
        self.assertEqual(len(calls), report["llm_calls"])
        return report, directory, calls

    def test_first_logic_prompt_exact_bytes_and_usage(self):
        for stdin in (" \r\n\t02 3", "0 0\r\n", "", "  "):
            with self.subTest(stdin=stdin):
                draft = {"stdin": stdin, "hypothesis": "Equal values might be counted once."}
                reply = Reply(json.dumps(draft) + "\nEND_RESPONSE", {"prompt_tokens": 9}, "reply-id")
                transport = RecordingTransport(reply)
                report, directory, calls = self.observe(transport)
                self.assertEqual(len(transport.requests), 1)
                control = RecordingTransport(draft)
                Agents(self.config, Mock(), control).generate(STATEMENT, SOURCE, None, None, 0)
                self.assertEqual(transport.requests, control.requests)
                self.assertEqual(calls[0]["name"], "generator.generate")
                self.assertEqual(calls[0]["input"]["request"], transport.requests[0])
                self.assertEqual(calls[0]["output"]["finish_reason"], "stop")
                raw = json.dumps(transport.requests[0]["messages"], ensure_ascii=False,
                                 sort_keys=True, separators=(",", ":")).encode()
                self.assertEqual(report["prompt_sha256"], hashlib.sha256(raw).hexdigest())
                self.assertGreater(report["generation_seconds"], 0)
                self.assertEqual(report["usage"], {"prompt_tokens": 9})
                self.assertEqual(report["status"], "candidate_generated")
                self.assertEqual(report["hypothesis"], draft["hypothesis"])
                self.assertEqual((directory / "candidate.stdin").read_bytes(), stdin.encode())
                self.assertEqual((directory / "statement.txt").read_bytes(), STATEMENT.encode())
                self.assertEqual((directory / "submission.cpp").read_bytes(), SOURCE.encode())
                self.assertEqual({p.name for p in directory.iterdir()},
                                 {"report.json", "events.jsonl", "statement.txt", "submission.cpp", "candidate.stdin"})

    def test_abstention_provider_error_malformed_and_truncated_are_terminal(self):
        for value, status, usage in (
            (Reply('{"stdin":null,"hypothesis":null}', {}), "no_candidate", None),
            (Reply("not JSON", {"completion_tokens": 8}), "malformed_response", {"completion_tokens": 8}),
            (Reply('{"stdin":', {}, finish_reason="length"), "malformed_response", None),
            (ProviderError("TLS connection unavailable"), "provider_error", None),
            (OSError("disk"), "infrastructure_error", None),
        ):
            with self.subTest(status=status, value=value):
                transport = RecordingTransport(value)
                report, directory, calls = self.observe(transport)
                self.assertEqual(len(transport.requests), 1)
                self.assertEqual(report["status"], status)
                self.assertEqual(report["llm_calls"], 1)
                self.assertEqual(report["usage"], usage)
                self.assertIsNone(report["hypothesis"])
                self.assertFalse((directory / "candidate.stdin").exists())
                if isinstance(value, Reply):
                    self.assertEqual(calls[0]["output"]["response"], value.text)
                    self.assertEqual(calls[0]["output"]["finish_reason"], value.finish_reason)

    def test_pairs_are_independent_and_missing_inputs_cost_zero_calls(self):
        draft = {"stdin": "10 18", "hypothesis": "Equal branches."}
        transport = RecordingTransport(draft, draft)
        first, first_dir, _ = self.observe(transport)
        second, second_dir, _ = self.observe(transport, "SECOND STATEMENT", "SECOND SOURCE")
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertNotEqual(first_dir, second_dir)
        messages = transport.requests[1]["messages"]
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertIn("SECOND STATEMENT", messages[1]["content"])
        self.assertIn("SECOND SOURCE", messages[1]["content"])
        for previous in (STATEMENT, SOURCE, draft["hypothesis"]):
            self.assertNotIn(previous, messages[1]["content"])
        self.assertEqual([p.name for p in self.state.iterdir()], ["runs"])
        for statement, submission in ((None, SOURCE), (STATEMENT, None), (None, None)):
            with self.subTest(statement=statement, submission=submission):
                report, directory, _ = self.observe(transport, statement, submission)
                self.assertEqual(report["llm_calls"], 0)
                self.assertEqual(report["generation_seconds"], 0)
                self.assertIsNone(report["usage"])
                self.assertIsNone(report["prompt_sha256"])
                self.assertEqual(report["status"], "missing_input")
                self.assertEqual((directory / "statement.txt").exists(), statement is not None)
                self.assertEqual((directory / "submission.cpp").exists(), submission is not None)
                self.assertEqual(len(transport.requests), 2)

    def test_interruption_is_saved_then_propagated(self):
        transport = RecordingTransport(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            infer(STATEMENT, SOURCE, self.config, self.state, transport=transport)
        directory, = (self.state / "runs").iterdir()
        report = json.loads((directory / "report.json").read_bytes())
        self.assertEqual((report["status"], report["llm_calls"]), ("interrupted", 1))
        self.assertFalse((directory / "candidate.stdin").exists())

    def test_cli_missing_input_in_fresh_interpreter(self):
        profile = self.state.parent / "profile.json"
        profile.write_text(json.dumps(self.config))
        result = subprocess.run([sys.executable, "-m", "v2.baseline", "absent-statement", "absent-source",
                                 "--state", str(self.state), "--config", str(profile)], cwd=ROOT, capture_output=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        fields = json.loads(result.stdout)
        self.assertEqual((fields["status"], fields["llm_calls"], fields["candidate"]), ("missing_input", 0, None))
        self.assertTrue(Path(fields["report"]).is_file())
        self.assertTrue(Path(fields["log"]).is_file())
