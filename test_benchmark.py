"""Exercise the benchmark and checkpoint replay without the Linux executor."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmark import Benchmark
from generation import Engine, Ledger
from generation.transport import Scripted
from judge import Judge


class FixtureJudge:
    def __init__(self, task):
        self.task = task

    def compile(self, source):
        return source

    def check(self, program, text, official=None):
        verdict = "WA" if program == "incorrect" and text == "0\n" else "AC"
        return {"verdict": verdict, "valid_input": True, "reference_ok": True}


class InterruptedJudge(FixtureJudge):
    def check(self, program, text, official=None):
        if program == "incorrect" and text == "0\n":
            raise KeyboardInterrupt
        return super().check(program, text, official)


class BenchmarkTests(unittest.TestCase):
    @staticmethod
    def fixture():
        return {
            "id": "fixture",
            "description": "Check the zero boundary.",
            "tests": [{"input": "1\n", "output": "1\n"}],
            "correct": [{"id": "good", "code": "correct"}],
            "incorrect": [{"id": "bad", "code": "incorrect"}],
        }

    @staticmethod
    def trace(root):
        return [
            json.loads(line) for line in (root / "trace.jsonl").read_text().splitlines()
        ]

    def test_paired_metrics_survive_checkpoint_replay(self):
        task = self.fixture()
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
            trace = self.trace(root)
            manifest = json.loads((root / "manifest.json").read_text())
            runner = (root / "runner.log").read_text()

        self.assertEqual((first.calls, replay.calls), (1, 0))
        self.assertEqual({event["run_id"] for event in trace}, {manifest["run_id"]})
        self.assertEqual(resumed["run_id"], manifest["run_id"])
        self.assertIn("resumed", runner)
        self.assertEqual(
            [e["status"] for e in trace if e["event"] == "model_request"],
            ["reserved", "completed", "cache_hit"],
        )
        self.assertEqual(
            [e["check_attempt"] for e in trace if e["event"] == "candidate_check"],
            [1, 2],
        )
        self.assertIn(
            "confirmed", [e["reason"] for e in trace if e["event"] == "pair_result"]
        )
        for field in ("metrics", "usage", "errors", "solutions", "counterexamples"):
            self.assertEqual(report[field], resumed[field])
        metrics = resumed["metrics"]
        self.assertEqual(metrics["HSR"]["rate"], 1)
        self.assertEqual(metrics["before"]["TNR"]["rate"], 0)
        self.assertEqual(metrics["after"]["TNR"]["rate"], 1)
        self.assertEqual(metrics["after"]["TPR"]["rate"], 1)
        self.assertEqual(metrics["valid_inputs"]["numerator"], 2)
        self.assertEqual(resumed["counterexamples"], {"fixture": ["0\n"]})

    def test_interrupted_run_reuses_model_answer(self):
        reply = {"analysis": "Try zero.", "boundary": ["0\n"], "targeted": []}
        first = Scripted([reply])
        replay = Scripted([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(KeyboardInterrupt):
                self.run_benchmark(self.fixture(), root, first, InterruptedJudge)
            interrupted = self.trace(root)
            self.assertEqual(interrupted[-1]["status"], "interrupted")

            self.run_benchmark(self.fixture(), root, replay)
            resumed = self.trace(root)
            report = json.loads((root / "report.json").read_text())

        self.assertEqual((first.calls, replay.calls), (1, 0))
        self.assertEqual(resumed[: len(interrupted)], interrupted)
        self.assertEqual(len({event["run_id"] for event in resumed}), 1)
        self.assertEqual(len({event["invocation_id"] for event in resumed}), 2)
        self.assertEqual(report["usage"]["requests"], 1)
        self.assertEqual(report["metrics"]["HSR"]["numerator"], 1)

    def test_trace_explains_pair_without_counterexample(self):
        reply = {"analysis": "Try two.", "boundary": ["2\n"], "targeted": []}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.run_benchmark(self.fixture(), root, Scripted([reply, reply]))
            trace = self.trace(root)
            report = json.loads((root / "report.json").read_text())
        result = next(
            e
            for e in trace
            if e["event"] == "pair_result" and e["solution_id"] == "bad"
        )
        self.assertEqual(result["reason"], "all_candidates_accepted")
        self.assertEqual(report["metrics"]["HSR"]["numerator"], 0)

    def test_judge_emits_executor_stages(self):
        task = self.fixture() | {
            "reference": "ref",
            "validator": "val",
            "checker": "check",
            "time_limit_ms": 1000,
            "memory_limit_mb": 64,
        }
        events = []

        def observe(event, status, **details):
            events.append((event, status, details))

        result = {"status": "EXIT", "code": 0, "out": b"1\n", "err": "diagnostic"}
        with patch("judge.compile_cpp", return_value=b"program"), patch(
            "judge.run", return_value=result
        ):
            verdict = Judge(task, observe=observe).check(b"solution", "1\n")
        self.assertEqual(verdict["verdict"], "AC")
        self.assertEqual(
            [e[0] for e in events],
            ["validator", "reference", "reference_checker", "submission", "checker"],
        )
        self.assertEqual(events[3][2]["stderr"], "diagnostic")

    @staticmethod
    def run_benchmark(task, root, transport, judge_factory=FixtureJudge):
        ledger = Ledger(root / "state.sqlite")
        try:
            Benchmark(
                [task],
                Engine(ledger, transport),
                root,
                {"fixture": True},
                judge_factory=judge_factory,
            ).run()
        finally:
            ledger.db.close()
        return transport
