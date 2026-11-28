"""Mock E2E through the production agent, native tools, engine and candidate verifier."""
import json
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest

from harness.agent import run_agent
from tests.fixtures.session import CHECKER, GENERATOR, new_session, scripted_session
from tests.test_harness_agent import QueueProvider, answer, call, request_state


class SessionProtocol(unittest.TestCase):
    def test_duplicate_with_pending_uses_next_request_for_verification(self):
        from harness.runtime.openrouter import Reply
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            _, tools = new_session(Path(tmp), stack)
            def check(request):
                self.assertEqual(request_state(request)["remaining_physical_requests"], 2)
                self.assertEqual(request["tool_choice"], {"type": "function", "function": {"name": "verify_candidates"}})
                return answer(call("check-pending", "verify_candidates", {"python_code": CHECKER}))
            provider = QueueProvider(answer(call("observe", "test_input", {"stdin": "ab\n"})),
                                     answer(call("same-input", "test_input", {"stdin": "ab\n"})),
                                     check, Reply("Done.", {}, finish_reason="stop"))
            stats = run_agent(tools, max_calls=4, provider=provider,
                              model_config={"request_interval_seconds": 0, "max_wall_seconds": 5})
            self.assertEqual(stats["llm_calls"], 4)
            self.assertEqual(provider.requests[-1]["tool_choice"], "auto")

    def test_generator_error_alternative_answer_and_true_wrong_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, _, provider, summary = scripted_session(root)
            self.assertEqual((summary["llm_calls"], summary["tool_errors"], summary["stop_reason"]),
                             (6, 1, "model_finished"))
            expected = {"test_input", "run_generator", "verify_candidates"}
            self.assertEqual({t["function"]["name"] for t in provider.requests[0]["tools"]}, expected)
            self.assertTrue(all(r["tools"] == provider.requests[0]["tools"] for r in provider.requests))
            results = [json.loads(p.read_bytes())["result"] for p in sorted((root / "agent/calls").glob("*/tool-*.json"))]
            self.assertIn("error", results[0])
            self.assertEqual((results[1]["tested"], results[1]["state"]["pending_count"]), (1, 1))
            self.assertEqual(results[2]["results"][0]["status"], "semantic_match")
            self.assertEqual(results[3]["tested"], 1)
            self.assertEqual(results[4]["results"][0]["status"], "locally_verified_under_generated_check")
            rows = engine.report()["solutions"]
            self.assertEqual(rows["p-bad"]["failure_type"], "wrong_answer")
            self.assertEqual((root / rows["p-bad"]["artifact"]).read_bytes(), b"abb\n")
            self.assertEqual(rows["p-good"]["status"], "open")
            self.assertEqual(engine.report()["reference_executions"], 2)
            self.assertEqual(engine.report()["submission_executions"], 4)

    def test_early_candidate_survives_search_errors_and_exhausted_case_budget(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            engine, tools = new_session(root, stack)
            engine.max_cases = 2
            generate = {"python_code": GENERATOR, "seed": 0, "count": 1}
            def verify(request):
                state = request_state(request)
                self.assertEqual(request["tool_choice"], {"type": "function", "function": {"name": "verify_candidates"}})
                self.assertIn("verify_candidates", json.loads(request["messages"][-1]["content"])["next_action"])
                self.assertEqual((state["remaining_cases"], state["remaining_physical_requests"]), (0, 1))
                recommended = state["pending_by_target"]["variant-1"]["recommended"]
                self.assertEqual(len(recommended), 1)
                return answer(call("verify", "verify_candidates", {
                    "candidate_ids": [recommended[0]["candidate_id"]], "python_code": CHECKER}))
            provider = QueueProvider(
                answer(call("early", "run_generator", generate)),
                answer(call("invalid", "test_input", {"stdin": 42})),
                answer(call("second", "test_input", {"stdin": "aa\n"})),
                answer(call("no-cases", "run_generator", {**generate, "seed": 1})),
                verify,
            )
            summary = run_agent(tools, provider=provider, max_calls=5,
                                model_config={"request_interval_seconds": 0, "max_wall_seconds": 5})
            self.assertEqual(summary["llm_calls"], 5)
            for request in provider.requests[1:]:
                state = request_state(request)
                self.assertEqual(state["pending_count"], 1)
                self.assertTrue(state["pending_by_target"]["variant-1"]["recommended"])
            self.assertEqual(engine.report()["reference_executions"], 2)
            self.assertEqual(engine.report()["locally_verified_pairs"], 1)
            exhausted = json.loads((root / "agent/calls/004/tool-01.json").read_bytes())
            self.assertEqual(exhausted["result"]["status"], "case_budget_exhausted")
            last = json.loads((root / "agent/calls/005/tool-01.json").read_bytes())["result"]
            self.assertEqual(last["state"]["pending_by_target"], {})
            self.assertEqual(last["state"]["verified_targets"], ["variant-1"])

    def test_renaming_preserves_model_ids_and_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def observe(pid, ids):
                engine, _, provider, _ = scripted_session(root / pid, pid, ids)
                user = json.loads(provider.requests[0]["messages"][1]["content"])
                return user["submissions"], [engine.report()["solutions"][sid]["status"] for sid in ids]
            self.assertEqual(observe("letters", ("letters-bad", "letters-good")),
                             observe("renamed", ("renamed-left", "renamed-right")))
