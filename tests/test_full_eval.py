"""Exercise the full benchmark wrapper with the normal collector and deterministic roles."""

import json
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from experiments.full_eval import LEGACY_STRATEGIES, collect_pair, experiment_config, knowledge_identity
from test_generation import Box, Model, config
from test_pipeline import SOURCE, STATEMENT
from v2.dataset_io import ManifestEntry
from v2.dataset_run import collect_entry
from v2.generation import STRATEGIES
from v2.pipeline import run
from v2.roles import Agents


class FullEvaluationTests(unittest.TestCase):
    def test_arms_share_a_budget_and_pass_only_public_identity_to_search(self):
        from experiments.validator_eval import ROOT
        raw = json.loads((ROOT / "profile.json").read_bytes())
        for arm, expected_count in (("full", 4), ("full-knowledge", 5), ("knowledge-bm25", 1)):
            cfg = experiment_config(raw, arm, None)
            self.assertEqual(sum(cfg["generation"]["strategies"].values()), expected_count)
            self.assertEqual(cfg["generation"]["max_rounds"], raw["generation"]["max_rounds"])
            self.assertEqual(cfg["generation"]["max_unique_inputs"], raw["generation"]["max_unique_inputs"])
            if arm == "knowledge-bm25":
                self.assertEqual(cfg["knowledge"]["retrieval_mode"], "bm25_only")
        passport = dict(task="abc1_a", title="Example", task_url="https://atcoder.jp/contests/abc1/tasks/abc1_a?lang=en",
                        trickybugs_id="p001", published_failing_tests=["PRIVATE"], reference="PRIVATE")
        identity = knowledge_identity(passport, True)
        self.assertEqual(identity["canonical_id"], "atcoder:abc1_a")
        self.assertNotIn("PRIVATE", repr(identity))
        self.assertTrue(identity["strict_benchmark"])
        with self.assertRaises(ValueError):
            knowledge_identity({**passport, "task_url": "https://other.test/tasks/abc1_a"}, True)

    def test_official_samples_and_builder_only_flow_through_selection_and_reference(self):
        model, submission_box = Model(), Box()
        def submit_reference(source, input, limits, directory):
            (directory / "program.output").write_bytes(b"reference output\n")
            return {"status": "normal", "execution_count": 1, "artifacts": {"program.output": "program.output"}}

        reference_box = Mock()
        reference_box.submit.side_effect = submit_reference
        entry = ManifestEntry(STATEMENT, SOURCE, "// PRIVATE_REFERENCE_SENTINEL")
        fake_run = partial(run, agent_factory=lambda c, t: Agents(c, t, model),
                           sandbox_factory=lambda c: submission_box)
        fake_collect = partial(collect_entry, sandbox_factory=lambda c: reference_box)
        sample = (b"1\n", b"1\n")
        with TemporaryDirectory() as tmp, patch("experiments.full_eval.run", fake_run), \
             patch("experiments.full_eval.collect_entry", fake_collect):
            out = Path(tmp)
            record, row = collect_pair((1, "fixture", [sample], entry), config(LEGACY_STRATEGIES, 1, 4), out)
            directory = out / "state" / "runs" / record["run_id"]
            report = json.loads((directory / "report.json").read_bytes())
            self.assertEqual(record["status"], "semantic_unknown")
            for kind in ("input", "output"):
                artifact = json.loads((directory / report["validators"][kind]["artifact"]).read_bytes())
                self.assertEqual(artifact["checks"]["official_count"], 1)
                self.assertFalse(artifact["checks"]["review_enabled"])
            self.assertEqual(model.review_calls, 0)
            self.assertEqual({STRATEGIES[k] for k in LEGACY_STRATEGIES},
                             {c for c, _ in model.requests if c in STRATEGIES.values()})
            self.assertEqual(report["judge_calls"], 1)
            self.assertNotEqual(report["selected_candidate_id"], report["drafts"][-1]["candidate_id"])
            self.assertEqual(len(submission_box.jobs), 4)
            selected = (directory / "candidate.input").read_bytes()
            reference_box.submit.assert_called_once()
            self.assertEqual(reference_box.submit.call_args.args[:2], (entry.reference, selected))
            self.assertEqual(row["reference_output"], b"reference output\n")
            self.assertEqual(row["submission_output"], selected)
            stored = json.loads((out / "pairs/fixture/observation.jsonl").read_bytes())
            self.assertEqual(stored["candidate_input"].encode(), selected)
            self.assertEqual(set(stored), set(row))
            self.assertNotIn(entry.reference, repr(model.requests))
