import json
from functools import partial
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from experiments.full_eval import OfficialSampleAgents, collect_pair, official_pairs
from test_generation import Box, Model, config
from test_pipeline import SOURCE, STATEMENT
from v2.dataset_io import ManifestEntry
from v2.dataset_run import collect_entry
from v2.generation import STRATEGIES
from v2.pipeline import run
from v2.validators import StageFailure


class MainNoReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name)
        self.cfg = config(STRATEGIES, 1, 4)

    def exercise(self, samples, model=None):
        self.model = model or Model()
        self.box = Box()
        agents = partial(OfficialSampleAgents, samples=samples, transport=self.model)
        return run(STATEMENT, SOURCE, self.cfg, self.output, agent_factory=agents,
                   sandbox_factory=lambda _: self.box)

    def test_official_samples_and_all_four_strategies_through_collector(self):
        model, box = Model(), Box()
        reference = Mock()

        def execute_reference(source, candidate, limits, directory):
            (directory / "program.stdout").write_bytes(b"reference output\n")
            return {"status": "normal", "execution_count": 1, "artifacts": {"program.stdout": "program.stdout"}}

        reference.submit.side_effect = execute_reference
        entry = ManifestEntry(STATEMENT, SOURCE, "// PRIVATE_REFERENCE")
        samples = [(b"1\r\n", b"2\n"), (b"7\n", b"8\r\n")]
        with patch("v2.roles.OpenRouter", return_value=model), \
             patch("experiments.full_eval.run", partial(run, sandbox_factory=lambda _: box)), \
             patch("experiments.full_eval.collect_entry", partial(collect_entry, sandbox_factory=lambda _: reference)):
            record, row = collect_pair((1, "fixture", samples, entry), self.cfg, self.output)
        directory = self.output / "state" / "runs" / record["run_id"]
        report = json.loads((directory / "report.json").read_bytes())
        self.assertEqual(report["status"], "semantic_unknown")
        self.assertEqual(report["judge_calls"], 1)
        self.assertEqual(len(box.jobs), 4)
        self.assertEqual({name for name, _ in model.requests if name in STRATEGIES.values()}, set(STRATEGIES.values()))
        self.assertEqual(model.review_calls, 0)
        self.assertNotIn(entry.reference, repr(model.requests))
        candidate = (directory / "candidate.stdin").read_bytes()
        reference.submit.assert_called_once()
        self.assertEqual(reference.submit.call_args.args[:2], (entry.reference, candidate))
        self.assertEqual(row["reference_stdout"], b"reference output\n")
        self.assertEqual(row["submission_stdout"], candidate)
        events = [json.loads(line) for line in (directory / "events.jsonl").read_bytes().splitlines()]
        self.assertEqual(sum(e["name"] == "validator.syntax" for e in events), 2)
        checked = [(e["input"]["kind"], e["input"]["fixture"]["stdin"], e["input"]["fixture"].get("stdout"))
                   for e in events if e["name"] == "validator.fixture" and e["output"]["agrees"]]
        self.assertEqual(checked, [("input", "1\r\n", None), ("input", "7\n", None),
                                   ("output", "1\r\n", "2\n"), ("output", "7\n", "8\r\n")])

    def test_failed_official_fixture_goes_to_original_builder_then_stops(self):
        with patch.object(Box, "validate_input", return_value={"status": "reject", "rule": "wrong lower bound"}) as checks:
            report = self.exercise([(b"4\n", b"12\n")])
        self.assertEqual(report["status"], "validator_failure")
        self.assertEqual(len(self.box.syntax_checks), 1 + self.cfg["repairs"]["validator"])
        self.assertEqual(checks.call_count, len(self.box.syntax_checks))
        self.assertFalse(self.box.jobs)
        self.assertTrue((self.output / "cache").is_dir())
        self.assertFalse(list((self.output / "cache").rglob("*.json")))
        builds = [req for name, req in self.model.requests if name == "build"]
        self.assertIn("mismatches", builds[1]["messages"][-1]["content"])
        self.assertEqual(self.model.review_calls, 0)

    def test_scalar_wrong_shape_fails_closed(self):
        report = self.exercise([(b"1\n", b"two tokens\n")])
        self.assertEqual(report["status"], "validator_failure")
        self.assertEqual(self.model.review_calls, 0)
        self.assertFalse(self.box.jobs)

    def test_missing_samples_fail_closed_and_byte_boundaries_preserved(self):
        agent = OfficialSampleAgents(self.cfg, Mock(), samples=[], transport=Mock())
        with self.assertRaises(StageFailure):
            agent.review("input", "", {}, "", 0)
        agent.transport.complete.assert_not_called()
        with self.assertRaises(ValueError):
            official_pairs(b"Sample Output 1\n2\n", 1)
        with self.assertRaises(ValueError):
            official_pairs(b"no samples", 0)
        self.assertEqual(official_pairs(b"Sample Input 1\n1  \n\nSample Output 1\n2\n", 1),
                         [(b"1  \n", b"2\n")])
