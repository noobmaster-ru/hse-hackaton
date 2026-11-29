"""Transactional checker revisions on synthetic, statement-level discrepancies."""
from contextlib import ExitStack
import inspect
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from harness.checker_controls import official_examples
from harness.dataset import Program, TaskSet
from harness.engine import ExperimentEngine, VERIFIED
from harness.generated import ExperimentTools
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import ROOT, configuration
from harness.runtime.sandbox import Execution, Failure
from harness.runtime.trace import Trace
from tests.test_harness_engine import MemoryBox


STATEMENT = """# Letters
Line one gives a count, line two the letters. The letters must be distinct.
## Input format
The first line contains an integer.
## Examples
**Input**

```
2
a b
```

**Output**

```
ok
```
"""


def loose(stdin):
    return bool(stdin.split())


def strict(stdin):
    lines = stdin.splitlines()
    if len(lines) != 2 or not lines[0].isdigit():
        return False
    letters = lines[1].split()
    return len(letters) == int(lines[0]) and len(set(letters)) == len(letters)


def overstrict(stdin):
    return strict(stdin) and "x" not in stdin


def rejects_sample(stdin):
    return stdin != "2\na b\n"


def tokens(stdin, reference_stdout, submission_stdout):
    return "match" if reference_stdout.split() == submission_stdout.split() else "wrong_answer"


def code(validator):
    return (inspect.getsource(validator).replace(f"def {validator.__name__}(", "def validate_input(") + "\n" +
            inspect.getsource(tokens).replace("def tokens(", "def compare_outputs("))


class ControlBox:
    """Only evaluate registered, trusted fixture functions."""
    metadata = {"image_id": "fixture"}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def perform(self, phase, role, language, data):
        if phase == "build":
            self.validator = next(fn for fn in (loose, strict, rejects_sample, overstrict) if repr(code(fn)).encode() in data)
            return Execution("success")
        entry, *args = json.loads(data)
        result = (self.validator if entry == "validate_input" else tokens)(*args)
        return Execution("success", json.dumps(result).encode())


