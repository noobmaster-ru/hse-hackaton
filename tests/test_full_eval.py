"""Exercise the full benchmark wrapper with the normal collector and deterministic roles."""

import json
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from experiments.full_eval import collect_pair
from test_generation import Box, Model, config
from test_pipeline import SOURCE, STATEMENT
from v2.dataset_io import ManifestEntry
from v2.dataset_run import collect_entry
from v2.generation import STRATEGIES
from v2.pipeline import run
from v2.roles import Agents


class FullEvaluationTests(unittest.TestCase):
    def test_official_samples_and_builder_only_flow_through_selection_and_reference(self):
        model, submission_box = Model(), Box()
        def submit_reference(source, stdin, limits, directory):
            (directory / "program.stdout").write_bytes(b"reference output\n")
            return {"status": "normal", "execution_count": 1, "artifacts": {"program.stdout": "program.stdout"}}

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
            record, row = collect_pair((1, "fixture", [sample], entry), config(STRATEGIES, 1, 4), out)
            directory = out / "state" / "runs" / record["run_id"]
            report = json.loads((directory / "report.json").read_bytes())
            self.assertEqual(record["status"], "semantic_unknown")
            for kind in ("input", "output"):
                artifact = json.loads((directory / report["validators"][kind]["artifact"]).read_bytes())
                self.assertEqual(artifact["checks"]["official_count"], 1)
                self.assertFalse(artifact["checks"]["review_enabled"])
            self.assertEqual(model.review_calls, 0)
            self.assertEqual(set(STRATEGIES.values()), {c for c, _ in model.requests if c in STRATEGIES.values()})
            self.assertEqual(report["judge_calls"], 1)
            self.assertNotEqual(report["selected_candidate_id"], report["drafts"][-1]["candidate_id"])
            self.assertEqual(len(submission_box.jobs), 4)
            selected = (directory / "candidate.stdin").read_bytes()
            reference_box.submit.assert_called_once()
            self.assertEqual(reference_box.submit.call_args.args[:2], (entry.reference, selected))
            self.assertEqual(row["reference_stdout"], b"reference output\n")
            self.assertEqual(row["submission_stdout"], selected)
            stored = json.loads((out / "pairs/fixture/observation.jsonl").read_bytes())
            self.assertEqual(stored["candidate_stdin"].encode(), selected)
            self.assertEqual(set(stored), set(row))
            self.assertNotIn(entry.reference, repr(model.requests))
