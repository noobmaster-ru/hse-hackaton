"""Mock E2E through the production agent, native tools, engine and candidate verifier."""
import json
from pathlib import Path
import tempfile
import unittest

from tests.fixtures.session import scripted_session


class SessionProtocol(unittest.TestCase):
    def test_generator_error_alternative_answer_and_true_wrong_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, _, provider, summary = scripted_session(root)
            self.assertEqual((summary["llm_calls"], summary["tool_errors"], summary["stop_reason"]),
                             (6, 1, "model_finished"))
            expected = {"test_input", "run_generator", "verify_candidate"}
            self.assertEqual({t["function"]["name"] for t in provider.requests[0]["tools"]}, expected)
            self.assertTrue(all(r["tools"] == provider.requests[0]["tools"] for r in provider.requests))
            results = [json.loads(p.read_bytes())["result"] for p in sorted((root / "agent/calls").glob("*/tool-*.json"))]
            self.assertIn("error", results[0])
            self.assertEqual((results[1]["tested"], len(results[1]["new_candidates"])), (1, 1))
            self.assertEqual(results[2]["status"], "semantic_match")
            self.assertEqual(results[3]["tested"], 1)
            self.assertEqual(results[4]["status"], "locally_verified_under_generated_check")
            rows = engine.report()["solutions"]
            self.assertEqual(rows["p-bad"]["failure_type"], "wrong_answer")
            self.assertEqual((root / rows["p-bad"]["artifact"]).read_bytes(), b"abb\n")
            self.assertEqual(rows["p-good"]["status"], "open")
            self.assertEqual(engine.report()["reference_executions"], 2)
            self.assertEqual(engine.report()["submission_executions"], 4)

    def test_renaming_preserves_model_ids_and_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def observe(pid, ids):
                engine, _, provider, _ = scripted_session(root / pid, pid, ids)
                user = json.loads(provider.requests[0]["messages"][1]["content"])
                return user["submissions"], [engine.report()["solutions"][sid]["status"] for sid in ids]
            self.assertEqual(observe("letters", ("letters-bad", "letters-good")),
                             observe("renamed", ("renamed-left", "renamed-right")))