class RevisionTests(unittest.TestCase):
    def start(self, *, together=False):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        config = configuration(ROOT / "config.json")
        targets = {"a": Program(b"a", "py"), "b": Program(b"b", "py")}
        if not together:
            targets["good"] = Program(b"good", "py")
        task = TaskSet("letters", STATEMENT.encode(), Program(b"ref", "py"), targets, {})

        def run(box, program, data):
            if data == b"0\n" and program in ((b"a", b"b") if together else (b"b",)):
                return Execution("runtime_error", metrics={"exit_code": 1})
            wrong = ((data == b"2\na b\n" and program == b"a") or
                     (data in (b"1\nx\n", b"2\nx x\n") and program == b"b"))
            return Execution("success", b"bad\n" if wrong else b"ok\n")

        limit = time.monotonic() + 60
        self.engine = self.stack.enter_context(ExperimentEngine(task, config, Artifacts(self.root),
                      Trace("synthetic", self.root, {}), factory=lambda *_: MemoryBox(0, run), deadline=limit))
        self.tools = ExperimentTools(self.engine, config, limit, factory=lambda *_: ControlBox())
        self.stack.enter_context(self.tools.helpers)

    def check(self, fn=None, ids=None, reason=None):
        args = {}
        if fn:
            args["python_code"] = code(fn)
        if ids:
            args["candidate_ids"] = ids
        if reason:
            args["revision_reason"] = reason
        return self.tools.dispatch("verify_candidates", args)

    def prepare_two_finals(self):
        self.start()
        self.engine.test_inputs(["2\na b\n", "2\nx x\n", "1\nx\n"])
        res = self.check(loose, ["candidate-0001", "candidate-0002"])
        self.assertEqual([row["status"] for row in res["results"]], [VERIFIED] * 2)
        self.assertEqual(self.engine.report()["locally_verified_pairs"], 2)

    def test_replay_retains_true_reopens_false_then_recovers_saved_alternative(self):
        self.prepare_two_finals()
        false_evidence = self.root / self.engine.solutions["b"]["verification"]
        old_hash = self.engine.checker_sha256
        old_text = false_evidence.read_bytes()
        # Explicitly request the previously selected, now invalid input. The
        # alternative must stay available, without generating another input.
        res = self.check(strict, ["candidate-0002"], "The letters must be pairwise distinct.")
        self.assertEqual(res["replayed_finals"], {"variant-1": VERIFIED, "variant-2": "invalid_input"})
        self.assertEqual(res["results"][0]["status"], "already_checked")
        self.assertEqual(self.engine.pending(), {"b": ["candidate-0003"]})
        self.assertEqual(self.engine.solutions["a"]["checker_sha256"], self.engine.checker_sha256)
        self.assertNotEqual(old_hash, self.engine.checker_sha256)
        self.assertEqual(old_text, false_evidence.read_bytes())
        self.assertFalse((self.root / "solutions/b/final_counterexample.in").exists())
        self.assertEqual(self.check()["results"][0]["status"], VERIFIED)
        self.assertEqual((self.root / "solutions/b/final_counterexample.in").read_bytes(), b"1\nx\n")
        self.assertEqual(self.engine.counts["checker_finals_retained"], 1)
        self.assertEqual(self.engine.counts["checker_finals_reopened"], 1)

    def test_checker_repair_recovers_candidate_already_rejected_under_previous_hash(self):
        self.start()
        self.engine.test_inputs(["1\nx\n"])
        old = self.check(overstrict)
        self.assertEqual(old["results"][0]["status"], "invalid_input")
        self.assertFalse(self.engine.pending())
        recovered = self.check(strict, reason="All lowercase letters including x are allowed.")
        self.assertEqual(recovered["results"][0]["status"], VERIFIED)
        self.assertEqual(self.engine.counts["search_reference_executions"], 1)
        history = sorted(self.root.glob("verification/candidate-0001/*/summary.json"))
        self.assertEqual([json.loads(p.read_bytes())["status"] for p in history], ["invalid_input", VERIFIED])

    def test_failed_control_and_interrupted_replay_preserve_checked_and_final_evidence(self):
        self.prepare_two_finals()
        original = self.engine.checker_sha256
        old_finals = {sid: self.engine.solutions[sid]["verification"] for sid in ("a", "b")}
        checked = self.engine.checked.copy()
        res = self.check(rejects_sample, reason="Correct the first-row requirement.")
        self.assertIn("official example 1 input", res["error"])
        replay = self.engine.replay

        def interrupted(data, target, *args):
            if target == "b":
                raise Failure("wall_budget", "synthetic deadline")
            return replay(data, target, *args)
        with patch.object(self.engine, "replay", side_effect=interrupted):
            with self.assertRaisesRegex(Failure, "deadline"):
                self.check(strict, reason="Check distinct letters.")
        self.assertEqual(self.engine.checker_sha256, original)
        self.assertEqual(self.engine.checked, checked)
        self.assertEqual(old_finals, {sid: self.engine.solutions[sid]["verification"] for sid in ("a", "b")})
        group = json.loads((self.root / "verification/groups/group-0003.json").read_bytes())
        self.assertEqual(group["revision_status"], "aborted")
        self.assertEqual(set(group["staged_replays"]), {"a"})
        self.assertTrue(self.engine.checker_ready)
        self.assertEqual(self.engine.report()["locally_verified_pairs"], 2)

    def test_missing_row_shared_runtime_failure_is_withheld_then_reopened_on_review(self):
        self.start(together=True)
        self.engine.test_inputs(["0\n"])
        self.check(loose)
        self.assertTrue(self.engine.checker_review)
        self.assertFalse(self.engine.complete)
        self.assertEqual(self.engine.report("call_budget")["locally_verified_pairs"], 0)
        self.assertIn("python_code", self.check()["error"])
        self.assertEqual(len(self.engine.checker_review["comparisons"]), 2)
        res = self.check(strict)
        self.assertEqual(list(res["replayed_finals"].values()), ["invalid_input"] * 2)
        self.assertEqual(self.engine.open_targets, ["variant-1", "variant-2"])
        self.assertFalse(self.engine.checker_review)
        self.assertFalse(any(self.root.glob("solutions/*/final_counterexample.in")))
        self.assertTrue(strict("0\n\n"))
        self.assertEqual(self.engine.counts["checker_final_reviews"], 1)

    def test_official_example_preserves_empty_second_row_and_crlf(self):
        statement = STATEMENT.replace("2\na b\n```", "0\n\n```").replace("\n", "\r\n")
        self.assertEqual(official_examples(statement), [("0\r\n\r\n", "ok\r\n")])
        self.assertEqual(official_examples(STATEMENT.split("## Examples")[0]), [])

    def test_comparator_obeys_absolute_tolerance_and_alternative_optima(self):
        self.start()
        def absolute(entry, stdin, *outputs):
            if entry == "validate_input":
                return True
            a, b = map(float, outputs)
            return "match" if math.isfinite(b) and abs(a - b) <= 0.01 else "wrong_answer"

        def feasible(entry, stdin, *outputs):
            if entry == "validate_input":
                return True
            values = list(map(int, stdin.split()))
            ref, candidate = (list(map(int, out.split())) for out in outputs)
            optimum = ref[0]
            return ("match" if len(candidate) == 2 and candidate[0] == optimum and
                    0 <= candidate[1] < len(values) and values[candidate[1]] == optimum else "wrong_answer")

        for i, (checker, stdin, ref, sub, status) in enumerate((
            (absolute, b"1", b"1000000000", b"1000000000.02", VERIFIED),
            (absolute, b"1", b"1000000000", b"1000000000.001", "semantic_match"),
            (absolute, b"1", b"1000000000", b"NaN", VERIFIED),
            (feasible, b"4 1 1", b"1 1", b"1 2", "semantic_match"),
            (feasible, b"4 1 1", b"1 1", b"1 0", VERIFIED),
        )):
            with self.subTest(status=status, submission=sub):
                self.engine.factory = lambda *_: MemoryBox(0, lambda _, p, data: Execution("success", ref if p == b"ref" else sub))
                row = self.engine.replay(stdin, "a", "wrong_answer", checker, f"test-{i}")
                self.assertEqual(row["status"], status)
