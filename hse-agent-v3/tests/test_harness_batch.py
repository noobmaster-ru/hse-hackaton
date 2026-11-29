"""Batch accounting and explicit dataset selection, independent of task identity."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from harness import batch


def make_task(base, pid="one"):
    path = base / pid
    path.mkdir()
    (path / "statement.md").write_text("Return the length of the word. Time limit: 1 s. Memory limit: 64 MiB.")
    (path / f"{pid}-correct.py").write_text("print(len(input()))")
    (path / f"{pid}-copy.py").write_text("print(len(input()))")
    return path


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dataset = self.root / "dataset"
        self.dataset.mkdir()
        make_task(self.dataset, "group-one")
        make_task(self.dataset, "group_two")
        self.opts = ["--dataset", str(self.dataset), "--llm", "hse-coder-next", "--max-calls", "5",
                     "--runs-dir", str(self.root / "out")]

    def simulate(self, reason, extra=(), exit_code=0):
        allowances = []
        def search(task, cfg, files, trace, allowance, args, *, pacing):
            initial = json.loads((files.root.parents[1] / "result.json").read_bytes())
            self.assertEqual(initial["planned_pairs"], len(initial["inventory"]))
            self.assertEqual(cfg["model"]["provider"], "hse")
            allowances.append(allowance)
            for idx in range(allowance if reason == "llm_call_budget" else 1):
                files.json(f"agent/calls/{idx:03}/request.json", {})
            return {"stop_reason": reason, "status": "inconclusive",
                    "solutions": {sid: {"status": "inconclusive", "stop_reason": reason} for sid in task.submissions}}
        with patch.object(batch, "search", side_effect=search):
            self.assertEqual(batch.main([*self.opts, *extra]), exit_code)
        report, = (self.root / "out").glob("*/result.json")
        return json.loads(report.read_bytes()), allowances

    def test_comparison_policy_is_explicit_and_validated(self):
        from harness.runtime.config import ROOT, configuration
        self.assertEqual(configuration(ROOT / "config.json")["output_comparison"], "tokens")
        override = self.root / "settings.json"
        override.write_text(json.dumps({"output_comparison": "lines"}))
        self.assertEqual(configuration(override)["output_comparison"], "lines")
        override.write_text(json.dumps({"output_comparison": "ignore-everything"}))
        with self.assertRaisesRegex(ValueError, "output_comparison"):
            configuration(override)

    def test_restart_profile_can_be_disabled_without_changing_the_quota(self):
        from harness.runtime.config import ROOT, configuration
        defaults = configuration(ROOT / "config.json")
        override = self.root / "settings.json"
        override.write_text(json.dumps({"restart": {"enabled": False}}))
        off = configuration(override)
        self.assertFalse(off["restart"]["enabled"])
        self.assertEqual(off["model"], defaults["model"])
        self.assertGreaterEqual(defaults["restart"]["min_remaining_calls"], 3)
        for invalid in ({"min_remaining_calls": 2}, {"hard_turns": True}, {"max_context_bytes": 0}):
            with self.subTest(invalid=invalid):
                override.write_text(json.dumps({"restart": invalid}))
                with self.assertRaises(ValueError):
                    configuration(override)

    def test_fair_global_limit(self):
        data, allowances = self.simulate("llm_call_budget")
        self.assertEqual(allowances, [2, 3])
        self.assertEqual((data["llm_calls"], data["planned_pairs"], data["processed_pairs"]), (5, 2, 2))
        self.assertEqual((data["coverage"]["inconclusive"], data["local_hsr"], data["external_hsr"]), (2, 0, None))

    def test_quota_preserves_planned_inventory(self):
        self.check_interruption("insufficient_quota")

    def test_task_deadline_continues_and_preserves_actual_coverage(self):
        data, allowances = self.simulate("wall_budget")
        self.assertEqual(allowances, [2, 4])
        self.assertEqual((data["processed_pairs"], data["executed_pairs"]), (2, 0))
        self.assertEqual(data["stop_reason"], "inventory_processed")
        self.assertIsNone(data["externally_verified_pairs"])

    def test_cancel_preserves_planned_inventory(self):
        data, allowances = self.simulate("cancelled", exit_code=130)
        self.assertEqual(allowances, [2])
        self.assertEqual(data["planned_pairs"], 2)
        self.assertEqual(data["status"], "cancelled")

    def check_interruption(self, reason):
        data, allowances = self.simulate(reason)
        self.assertEqual(allowances, [2])
        self.assertEqual((data["llm_calls"], data["planned_pairs"], data["processed_pairs"]), (1, 2, 1))
        self.assertEqual(data["coverage"], {"verified": 0, "inconclusive": 1, "error": 0, "unprocessed": 1})
        self.assertEqual(data["tasks"]["group_two"]["solutions"]["group_two-copy"]["stop_reason"], reason)

    def test_selection_non_numeric_ids(self):
        data, allowances = self.simulate("llm_call_budget", ["--submissions", "group-one-copy"])
        self.assertEqual(allowances, [5])
        self.assertEqual(data["planned_tasks"], ["group-one"])
        self.assertEqual(data["planned_pairs"], 1)
        self.assertEqual(data["selected_submissions"], {"group-one": ["group-one-copy"]})

    def test_ids_that_spell_private_field_names_roundtrip(self):
        from harness.runtime.trace import DatasetID, sanitize
        from harness.dataset import TaskSet
        task = TaskSet.load(make_task(self.dataset, "token"), {})
        self.assertEqual(sanitize({task.problem_id: {"status": "ok", "token": "private"}}, ()),
                         {"token": {"status": "ok", "token": "[redacted]"}})
        self.assertIsInstance(next(iter(task.submissions)), DatasetID)
        data, _ = self.simulate("llm_call_budget", ["--submissions", "token-copy"])
        self.assertEqual(data["tasks"]["token"]["solutions"]["token-copy"]["status"], "inconclusive")
        self.assertEqual(data["selected_submissions"], {"token": ["token-copy"]})
