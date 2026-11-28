from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import unittest
from unittest.mock import patch

from acceptance.cover_catalog import audit_prior, catalog_task, open_ids
from harness.runtime.config import ROOT, configuration
from harness.runtime.sandbox import Execution
from harness.dataset import TaskSet
from tests.test_harness_engine import MemoryBox, NumberContract


class CatalogFollowup(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "live"
        self.dataset = self.root / "data"
        self.src = self.live/"tasks/1"
        self.src.mkdir(parents=True)
        self.rows = {"1-1": {"status": "verified", "observations": 1},
                     "1-2": {"status": "open", "observations": 1}}
        self.prior = {"solutions": self.rows, "shared_inputs": 1, "target_inputs": {"1-2": 2},
                      "agent": {"wall_time_seconds": 2}}
        for i in range(3):
            d = self.src / "observations" / str(i)
            d.mkdir(parents=True)
            digest = hashlib.sha256(str(i+1).encode()).hexdigest()
            (d/"origin.json").write_text(json.dumps({"sha256": digest, "target":"1-2" if i else None}))
        self.cfg = configuration(ROOT/"config.json")
        (self.dataset/"1").mkdir(parents=True)
        for name, data in {"statement.md":"number","1-correct.py":"ref","1-1.py":"first","1-2.py":"second"}.items():
            (self.dataset/"1"/name).write_text(data)
        task = TaskSet.load(self.dataset/"1",self.cfg)
        from harness.runtime.artifacts import Artifacts
        task.save(Artifacts(self.src))

    def test_deadline_and_missing_observations(self):
        self.assertEqual(open_ids(self.rows), ["1-2"])
        self.prior["agent"]["wall_time_seconds"]=603
        summary = catalog_task("1", self.prior, self.live, self.dataset, self.root/"out", self.cfg,
                               {"shared_cases": 200, "target_cases":50, "task_seconds":1000})
        self.assertEqual(summary["stop_reason"],"wall_budget")
        self.assertEqual(summary["remaining_at_start"]["wall_seconds"],0)
        self.prior["shared_inputs"] = 3
        with self.assertRaises(ValueError):
            audit_prior(self.src,self.prior)

    def test_reuses_budget_excludes_prior_hashes_and_freezes_original(self):
        before = {p: p.read_bytes() for p in self.src.rglob("*") if p.is_file()}
        budgets = {"task_seconds":600,"shared_cases":4,"target_cases":4}
        boxes=[]
        def make(*args):
            obj=MemoryBox(len(boxes),lambda b,p,d: Execution("success",d))
            boxes.append(obj)
            return obj
        class Family(NumberContract):
            def generate(self, family, seed, count, scale):
                # The first candidate always repeats prior live input 1.
                return iter([b"1", *(str(seed+i).encode() for i in range(count-1))])
        with patch("harness.dataset.KNOWN_STATEMENTS", {hashlib.sha256(b"number").hexdigest(): "1"}), \
                patch("acceptance.cover_catalog.contract_for",return_value=Family()):
            result = catalog_task("1", self.prior,self.live,self.dataset,self.root/"out",self.cfg,budgets,make)
        self.assertEqual(set(result["solutions"]),{"1-2"})
        self.assertEqual(result["remaining_at_start"]["target_inputs"],{"1-2":2})
        self.assertGreater(result["counts"]["excluded_prior_inputs"],0)
        self.assertGreater(result["shared_inputs"],0)
        self.assertLessEqual(result["shared_inputs"] + 1,4)
        self.assertLessEqual(result["target_inputs"].get("1-2",0)+2,4)
        self.assertEqual(before,{p:p.read_bytes() for p in self.src.rglob("*") if p.is_file()})
