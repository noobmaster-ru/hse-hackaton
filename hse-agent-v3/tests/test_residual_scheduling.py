"""Reserved model turns and feedback on empty contest experiments."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest

from harness.runtime.artifacts import Artifacts
from harness.runtime.sandbox import Execution
from harness.runtime.config import ROOT, configuration
from harness.runtime.trace import Trace
from harness.agent import run_agent
from harness.dataset import Program, TaskSet
from harness.engine import ExperimentEngine
from harness.generated import ExperimentTools
from tests.test_harness_agent import QueueProvider, answer, call
from tests.test_harness_engine import MemoryBox, NumberContract


class ResidualScheduling(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        task = TaskSet("p", b"Return input.", Program(b"ref", "py"),
                       {s: Program(s.encode(), "py") for s in ("p-1", "p-2")}, {})
        cfg = configuration(ROOT / "config.json")
        engine = ExperimentEngine(task, cfg, Artifacts(self.root), Trace("test", self.root, {}),
                                  contract=NumberContract(),
                                  factory=lambda *_: MemoryBox(0, lambda box, src, data: Execution("success", data)))
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(engine)
        self.tools = ExperimentTools(engine, cfg, None, engine.deadline)
        stack.enter_context(self.tools.helpers)

    def run_search(self, provider, count):
        return run_agent(self.tools, provider=provider, max_calls=count,
                         model_config={"request_interval_seconds": 0, "max_wall_seconds": 10})

    def test_each_open_target_gets_its_turn_after_an_invalid_candidate(self):
        bad = {"family": "explicit", "inputs": ["invalid"], "target": "p-1"}
        provider = QueueProvider(
            answer(call("screen", "screen_families", {"count_per_family": 1})),
            answer(call("r1", "read_submission", {"target": "p-1"})),
            answer(call("bad", "run_family", bad)),
            answer(call("r2", "read_submission", {"target": "p-2"})),
            answer(call("good", "run_family", {"family": "explicit", "inputs": ["2"], "target": "p-2"})),
            answer(call("repeat", "run_family", bad)))
        stats = self.run_search(provider, 6)
        self.assertEqual((stats["empty_experiments"], stats["tool_errors"]), (2, 0))
        self.assertEqual(self.tools.engine.counts["invalid_inputs"], 1)
        self.assertEqual(self.tools.engine.target_counts, {"p-2": 1})
        for request, sid, names in zip(provider.requests[1:5], ["p-1", "p-1", "p-2", "p-2"],
                                       [["read_submission"], ["run_family", "generate_family"]] * 2):
            self.assertCountEqual([t["function"]["name"] for t in request["tools"]], names)
            for tool in request["tools"]:
                parameters = tool["function"]["parameters"]
                self.assertIn("target", parameters["required"])
                self.assertEqual(parameters["properties"]["target"]["enum"], [sid])
        obj = json.loads((self.root / "agent/calls/006/tool-01.json").read_text())["result"]
        self.assertEqual(obj["status"], "repeated_empty_experiment")
        self.assertEqual(obj["first_call"], 3)
        self.assertIn("positive decimal", obj["invalid_example"])

    def test_reserved_target_enforced_by_dispatch(self):
        provider = QueueProvider(answer(call("s", "screen_families", {"count_per_family": 1})),
                                 answer(call("m", "read_submission", {"target": "p-2"})))
        stats = self.run_search(provider, 2)
        self.assertEqual(stats["tool_errors"], 1)
        self.assertIn("target=p-1", (self.root / "agent/calls/002/tool-01.json").read_text())

    def test_catalog_never_offers_source_or_targeted_generation(self):
        self.tools.catalog_only = True
        provider = QueueProvider(answer(call("screen", "screen_families", {"count_per_family": 1})),
                                 answer(call("check", "check_contract", {})))
        self.run_search(provider, 2)
        for request in provider.requests:
            names = {t["function"]["name"] for t in request["tools"]}
            self.assertTrue(names.isdisjoint({"read_submission", "generate_family", "run_family"}))

    def test_exhausted_target_budget_offers_shared_generation(self):
        from harness.profile import Profile
        engine = self.tools.engine
        engine.shared = 1
        engine.target_counts.update(engine.target_limits)
        profile = Profile(self.tools)
        profile.messages.append({"role": "assistant", "content": "Source inspected"})
        profile.read_targets.update(engine.solutions)
        offers = {t["function"]["name"]: t["function"] for t in profile.request_tools("hse", self.tools)}
        for name in ("run_family", "generate_family"):
            self.assertNotIn("target", offers[name]["parameters"]["properties"])
        self.assertIn("screen_families", offers)

    def test_attempt_against_spent_budget_recovers_with_one_shared_screen(self):
        from harness.profile import Profile
        engine = self.tools.engine
        engine.shared = 1
        engine.target_counts.update(engine.target_limits)
        profile = Profile(self.tools)
        profile.messages.append({"role": "assistant", "content": "Source inspected"})
        result = profile.dispatch(self.tools, "run_family", {"family": "natural", "target": "p-1"})
        self.assertEqual(result["status"], "budget_exhausted")
        offers = profile.request_tools("hse", self.tools)
        self.assertEqual([tool["function"]["name"] for tool in offers], ["screen_families"])
        profile.dispatch(self.tools, "screen_families", {"count_per_family": 1})
        self.assertFalse(profile.retry_shared_screen)
