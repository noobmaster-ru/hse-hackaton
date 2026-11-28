from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from harness.runtime.artifacts import Artifacts
from harness.runtime.sandbox import Execution
from harness.runtime.config import ROOT, configuration
from harness.runtime.trace import Trace
from harness.dataset import Program, TaskSet
from harness.engine import ExperimentEngine


class NumberContract:
    def describe(self):
        return {"families": {"natural": "positive integers"}}

    def generate(self, family, seed, count, scale):
        return (str(n + 1).encode() for n in range(count))

    def controls(self):
        return [(b"1", b"1\n", b"2")]

    def validate(self, data):
        if not (data.isdigit() and data != b"0"):
            raise ValueError("expected positive decimal")

    def judge(self, data, ref, actual):
        if ref.split() != data.split():
            return {"status": "inconclusive", "detail": "reference returned wrong number"}
        return {"status": "match" if ref.split() == actual.split() else "wrong_answer", "detail": "number"}


class MemoryBox:
    def __init__(self, index, behavior):
        self.index = index
        self.metadata = {"container_id": str(index)}
        self.programs = {}
        self.closed = False
        self.behavior = behavior
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def perform(self, phase, role, language, data):
        self.calls.append((phase, role, data))
        if phase == "build":
            self.programs[role] = data.decode()
            return Execution("success")
        return self.behavior(self, self.programs[role], data)


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.boxes = []

    def start(self, behavior, *, contract=None, max_shared=200):
        ref = Program(b"ref", "py")
        subs = {"p-1": Program(b"first", "cpp"), "p-2": Program(b"second", "py")}
        task = TaskSet("p", b"dummy task", ref, subs, {})
        cfg = configuration(ROOT / "config.json")
        files = Artifacts(self.root)

        def factory(*args):
            box = MemoryBox(len(self.boxes), behavior)
            self.boxes.append(box)
            return box

        engine = ExperimentEngine(task, cfg, files, Trace("test", self.root, cfg), factory=factory,
                                  contract=contract or NumberContract(), max_shared=max_shared)
        self.addCleanup(engine.__exit__, None, None, None)
        return engine.__enter__()

    def test_shared_inputs_and_exact_reproduction(self):
        def run(box, program, data):
            out = b"0" if program == "first" else data
            return Execution("success", out)
        engine = self.start(run)
        controls = engine.check_contract()
        self.assertTrue(controls["ok"])
        self.assertEqual(engine.check_contract(), controls)
        self.assertEqual(len(self.boxes[0].calls), 2)
        r = engine.run_family("explicit", inputs=["1", "1", "2"])
        self.assertEqual((r["tested"], r["duplicates"], r["verified"]), (2, 1, ["p-1"]))
        r = engine.run_family("explicit", inputs=["1", "2"])
        self.assertEqual((r["tested"], r["duplicates"]), (0, 2))
        rows = engine.report("llm_call_budget")["solutions"]
        self.assertEqual(rows["p-2"]["matches"], 2)
        self.assertEqual(rows["p-2"]["stop_reason"], "llm_call_budget")
        self.assertEqual((self.root / rows["p-1"]["artifact"]).read_bytes(), b"1")
        self.assertEqual(rows["p-1"]["case_id"], "case-0001")
        checked = self.root / "verification/p-1/case-0001"
        verify_env = json.loads((checked / "build/environment.json").read_bytes())
        search_env = json.loads((self.root / "build/p-1/environment.json").read_bytes())
        self.assertNotEqual(verify_env["container_id"], search_env["container_id"])
        self.assertEqual((checked / "1/input.txt").read_bytes(), b"1")

    def test_batched_families_share_one_budget_and_return_actual_outputs(self):
        class Families(NumberContract):
            def describe(self):
                return {"families": {"odd": "positive odd", "even": "positive even"}}

            def generate(self, family, seed, count, scale):
                offset = 1 if family == "odd" else 2
                return (str(2 * i + offset).encode() for i in range(count))

        engine = self.start(lambda box, prog, data: Execution("success", data + b"\n"),
                            max_shared=5, contract=Families())
        invalid = engine.dispatch("screen_families", {"families": ["odd", "absent"]})
        self.assertIn("error", invalid)
        self.assertEqual(engine.shared, 0)
        result = engine.dispatch("screen_families", {"count_per_family": 8})
        first, second = result["families"]
        self.assertEqual((first["tested"], second["tested"], result["shared_remaining"]), (2, 3, 0))
        self.assertEqual(first["verdict_counts"], {"match": 4})
        self.assertEqual(second["verdict_counts"], {"match": 6})
        for batch in (first, second):
            obs = batch["example"]
            self.assertEqual(obs["reference"]["stdout"], obs["p-1"]["stdout"])
            self.assertEqual(obs["input_preview"] + "\n", obs["p-1"]["stdout"])
        self.assertEqual(result["open"], ["p-1", "p-2"])

    def test_ambiguous_interpretation_is_diagnostic_only(self):
        class Ambiguous(NumberContract):
            def judge(self, data, ref, actual):
                if data in (b"2", b"4"):
                    return {"status": "inconclusive", "detail": "undefined at this boundary", "ambiguity": True}
                return super().judge(data, ref, actual)

        def behavior(box, role, data):
            return Execution("success", b"3" if role == "first" and data in (b"2", b"4") else data)

        engine = self.start(behavior, contract=Ambiguous())
        result = engine.run_family("explicit", inputs=["2", "3"])
        self.assertEqual(result["verified"], [])
        self.assertEqual(result["verdict_counts"], {"inconclusive": 2, "match": 2})
        example = result["example"]
        self.assertEqual((example["reference"]["stdout"], example["p-1"]["stdout"]), ("2", "3"))
        self.assertFalse(example["outcomes"]["p-1"]["outputs_equal_tokens"])
        self.assertTrue(example["outcomes"]["p-2"]["outputs_equal_tokens"])
        self.assertEqual(engine.solutions["p-1"]["ambiguous_disagreements"], 1)
        engine.run_family("explicit", inputs=["4"])
        self.assertEqual(engine.counts["diagnostic_replay_pairs"], 1)
        row = engine.report("llm_call_budget")["solutions"]["p-1"]
        self.assertEqual((row["status"], row["evidence_status"]), ("inconclusive", "reproduced_reference_disagreement"))
        diagnostic = row["reference_disagreement"]
        self.assertEqual((self.root / diagnostic["artifact"]).read_bytes(), b"2")
        self.assertEqual(json.loads((self.root / diagnostic["verification"]).read_bytes()), diagnostic)
        self.assertEqual(diagnostic["case_id"], "case-0001")
        directory = (self.root / diagnostic["verification"]).parent
        replay_id = json.loads((directory / "build/environment.json").read_bytes())["container_id"]
        search_ids = {json.loads((self.root / f"build/{role}/environment.json").read_bytes())["container_id"]
                      for role in ("reference", "p-1")}
        self.assertNotIn(replay_id, search_ids)
        self.assertFalse((self.root / "solutions/p-1/final_counterexample.in").exists())
        self.assertEqual(engine.counts["verification_pairs"], 0)

    def test_ambiguous_disagreement_disappears_in_fresh_box(self):
        class Ambiguous(NumberContract):
            def judge(self, data, ref, actual):
                if data == b"2":
                    return {"status": "inconclusive", "detail": "undefined boundary", "ambiguity": True}
                return super().judge(data, ref, actual)

        def behavior(box, role, data):
            if data == b"2" and role == "first" and "reference" not in box.programs:
                return Execution("success", b"3")
            return Execution("success", data)

        engine = self.start(behavior, contract=Ambiguous())
        result = engine.run_family("explicit", inputs=["2"])
        self.assertEqual(result["verified"], [])
        replay = result["example"]["outcomes"]["p-1"]["diagnostic_replay"]
        self.assertEqual(replay["status"], "not_reproduced")
        self.assertNotIn("reference_disagreement", engine.report("llm_call_budget")["solutions"]["p-1"])
        self.assertFalse((self.root / "solutions/p-1/final_counterexample.in").exists())

    def test_reference_checker_conflict(self):
        engine = self.start(lambda box, program, data: Execution("success", b"1"))
        r = engine.run_family("explicit", inputs=["2"])
        self.assertEqual(r["verified"], [])
        row = engine.report("llm_call_budget")["solutions"]["p-1"]
        self.assertEqual(row["status"], "inconclusive")
        self.assertEqual(row["evidence_status"], "no_valid_reference")
        self.assertEqual(engine.report()["submission_executions"], 0)

    def test_failed_controls(self):
        engine = self.start(lambda box, program, data: Execution("success", b"0"))
        self.assertEqual(engine.run_family("natural")["status"], "inconclusive")
        self.assertEqual(engine.report("llm_call_budget")["solutions"]["p-2"]["evidence_status"],
                         "contract_controls_failed")
        self.assertFalse(engine.cases)

    def test_local_limit_and_cpu(self):
        def run(box, program, data):
            if program == "first":
                return Execution("time_limit")
            if program == "second":
                return Execution("local_limit", metrics={"stdout_truncated":True})
            return Execution("success", data)
        engine = self.start(run)
        r = engine.run_family("explicit", inputs=["1"])
        self.assertEqual(r["verified"], ["p-1"])
        self.assertEqual(engine.counts["verification_pairs"], 3)
        self.assertEqual(engine.report("llm_call_budget")["solutions"]["p-2"]["status"], "inconclusive")

    def test_changed_class_excluded(self):
        def run(box, program, data):
            if program == "first":
                return Execution("runtime_error" if "reference" in box.programs else "time_limit")
            return Execution("success", data)
        engine = self.start(run)
        self.assertEqual(engine.run_family("natural", count=1)["verified"], [])
        self.assertFalse((self.root/"solutions/p-1/final_counterexample.in").exists())
        self.assertEqual(engine.report("llm_call_budget")["solutions"]["p-1"]["evidence_status"],
                         "candidate_not_reproduced")

    def test_target_budget_and_validation(self):
        engine = self.start(lambda b, p, d: Execution("success", d+b"\n"), max_shared=1)
        self.assertIn("error", engine.dispatch("read_submission", {"target": "p-1"}))
        self.assertEqual(engine.run_family("explicit", inputs=["invalid"])["invalid"], 1)
        engine.run_family("natural", count=1)
        self.assertIn("source", engine.read_submission("p-1"))
        self.assertEqual(engine.run_family("natural")["status"], "budget_exhausted")
        r = engine.run_family("explicit", target="p-1", inputs=["2"])
        self.assertEqual(r["tested"], 1)
        self.assertEqual(engine.target_counts["p-1"], 1)
        self.assertEqual(engine.solutions["p-2"]["matches"], 2)
        self.assertEqual(engine.dispatch("run_family", {"family":"explicit", "inputs":"bad"})["status"],
                         "invalid_request")
        self.assertEqual(engine.inspect_observation("case-0001","p-1")["p-1"]["stdout"], "1\n")

    def test_reduction_retains_first_evidence(self):
        engine = self.start(lambda b,p,d: Execution("success", b"9" if p=="first" else d))
        engine.run_family("explicit", inputs=["1234"])
        row = engine.report()["solutions"]["p-1"]
        self.assertEqual((self.root/row["artifact"]).read_bytes(), b"1")
        self.assertEqual((self.root/"observations/case-0001/p-1/candidate.in").read_bytes(), b"1234")
        self.assertEqual(engine.counts["verification_pairs"], 2)
