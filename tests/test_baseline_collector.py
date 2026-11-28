"""The evaluator receives committed bytes and preserves even partial observations."""
from functools import partial
import json
from pathlib import Path
import tempfile
import unittest

from v2.baseline.collector import collect, evaluate
from v2.baseline.inference import infer
from v2.provider import Reply
from v2.sandbox import SandboxUnavailable

ROOT = Path(__file__).resolve().parents[1]


class BaselineCollectorTest(unittest.TestCase):
    def test_missing_declared_output_stays_unavailable(self):
        class LostStream:
            def __init__(self, config):
                pass

            def submit(self, source, candidate, limits, directory, *, language):
                return {"status": "normal", "execution_count": 1,
                        "artifacts": {"program.output": "vanished"}}

        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "submission"
            self.assertIsNone(evaluate(directory, "code", b"", {}, LostStream))
            report = json.loads((directory / "report.json").read_bytes())
            self.assertEqual(report["output_read_error"], "FileNotFoundError")

    def test_order_artifacts_and_independent_dispatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state, experiment = root / "private-state", root / "batch"
            config = json.loads((ROOT / "profile.json").read_bytes())
            config["tracing"]["enabled"] = False
            candidate = b"  0\r\n2 "
            (root / "statement").write_text("A contest problem\nTime Limit: 2 sec / Memory Limit: 976 MiB")
            (root / "submission").write_text("incorrect answer")
            (root / "reference.py").write_text("private oracle text")
            manifest = root / "manifest.json"
            common = {"statement": "statement", "submission": "submission", "reference": "reference.py"}
            manifest.write_text(json.dumps([common, {**common, "reference": None}, common,
                                            {**common, "submission": "missing"}, common, common]))
            payload = {"input": candidate.decode(), "hypothesis": "The two terms are reversed."}
            replies = iter([payload, payload, {"input": None, "hypothesis": None}, payload, payload])
            calls, dispatches = [], []
            test = self

            class Transport:
                def complete(self, request):
                    calls.append(request)
                    test.assertNotIn("private oracle text", json.dumps(request["messages"]))
                    return Reply(json.dumps(next(replies)), {"total_tokens": 8}, "provider-id")

            class FakeSandbox:
                def __init__(self, profile):
                    test.assertEqual(profile, config)

                def submit(self, source, data, limits, directory, *, language):
                    test.assertEqual(language, "py" if directory.name == "reference" else "cpp")
                    test.assertEqual(data, candidate)
                    test.assertEqual(limits, {"time_seconds": 2, "time_clause": "Time Limit: 2 sec",
                                              "memory_mib": 976, "memory_clause": "Memory Limit: 976 MiB"})
                    test.assertNotIn(directory, dispatches)
                    records = [json.loads(p.read_bytes()) for p in (state / "runs").glob("*/report.json")]
                    test.assertEqual(len(records), int(directory.parent.name))
                    test.assertTrue(any(r["status"] == "candidate_generated" for r in records))
                    dispatches.append(directory)
                    if directory.parent.name == "0005" and directory.name == "submission":
                        raise SandboxUnavailable("temporary worker outage")
                    if directory.parent.name == "0006" and directory.name == "reference":
                        return {"status": "compile_error", "execution_count": 0, "artifacts": {}}
                    data = b"\xff" if source == "private oracle text" else b""
                    (directory / "program.output").write_bytes(data)
                    return {"status": "normal", "execution_count": 1,
                            "execute": {"exit_status": 0, "output_truncated": False},
                            "artifacts": {"program.output": "program.output"}}

            output = experiment / "observations.jsonl"
            collect(manifest, output, config, state, workers=1,
                    inference=partial(infer, transport=Transport()), sandbox_factory=FakeSandbox)
            rows = [json.loads(line) for line in output.read_bytes().splitlines()]
            self.assertEqual(len(calls), 5)
            self.assertEqual(len(rows), 6)
            self.assertEqual(len(set(dispatches)), 7)
            self.assertEqual(rows[0]["submission_output"], "")
            self.assertEqual(rows[0]["candidate_input"].encode(), candidate)
            self.assertEqual(rows[0]["reference_output"], {"encoding": "base64", "data": "/w=="})
            self.assertEqual(rows[1]["submission_output"], "")
            self.assertIsNone(rows[1]["reference_output"])
            for index in (2, 3):
                self.assertIsNone(rows[index]["candidate_input"])
                self.assertIsNone(rows[index]["submission_output"])
            self.assertIsNone(rows[4]["submission_output"])
            self.assertEqual(rows[4]["reference_output"], rows[0]["reference_output"])
            self.assertIsNone(rows[5]["reference_output"])
            self.assertEqual(rows[5]["submission_output"], "")
            self.assertEqual(len(rows[0]), 5)
            self.assertTrue((experiment / "summary.json").is_file())
            with self.assertRaises(FileExistsError):
                collect(manifest, output, config, state)


if __name__ == "__main__":
    unittest.main()
