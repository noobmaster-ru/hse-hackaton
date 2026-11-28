import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from harness.runtime.artifacts import Artifacts
from harness.runtime.config import ROOT, configuration
from harness.runtime.trace import Trace
from harness import batch
from harness.dataset import TaskSet
from harness.generated import ExperimentTools, GeneratedContract


def make_task(base, pid="1"):
    path = base / pid
    path.mkdir()
    (path / "statement.md").write_text("Print twice the integer on the first line. Time limit: 1 s")
    (path / f"{pid}-correct.py").write_text("print(2 * int(input()))")
    (path / f"{pid}-1.py").write_text("print(int(input()))")
    return path


class BatchTests(unittest.TestCase):
    def test_fair_global_limit_and_complete_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            make_task(base)
            make_task(base, "2")
            def search(task, cfg, files, trace, allowance, args):
                for i in range(allowance):
                    files.json(f"agent/calls/{i:03}/request.json", {})
                return {"status": "completed", "solutions": {sid: {"status": "open"} for sid in task.submissions}}
            with patch.object(batch, "search", side_effect=search):
                self.assertEqual(batch.main(["--dataset", tmp, "--max-calls", "5", "--runs-dir", str(base/"runs")]), 0)
            report, = (base/"runs").glob("*/result.json")
            data = json.loads(report.read_bytes())
            self.assertEqual([d["llm_calls"] for d in data["tasks"].values()], [2, 3])
            self.assertEqual((data["llm_calls"], data["pairs"], data["coverage"]), (5, 2, {"open": 2}))

    def test_select_one_submission_and_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            directory = make_task(base)
            (directory/"1-2.py").write_text("print(0)")
            def search(task, cfg, files, trace, allowance, args):
                self.assertEqual(list(task.submissions), ["1-2"])
                self.assertEqual(cfg["model"]["provider"], "hse")
                return {"status": "completed", "solutions": {"1-2": {"status": "open"}}}
            with patch.object(batch, "search", side_effect=search):
                self.assertEqual(batch.main(["--dataset", tmp, "--submissions", "1-2", "--llm", "hse-coder-next",
                                             "--runs-dir", str(base/"runs")]), 0)
            report, = (base/"runs").glob("*/result.json")
            self.assertEqual(json.loads(report.read_bytes())["selected_submissions"], {"1": ["1-2"]})
            with self.assertRaisesRegex(ValueError, "Unknown submissions"):
                TaskSet.load(directory, configuration(ROOT/"config.json"), ["1-3"])

    def test_history_requires_the_same_programs(self):
        from harness.prior import prior_coverage
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task = TaskSet.load(make_task(root), configuration(ROOT/"config.json"))
            files = Artifacts(root / "tasks/1")
            task.save(files)
            files.json("result.json", {"solutions":{"1-1":{"matches":3, "observations":4}}})
            files.json("families/family-001/request.json", {"family":"grid","scale":2,"inputs":["PRIVATE_INPUT"]})
            files.json("families/family-001/result.json", {"tested":4})
            context, = prior_coverage([root], task)
            self.assertEqual(context["families"]["grid"], {"scales":[2],"executed_inputs":4})
            self.assertNotIn("PRIVATE_INPUT", json.dumps(context))
            files.bytes("input/1-1.py", b"different source")
            with self.assertRaisesRegex(ValueError, "does not match"):
                prior_coverage([root], task)

    def test_named_catalog_view(self):
        from unittest.mock import Mock
        engine = Mock()
        engine.complete, engine.shared, engine.max_shared = False, 1, 4
        engine.context = {"problem_id":"8"}
        engine.tools = [{"type":"function","function":{"name":n}}
                        for n in ("screen_families","read_submission","run_family","inspect_observation")]
        tools = ExperimentTools(engine, configuration(ROOT/"config.json"), None, time.monotonic()+5)
        tools.catalog_only = True
        self.assertEqual([s["function"]["name"] for s in tools.tools], ["screen_families", "inspect_observation"])
        self.assertIn("error", tools.dispatch("read_submission", {"target": "8-1"}))
        self.assertIn("error", tools.dispatch("run_family", {"family":"explicit", "inputs":["..."]}))
        engine.dispatch.assert_not_called()
        tools.dispatch("screen_families", {"count_per_family": 4})
        engine.dispatch.assert_called_once_with("screen_families", {"count_per_family": 4})
        self.assertFalse(tools.complete)
        engine.shared = 4
        self.assertTrue(tools.complete)

    def test_archive_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = configuration(ROOT/"config.json")
            task = TaskSet.load(make_task(Path(tmp)), cfg)
            self.assertIsNone(task.contract_id)
            self.assertEqual(list(task.submissions), ["1-1"])
            self.assertEqual(task.reference.language, "py")


@unittest.skipUnless(os.getenv("V3_DOCKER_TESTS") == "1", "requires Linux Docker and cgroup v2")
class GeneratedContracts(unittest.TestCase):
    def test_isolated_unknown_task_and_frozen_checker(self):
        from harness.engine import ExperimentEngine
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            files = Artifacts(path)
            cfg = configuration(ROOT / "config.json")
            task = TaskSet.load(make_task(path), cfg)
            dynamic = GeneratedContract()
            trace = Trace("test", path, cfg)
            deadline = time.monotonic() + 60
            src = ("def contract(mode, x, ref, out):\n"
                   "    if mode == 'valid': return len(x.split())==1 and x.strip().isdigit()\n"
                   "    ok = out.split() == [str(2*int(x))]\n"
                   "    return {'status':'match' if ok else 'wrong_answer','detail':'twice the input'}")
            controls = [{"stdin": f"{n}\n", "valid": f"{n*2}\n", "invalid": "oops"} for n in (1, 2)]
            with ExperimentEngine(task, cfg, files, trace, contract=dynamic, deadline=deadline) as engine:
                wrapper = ExperimentTools(engine, cfg, dynamic, deadline)
                with wrapper.helpers:
                    self.assertTrue(wrapper.dispatch("register_contract", {"source": src, "controls": controls})["registered"])
                    self.assertTrue(wrapper.dispatch("check_contract", {})["ok"])
                    self.assertIn("error", wrapper.dispatch("register_contract", {"source": src, "controls": controls}))
                    run = wrapper.dispatch("generate_family", {
                        "source": "def generate(seed, count): return [str(i+3) for i in range(count)]",
                        "seed": 0, "count": 3})
                    self.assertEqual(run["verified"], ["1-1"])
                    record = engine.report()["solutions"]["1-1"]
                    self.assertEqual(record["failure_type"], "wrong_answer")
                    self.assertEqual((path / record["artifact"]).read_bytes(), b"3")
