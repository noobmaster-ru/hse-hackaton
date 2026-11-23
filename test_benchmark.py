"""Exercise the benchmark and checkpoint replay without the Linux executor."""

import json
import tempfile
import unittest
from pathlib import Path

from benchmark import Benchmark
from generation import Engine, Ledger
from generation.transport import Scripted


class FixtureJudge:
    def __init__(self, task):
        self.task = task

    def compile(self, source):
        return source

    def check(self, program, text, official=None):
        verdict = "WA" if program == "incorrect" and text == "0\n" else "AC"
        return {"verdict": verdict, "valid_input": True, "reference_ok": True}


class BenchmarkTests(unittest.TestCase):
    def test_paired_metrics_survive_checkpoint_replay(self):
        task = {
            "id": "fixture",
            "description": "Check the zero boundary.",
            "tests": [{"input": "1\n", "output": "1\n"}],
            "correct": [{"id": "good", "code": "correct"}],
            "incorrect": [{"id": "bad", "code": "incorrect"}],
        }
        reply = {
            "analysis": "Zero is omitted.",
            "boundary": ["0\n", "0\n"],
            "targeted": [],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report_path = root / "report.json"
            first = self.run_benchmark(task, root, Scripted([reply]))
            report = json.loads(report_path.read_text())
            replay = self.run_benchmark(task, root, Scripted([]))
            resumed = json.loads(report_path.read_text())

        self.assertEqual((first.calls, replay.calls), (1, 0))
        for field in ("metrics", "usage", "errors", "solutions", "counterexamples"):
            self.assertEqual(report[field], resumed[field])
        metrics = resumed["metrics"]
        self.assertEqual(metrics["HSR"]["rate"], 1)
        self.assertEqual(metrics["before"]["TNR"]["rate"], 0)
        self.assertEqual(metrics["after"]["TNR"]["rate"], 1)
        self.assertEqual(metrics["after"]["TPR"]["rate"], 1)
        self.assertEqual(metrics["valid_inputs"]["numerator"], 2)
        self.assertEqual(resumed["counterexamples"], {"fixture": ["0\n"]})

    @staticmethod
    def run_benchmark(task, root, transport):
        ledger = Ledger(root / "state.sqlite")
        try:
            Benchmark(
                [task],
                Engine(ledger, transport),
                root,
                {"fixture": True},
                judge_factory=FixtureJudge,
            ).run()
        finally:
            ledger.db.close()
        return transport
