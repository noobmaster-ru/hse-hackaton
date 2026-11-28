"""Exercise the search/verification boundary on independent programs and measured observations."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import time
import unittest

from harness.dataset import Program, TaskSet
from harness.engine import ExperimentEngine, VERIFIED
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import ROOT, configuration
from harness.runtime.sandbox import Docker, Execution, Failure
from harness.runtime.trace import Trace


class MemoryBox:
    def __init__(self, index, behavior):
        self.metadata = {"container_id": str(index)}
        self.programs = {}
        self.behavior = behavior
        self.closed = False
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def perform(self, phase, role, language, data):
        self.calls.append((phase, role, data))
        if phase == "build":
            self.programs[role] = data
            return Execution("success")
        return self.behavior(self, self.programs[role], data)


def numeric(entry, stdin, *outputs):
    if entry == "validate_input":
        return stdin.strip().isascii() and stdin.strip().isdigit()
    reference, submission = outputs
    return "match" if reference.split() == submission.split() else "wrong_answer"


def different(box, program, data):
    return Execution("success", b"other" if program == b"first" else data)


class EngineTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.boxes = []

    def start(self, behavior=different, **settings):
        task = TaskSet("letters", b"Print one number.", Program(b"ref", "py"),
                       {"letters-X": Program(b"first", "cpp"), "letters-Y": Program(b"second", "py")}, {})
        config = configuration(ROOT / "config.json")

        def factory(*_):
            box = MemoryBox(len(self.boxes), behavior)
            self.boxes.append(box)
            return box
        engine = ExperimentEngine(task, config, Artifacts(self.root), Trace("t", self.root, config),
                                  factory=factory, **settings)
        self.addCleanup(engine.__exit__, None, None, None)
        return engine.__enter__()

    def verify(self, engine, checker=numeric):
        return engine.verify_candidate("candidate-0001", checker, checker_source="fixture")

    def test_one_reference_per_exact_input_reports_first_physical_call(self):
        engine = self.start()
        engine.call_origin = {"call_id": 4}
        inputs = [" 1\r\n", " 1\r\n", "1\n"]
        result = engine.test_inputs(inputs)
        self.assertEqual((result["tested"], result["duplicates"]), (2, 1))
        self.assertEqual(len(result["new_candidates"]), 1)  # one preview per target
        self.assertEqual(len(list(self.root.glob("candidates/*.json"))), 2)
        self.assertEqual(engine.report()["raw_candidate_pairs"], 1)
        self.assertEqual(engine.report()["locally_verified_pairs"], 0)
        self.assertEqual(engine.report()["executed_pairs"], 2)
        for box in self.boxes:
            self.assertEqual([args[0] for args in box.calls], ["build", "run", "run"])
        result = self.verify(engine)
        self.assertEqual(result["status"], VERIFIED)
        self.assertEqual(result["open_targets"], ["variant-2"])
        self.assertEqual(engine.test_inputs(["2"])["outcome_counts"]["variant-2"]["observed_match"], 1)
        row = engine.report()["solutions"]["letters-X"]
        self.assertEqual((self.root / row["artifact"]).read_bytes(), inputs[0].encode())
        summary = self.root / row["verification"]
        self.assertEqual(json.loads(summary.read_bytes())["observed"], ["wrong_answer"])
        self.assertEqual((summary.parent / "1/input.txt").read_bytes(), inputs[0].encode())
        self.assertEqual(json.loads((summary.parent / "build/environment.json").read_bytes())["container_id"], "3")
        self.assertTrue(self.boxes[3].closed)
        self.assertEqual(engine.report()["milestones"]["first_input"]["physical_calls"], 4)
        self.assertEqual(engine.report()["milestones"]["first_candidate"]["physical_calls"], 4)
        self.assertIsNone(engine.report()["externally_verified_pairs"])

    def test_semantic_equivalence_and_retry_immutable_evidence(self):
        engine = self.start(lambda _, prog, data: Execution("success", b" 1\n" if prog == b"first" else b"1"))
        engine.test_inputs(["1"])
        self.assertEqual(self.verify(engine)["status"], "semantic_match")
        def rejects(entry, *args):
            return True if entry == "validate_input" else "wrong_answer"
        self.assertEqual(self.verify(engine, rejects)["status"], "inconclusive")
        self.assertEqual(engine.open_targets, ["variant-1", "variant-2"])
        summaries = list(self.root.glob("verification/*/*/summary.json"))
        self.assertEqual(len(summaries), 2)
        self.assertEqual({json.loads(p.read_bytes())["status"] for p in summaries}, {"semantic_match", "inconclusive"})
        self.assertEqual(engine.report()["locally_verified_pairs"], 0)

    def test_different_correct_constructive_outputs(self):
        def choices(box, program, data):
            return Execution("success", b"left" if program == b"first" else b"right")
        def interchangeable(entry, stdin, *outputs):
            return True if entry == "validate_input" else ("match" if set(outputs) <= {"left", "right"} else "wrong_answer")
        engine = self.start(choices)
        result = engine.test_inputs(["left right"], detailed=True)
        self.assertEqual(result["new_candidates"][0]["failure_type"], "wrong_answer")
        self.assertEqual(self.verify(engine, interchangeable)["status"], "semantic_match")

    def test_invalid_input_and_changed_class(self):
        def run(box, prog, data):
            if prog == b"first" and "reference" not in box.programs:
                return Execution("runtime_error", metrics={"exit_code": 1})
            return Execution("success", data)
        engine = self.start(run)
        engine.test_inputs(["bad", "13"])
        self.assertEqual(self.verify(engine)["status"], "invalid_input")
        self.assertEqual(len(self.boxes), 3)
        result = engine.verify_candidate("candidate-0002", numeric, checker_source="fixture")
        self.assertEqual((result["status"], result["observed"]), ("not_reproduced", ["observed_match"]))

    def test_reference_failure_or_incomplete_capture_has_no_targets(self):
        def failed(box, program, data):
            return Execution("runtime_error") if data == b"2" else Execution("success", metrics={"stdout_truncated": True})
        engine = self.start(failed)
        r = engine.test_inputs(["1", "2"])
        self.assertEqual(r["reference_issues"], 2)
        self.assertEqual(engine.report()["executed_pairs"], 0)
        self.assertEqual(engine.report()["raw_candidate_pairs"], 0)
        self.assertEqual(len(self.boxes), 1)

    def test_byte_limits_previews_case_budget_dedup_and_provenance(self):
        engine = self.start(max_cases=2)
        engine.config["sandbox"]["max_input_bytes"] = 300
        engine.call_origin = {"call_id": 4, "generator_manifest": "generators/tool.json"}
        result = engine.test_inputs(["x"*300, "x"*300, "1", "excess"], detailed=True)
        self.assertTrue(result["new_candidates"][0]["stdin"]["truncated"])
        self.assertEqual((result["duplicates"], result["tested"], result["remaining_cases"]), (1, 2, 0))
        self.assertEqual(engine.stop_reason, "case_budget")
        manifest = json.loads((self.root / "observations/case-0002/origin.json").read_bytes())
        self.assertEqual(manifest["call_origin"]["generator_index"], 2)
        self.assertIn("UTF-8 bytes", engine.test_inputs(["é"*151])["error"])

    def test_generator_preserves_results_around_rejected_input(self):
        engine = self.start()
        engine.config["sandbox"]["max_input_bytes"] = 2
        result = engine.test_inputs(["2", "oversized", "3"])
        self.assertEqual(result["status"], "invalid_request")
        self.assertEqual((result["tested"], result["rejected_inputs"], len(result["new_candidates"])), (2, 1, 1))
        self.assertEqual(engine.report()["unique_inputs"], 2)

    def test_runtime_class_requires_process_evidence_and_tle_repeats(self):
        def measured(box, prog, data):
            if prog == b"first":
                return Execution("time_limit", metrics={"cpu_seconds": .13, "cpu_limit_seconds": .1})
            if prog == b"second":
                return Execution("runtime_error", metrics={"exit_code": 1, "signal": None})
            return Execution("success", data)
        engine = self.start(measured)
        engine.test_inputs(["22"])
        self.assertEqual(self.verify(engine)["observed"], ["time_limit"]*3)
        self.assertEqual(engine.verify_candidate("candidate-0002", numeric, checker_source="fixture")["observed"],
                         ["runtime_error"])
        self.assertEqual(engine.report()["verification_pairs"], 4)

    def test_administrative_limits_unmeasured_failures_and_native_signals(self):
        statuses = [Execution("local_limit"), Execution("time_limit"), Execution("memory_limit"),
                    Execution("runtime_error", metrics={"executed": False}),
                    Execution("runtime_error", metrics={"signal": 11}), Execution("unknown"),
                    Execution("success", b"other", metrics={"capture_incomplete": True})]
        def observed(box, prog, data):
            return statuses[int(data)] if prog == b"first" else Execution("success", data)
        engine = self.start(observed)
        self.assertFalse(engine.test_inputs([str(i) for i in range(len(statuses))])["new_candidates"])
        self.assertEqual(engine.report()["locally_verified_pairs"], 0)

    def test_cancel_preserves_earlier_candidate_and_actual_execution_counts(self):
        def run(box, program, data):
            return Execution("cancelled") if program == b"second" else different(box, program, data)
        engine = self.start(run)
        with self.assertRaises(KeyboardInterrupt):
            engine.test_inputs([" 90 "])
        self.assertTrue((self.root / "candidates/candidate-0001.json").is_file())
        self.assertEqual((self.root / "observations/case-0001/input.txt").read_bytes(), b" 90 ")
        self.assertEqual(engine.report("cancelled")["executed_pairs"], 2)
        engine.deadline = time.monotonic() - 1
        with self.assertRaises(Failure):
            engine.test_inputs(["more"])
        self.assertEqual(engine.report()["unique_inputs"], 1)


@unittest.skipUnless(os.getenv("V3_DOCKER_TESTS") == "1", "requires rootful Linux Docker")
class DockerVerification(unittest.TestCase):
    def test_algorithmic_execution_and_class_replay(self):
        # Compute sum(1..n). The slow solution uses a finite linear loop, the
        # partial lookup handles a single n, and the last implementation omits n.
        with TemporaryDirectory() as temp:
            root = Path(temp)
            task = TaskSet("sum", b"Read n in [1, 10000000], output the sum 1 through n.",
                           Program(b"n=int(input()); print(n*(n+1)//2)", "py"),
                           {"sum-linear": Program(b"n=int(input())\ns=0\nfor i in range(1,n+1): s+=i\nprint(s)", "py"),
                            "sum-lookup": Program(b"print({1: 1}[int(input())])", "py"),
                            "sum-bound": Program(b"n=int(input()); print(n*(n-1)//2)", "py")},
                           {"cpu": {"effective": .15}, "memory": {"effective": 64*2**20}})
            def checker(entry, stdin, *outputs):
                if entry == "validate_input":
                    return 1 <= int(stdin) <= 10_000_000
                return "match" if outputs[0].split() == outputs[1].split() else "wrong_answer"

            config = configuration(ROOT / "config.json")
            with ExperimentEngine(task, config, Artifacts(root), Trace("integers", root, config), factory=Docker,
                                  deadline=time.monotonic()+120) as engine:
                observations = engine.test_inputs(["10000000\n"])
                self.assertEqual({item["failure_type"] for item in observations["new_candidates"]},
                                 {"time_limit", "runtime_error", "wrong_answer"})
                for item in observations["new_candidates"]:
                    result = engine.verify_candidate(item["candidate_id"], checker, checker_source="trusted fixture")
                    self.assertEqual(result["status"], VERIFIED)
                self.assertEqual(engine.report()["verification_pairs"], 5)
