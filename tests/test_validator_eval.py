"""Validator-only evaluation keeps each sampled role independent of search."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from experiments.validator_eval import KINDS, ROOT, generate, official_pairs, selected_roles, trace_metrics
from v2.pipeline import check_config
from v2.roles import Agents
from v2.sandbox import Sandbox


class ValidatorEvaluationTests(unittest.TestCase):
    def test_filtered_role_list_and_sample_boundaries(self):
        with TemporaryDirectory() as tmp:
            history = Path(tmp) / "roles.jsonl"
            rows = [dict(task=n, kind=k, status="malformed_response" if (n, k) == ("a", "input")
                         else "accepted") for n in ("a", "b") for k in KINDS]
            history.write_text("".join(json.dumps(r) + "\n" for r in rows))
            self.assertEqual(selected_roles({"a": 1, "b": 2}, kinds=["input"], failed_from=history),
                             [("a", "input")])
            with self.assertRaises(ValueError):
                selected_roles({"a": 1, "b": 2}, names=["absent"])
        self.assertEqual(official_pairs(b"Sample Input 1\n 3 \n\nSample Output 1\n seven\n", 1),
                         [(b" 3 \n", b" seven\n")])
        with self.assertRaises(ValueError):
            official_pairs(b"Sample Input 1\nthree\n\nSample Output 2\n7\n", 1)

    def test_runner_builds_only_selected_validator(self):
        config = check_config(json.loads((ROOT / "profile.json").read_bytes()))
        config["tracing"]["enabled"] = False
        agents = Mock(spec_set=Agents)
        agents.extract.return_value = {"rules": []}
        agents.build.return_value = {"code": "def validate_input(stdin): return None\n"}
        agents.review.return_value = {"findings": []}
        box = Mock(spec_set=Sandbox)
        box.validator_runtime_id.return_value = "test-runtime"
        box.check_validator_syntax.return_value = {"status": "ok"}
        box.validate_input.return_value = {"status": "accept"}
        tasks = {"sample": ("Read a token.", [(b"legal\n", b"output\n")])}
        with TemporaryDirectory() as tmp, patch("experiments.validator_eval.Agents", return_value=agents), \
                patch("experiments.validator_eval.Sandbox", return_value=box):
            result = generate(("sample", "input"), tasks, config, Path(tmp))
        self.assertEqual((result["status"], result["accepted_attempt"]), ("accepted", 1))
        self.assertEqual(agents.method_calls[0][0], "extract")
        self.assertEqual(set(m[0] for m in agents.method_calls), {"extract", "build", "review"})
        self.assertEqual(set(m[0] for m in box.method_calls),
                         {"validator_runtime_id", "check_validator_syntax", "validate_input"})
        self.assertIn(b"legal\n", [m.args[1] for m in box.validate_input.call_args_list])

    def test_metric_counts_physical_retries_and_forbidden_operations(self):
        def call(op, rev, status):
            return dict(kind="generation", name=op, input={"iteration": rev},
                        output={"status": status}, usage={"total_tokens": 3})
        logs = [call("builder.build", 0, "ok"), call("evaluator.review", 0, "malformed_response"),
                call("evaluator.review", 0, "ok"), call("builder.build", 1, "ok")]
        stats = trace_metrics(logs)
        self.assertEqual([stats[k] for k in ("calls", "response_retries", "retry_recoveries", "code_repairs")],
                         [4, 1, 1, 1])
        self.assertEqual(stats["usage"]["total_tokens"], 12)
        self.assertEqual(stats["review_calls"], 2)
        with self.assertRaises(ValueError):
            trace_metrics(logs, review_enabled=False)
        builder_only = trace_metrics([logs[0], logs[-1]], review_enabled=False)
        self.assertEqual((builder_only["calls"], builder_only["review_calls"]), (2, 0))
        with self.assertRaises(ValueError):
            trace_metrics(logs + [call("judge.judge", 0, "ok")])
