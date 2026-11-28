"""Offline E2E for one task with a logical counting error and a correct sibling."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest

from harness.agent import run_agent
from tests.fixtures.session import CONTRACT_SOURCE, CONTROLS, new_session, scripted_session
from tests.test_harness_agent import QueueProvider, answer, call


def offered(request):
    return {t["function"]["name"]: t["function"]["parameters"] for t in request["tools"]}


class SessionProtocol(unittest.TestCase):
    def test_shared_directed_verification_and_reduction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine, tools, provider, summary = scripted_session(root)
            self.assertEqual((summary["llm_calls"], summary["tool_errors"], summary["stop_reason"]),
                             (6, 0, "llm_call_budget"))
            offers = [offered(r) for r in provider.requests]
            self.assertEqual(set(offers[0]), {"register_contract", "load_skill"})
            self.assertIn("check_contract", offers[1])
            self.assertNotIn("register_contract", offers[2])
            self.assertNotIn("screen_families", offers[2])
            self.assertNotIn("read_submission", offers[2])
            self.assertNotIn("target", offers[2]["generate_family"]["properties"])
            self.assertIn("screen_families", offers[3])
            self.assertIn("inspect_observation", offers[3])
            self.assertIn("read_submission", offers[3])
            self.assertIn("load_skill", offers[3])
            self.assertNotIn("verified", set().union(*(schema.keys() for schema in offers)))
            evidence = engine.report()["solutions"]
            self.assertEqual(evidence["p-bad"]["failure_type"], "wrong_answer")
            self.assertEqual(evidence["p-good"]["status"], "open")
            self.assertEqual((root / evidence["p-bad"]["artifact"]).read_bytes(), b"aa\n")
            for case_id in ("case-0001", "case-0002", "case-0003"):
                self.assertEqual(set(engine.matrix[case_id]), {"p-bad", "p-good"})
            for case_id, data in (("case-0003", b"book\n"), ("case-0004", b"aa\n")):
                checked = root / "verification/p-bad" / case_id
                self.assertEqual((checked / "1/input.txt").read_bytes(), data)
                search = json.loads((root / "build/p-bad/environment.json").read_bytes())["container_id"]
                replay = json.loads((checked / "build/environment.json").read_bytes())["container_id"]
                self.assertNotEqual(search, replay)
            counts = engine.counts
            self.assertEqual(counts["verification_pairs"], 2)
            self.assertEqual(counts["control_reference_executions"], 2)
            self.assertEqual(engine.shared, 2)

    def test_renaming_task_and_submissions_preserves_behaviour(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def signature(runid, pid, ids):
                engine, _, provider, stats = scripted_session(root / runid, pid, ids, run_id=runid)
                aliases = dict(zip(ids, ("first", "second")))
                def normalize(obj):
                    if isinstance(obj, dict):
                        return {k: normalize(v) for k, v in obj.items()}
                    if isinstance(obj, list):
                        return [normalize(v) for v in obj]
                    return aliases.get(obj, obj)
                return ([normalize(offered(req)) for req in provider.requests],
                        [(engine.files.root / c["artifact"]).read_bytes() for c in engine.cases.values()],
                        [engine.solutions[sid]["status"] for sid in ids], dict(engine.counts),
                        stats["llm_calls"], stats["tool_calls"], stats["stop_reason"])
            first = signature("original", "101", ("101-1", "101-2"))
            second = signature("renamed", "word", ("word-first", "word-next"))
            self.assertEqual(first, second)

    def test_controls_and_rejected_shared_inputs_never_unlock_source(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            engine, tools = new_session(root, stack)
            provider = QueueProvider(
                answer(call("register", "register_contract", {"source": CONTRACT_SOURCE, "controls": CONTROLS})),
                answer(call("qualify", "check_contract", {})),
                answer(call("forged", "report_verified", {"target": "p-good"})),
                answer(call("invalid", "run_family", {"family": "explicit", "inputs": ["123"]})),
                answer(call("repeat", "run_family", {"family": "explicit", "inputs": ["123"]})),
                answer(call("targeted", "run_family", {"family": "explicit", "inputs": ["word"], "target": "p-good"})),
                answer(call("read", "read_submission", {"target": "p-good"})))
            result = run_agent(tools, max_calls=7, provider=provider, model_config={"request_interval_seconds": 0})
            self.assertEqual(result["empty_experiments"], 2)
            self.assertEqual(result["tool_errors"], 3)
            self.assertEqual(result["stop_reason"], "tool_protocol_error")
            self.assertEqual(json.loads((root/"agent/calls/005/tool-01.json").read_bytes())["result"]["first_call"], 4)
            self.assertEqual(tools.stage, "SHARED")
            self.assertEqual(engine.shared, 0)
            self.assertFalse(engine.cases)
            self.assertTrue(all(row["status"] == "open" for row in engine.solutions.values()))
            self.assertTrue(all("read_submission" not in offered(req) for req in provider.requests))
