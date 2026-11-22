import json
import tempfile
import unittest
from pathlib import Path

from . import BudgetStop, CalibrationError, Engine, Ledger, Limits, Probe, RequestUncertain, Scripted


def response(boundary=(), targeted=()):
    return {"analysis": "Inspect equality at the lower bound.", "boundary": list(boundary),
            "targeted": list(targeted)}


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "ledger.sqlite"
        self.ledger = Ledger(self.path)
        self.addCleanup(self.ledger.db.close)
        self.task = dict(problem_id="lower", solution_id="wrong", statement="Echo integer 1..99",
                         source="illustrative", context_id="unit-v1")

    @staticmethod
    def echo_case(data):
        if not data.isdigit() or not 1 <= int(data) <= 99:
            return {"valid_input": False, "reference_ok": None, "verdict": "INVALID"}
        return {"valid_input": True, "reference_ok": True, "verdict": "WA" if data == "1" else "AC"}

    def test_feedback_and_resume_new_process(self):
        s = Scripted([response(["0"], ["2"]), response(["2"], ["1"])])
        run = Engine(self.ledger, s).run
        result = run(**self.task, evaluate=self.echo_case)
        self.assertEqual([x["verdict"] for x in result], ["INVALID", "AC", "WA"])
        self.assertTrue(result[-1]["confirmed"])
        self.assertEqual(len(result[-1]["runs"]), 2)
        self.assertIn("INVALID", json.loads(self.ledger.db.execute(
            "SELECT body FROM requests ORDER BY rowid DESC LIMIT 1").fetchone()[0])["messages"][-1]["content"])
        ledger = Ledger(self.path)
        self.addCleanup(ledger.db.close)
        empty = Scripted([])
        self.assertEqual(Engine(ledger, empty).run(**self.task, evaluate=lambda _: self.fail("evaluated twice")), result)
        self.assertEqual(empty.calls, 0)
        self.assertEqual(ledger.totals()["requests"], 2)

    def test_unknown_delivery_is_not_reissued(self):
        s = Scripted([])
        with self.assertRaises(RequestUncertain):
            Engine(self.ledger, s).run(**self.task, evaluate=self.echo_case)
        with self.assertRaises(RequestUncertain):
            Engine(self.ledger, s).run(**self.task, evaluate=self.echo_case)
        self.assertEqual(s.calls, 1)
        self.assertGreater(self.ledger.totals()["charged_or_reserved_micro"], 0)
        self.assertEqual(self.ledger.totals()["missing_usage"], 1)

    def test_budget_checked_before_dispatch(self):
        for limits in [Limits(tokens=50), Limits(usd="0.00001"), Limits(input_bytes=10)]:
            ledger = Ledger(":memory:", limits)
            self.addCleanup(ledger.db.close)
            s = Scripted([])
            with self.assertRaises(BudgetStop):
                Engine(ledger, s).run(**self.task, evaluate=self.echo_case)
            self.assertEqual(s.calls, 0)

    def test_generator_uses_sandbox_callback(self):
        item = response()
        item["generator_cpp"] = "generator fixture"
        s = Scripted([item])
        result = Engine(self.ledger, s).run(**self.task, evaluate=self.echo_case,
            run_generator=lambda cpp: "1" if cpp == "generator fixture" else "", max_rounds=1)
        self.assertEqual(result[0]["strategy"], "generated")
        self.assertTrue(result[0]["confirmed"])

    def test_no_credit_for_infrastructure_or_unstable(self):
        sequence = iter(["WA", "AC", "RE", "JUDGE_ERROR"])
        result = Engine(self.ledger, Scripted([response(["1", "2"])])).run(**self.task,
            evaluate=lambda _: {"verdict": next(sequence), "valid_input": True, "reference_ok": True})
        self.assertEqual([x["verdict"] for x in result], ["UNSTABLE", "JUDGE_ERROR"])
        self.assertFalse(any(x["confirmed"] for x in result))

    def test_calibration_both_tools_and_holdout(self):
        for kind in ["validator", "checker"]:
            arity = 1 if kind == "validator" else 2
            probe = lambda arg, expected: Probe((arg,) * arity, expected, arg, "unit arithmetic oracle")
            options = dict(kind=kind, problem_id="p", context_id="demo", statement="Accept odd integers",
                source="always_true", training=[probe("1", True), probe("2", False)],
                holdout=[probe("77", True), probe("88", False)])
            def build(source):
                if source == "odd":
                    return lambda *args: int(args[0]) % 2 == 1
                if source == "memorized":
                    return lambda *args: args[0] == "1"
                return lambda *args: True
            s = Scripted([{"source": "odd"}])
            result = Engine(self.ledger, s).calibrate(**options, build=build)
            self.assertEqual(result.refinements, 1)
            self.assertTrue(result.tool(*(("77",) * arity)))
            record = self.ledger.db.execute("SELECT body FROM requests ORDER BY rowid DESC LIMIT 1").fetchone()[0]
            self.assertNotIn("77", json.loads(record)["messages"][-1]["content"])
            options["context_id"] = "bad"
            with self.assertRaisesRegex(CalibrationError, "independent holdout"):
                Engine(self.ledger, Scripted([{"source": "memorized"}])).calibrate(**options, build=build)


if __name__ == "__main__":
    unittest.main()
