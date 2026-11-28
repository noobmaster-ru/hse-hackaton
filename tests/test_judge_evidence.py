import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_generation import Box, Model, config
from test_pipeline import SOURCE, STATEMENT
from v2.pipeline import run
from v2.roles import Agents
from v2.search import compare


class JudgeEvidenceTests(unittest.TestCase):
    def test_late_difference_and_ambiguous_answers(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target, reference = [{"input_sha256": "same", "status": "normal",
                                  "artifacts": {"program.output": name}} for name in ("actual", "reference")]
            candidate = {"sha256": "same", "status": "semantic_unknown", "sandbox": target}
            (root / "actual").write_bytes(b"0 " * 5000 + b"12 7")
            (root / "reference").write_bytes(b"0\n" * 5000 + b"13 7")
            verdict = compare(root, candidate, reference, "tokens")
            self.assertEqual(verdict["verdict"], "confirmed")
            self.assertEqual(verdict["difference"]["index"], 5000)
            self.assertIn("13 7", verdict["difference"]["reference"]["excerpt"])
            self.assertLess(len(json.dumps(verdict)), 600)
            self.assertEqual(compare(root, candidate, reference, "unknown")["verdict"], "unresolved")
            reference["status"] = "runtime_error"
            self.assertEqual(compare(root, candidate, reference, "exact")["reason"], "reference runtime_error")

    def test_duplicate_and_exhaustion_keep_individual_exchanges(self):
        with TemporaryDirectory() as tmp:
            cfg = config(["logic", "boundary"], rounds=3, budget=1)
            cfg["modules"].update(input_validation=False, output_validation=False)
            replies = iter(("2", "3", "2"))
            model = Model({"generate": lambda _: {"hypothesis": "Check equality.", "input": next(replies)},
                           "boundary": lambda _: {"candidates": [{"hypothesis": "Check the limit.", "input": "2"}]}})
            report = run(STATEMENT, SOURCE, cfg, tmp, reference="ref",
                         agent_factory=lambda c,t: Agents(c,t,model), sandbox_factory=lambda _: Box())
            self.assertEqual((report["feedback_calls"], report["judge_calls"], report["reference_jobs"]), (6, 1, 1))
            self.assertEqual(report["exchanges"][2]["local_trials"][0]["status"], "unique_input_budget")
            self.assertEqual(report["exchanges"][4]["records"][0]["duplicate_of"], "c0001")
            self.assertEqual(report["validation"]["input"]["status"], "skipped")
            self.assertEqual(report["selected_comparison"]["verdict"], "match")
            self.assertFalse((Path(tmp) / "cache").exists())
