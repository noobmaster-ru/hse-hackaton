"""Deterministic model and sandbox doubles for application-owned routing and evidence."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v2.pipeline import run
from v2.provider import Reply
from v2.roles import Agents
from v2.validators import SINGLE_INTEGER


ROOT = Path(__file__).resolve().parents[1]
STATEMENT = "Read one integer between 0 and 9. Output one integer."
SOURCE = "// SOURCE_SENTINEL\nint main(){}"
GOOD = " 07\r\n"
HYPOTHESIS = "HYPOTHESIS_SENTINEL"


class ScriptedTransport:
    def __init__(self, drafts, broken_validator=False, never_repair=False):
        self.drafts = iter(drafts)
        self.calls = []
        self.broken_validator = broken_validator
        self.never_repair = never_repair
        self.builder_calls = 0
        self.review_calls = 0

    def complete(self, request):
        messages = request["messages"]
        self.calls.append(messages)
        prompt = messages[-1]["content"]
        if prompt.startswith("Extract"):
            value = {"rules": [STATEMENT], "time_seconds": None, "time_clause": None,
                     "memory_mib": None, "memory_clause": None}
            if "Extract the output specification" in prompt:
                value["form"] = "single_integer"
        elif prompt.startswith("Write"):
            kind = "input" if "for the input specification" in prompt else "output"
            self.builder_calls += 1
            broken = self.broken_validator and (self.builder_calls == 1 or self.never_repair)
            value = {"code": "broken" if broken else kind}
        elif prompt.startswith("Review"):
            kind = "input" if prompt.startswith("Review the input") else "output"
            self.review_calls += 1
            fixtures = {}
            malformed = "oops" if self.review_calls == 1 else "missing"
            for data, expected, category in [("4\n", True, "normal"), ("0\n", True, "boundary"),
                                             (malformed, False, "malformed")]:
                fixtures[category] = {"stdin": data if kind == "input" else "4\n",
                                      "expected": expected, "clause_id": 1}
                if kind == "output":
                    fixtures[category]["stdout"] = data
            value = {"accepted": True, "findings": [], "fixtures": fixtures}
        elif request["response_format"]["json_schema"]["name"] == "judge":
            value = {"selected_candidate_id": request["response_format"]["json_schema"]["schema"]
                     ["properties"]["selected_candidate_id"]["enum"][0]}
        else:
            draft = next(self.drafts)
            value = {"stdin": draft, "hypothesis": HYPOTHESIS if draft is not None else None}
        return Reply(json.dumps(value), {"total_tokens": 1})


class SandboxDouble:
    def __init__(self, disposition, output):
        self.disposition, self.output = disposition, output
        self.syntax_checks = []
        self.validation_calls = []
        self.jobs = []
        self.launches = 0

    def validator_runtime_id(self):
        return "deterministic-sandbox-v1"

    def check_validator_syntax(self, code):
        self.syntax_checks.append(code)
        try:
            compile(code, "validator.py", "exec")
        except SyntaxError as exc:
            return {"status": "syntax_error", "error": {"message": exc.msg, "line": exc.lineno,
                    "column": exc.offset, "source": (exc.text or "").rstrip("\r\n")}}
        return {"status": "ok"}

    def validate_input(self, code, stdin):
        return self._validate(code, stdin, None)

    def validate(self, code, stdin, stdout):
        return self._validate(code, stdin, stdout)

    def _validate(self, code, stdin, stdout):
        self.validation_calls.append((code, stdin, stdout))
        if code == "broken":
            accepted = True
        elif code == SINGLE_INTEGER:
            accepted = re.fullmatch(rb"[+-]?[0-9]+", stdout.strip()) is not None
        else:
            tokens = (stdin if code.strip() == "input" else stdout).split()
            accepted = len(tokens) == 1 and tokens[0].isdigit()
            if accepted and code.strip() == "input":
                accepted = 0 <= int(tokens[0]) <= 9
        return {"status": "accept" if accepted else "reject", "rule": None if accepted else STATEMENT}

    def submit(self, source, stdin, limits, directory):
        self.jobs.append((source, stdin))
        if self.disposition in ("normal", "runtime_error", "local_limit", "contest_limit"):
            self.launches += 1
            (directory / "program.stdout").write_bytes(self.output)
            (directory / "program.stderr").write_bytes(b"")
        return {"status": self.disposition,
                "execution_count": None if self.disposition == "interrupted" else int(self.disposition in ("normal", "runtime_error", "local_limit", "contest_limit"))}


def exercise(state, drafts=(GOOD,), disposition="normal", output=b"7\n", source=SOURCE,
             broken_validator=False, never_repair=False, switches=None):
    config = json.loads((ROOT / "profile.json").read_bytes())
    config["tracing"]["enabled"] = False
    config["generation"] = {"strategies": {"logic": True, "boundary": False}, "max_rounds": 1, "max_unique_inputs": 2}
    config["modules"].update(switches or {})
    transport = ScriptedTransport(drafts, broken_validator, never_repair)
    sandbox = SandboxDouble(disposition, output)
    report = run(STATEMENT, source, config, state,
                 agent_factory=lambda c, t: Agents(c, t, transport),
                 sandbox_factory=lambda c: sandbox)
    return report, Path(state) / "runs" / report["run_id"], transport, sandbox


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = self.temp.name

    def test_exact_streams_and_private_contexts(self):
        r, directory, model, box = exercise(self.state, output=b"837291\r\n")
        self.assertEqual(r["status"], "semantic_unknown")
        self.assertFalse(r["local_failure"])
        self.assertEqual(r["priority"], 1)
        self.assertEqual((directory / "candidate.stdin").read_bytes(), GOOD.encode())
        self.assertEqual((directory / "program.stdout").read_bytes(), b"837291\r\n")
        self.assertEqual((len(box.jobs), box.launches), (1, 1))
        self.assertGreater(len(box.validation_calls), box.launches)
        for messages in model.calls:
            if not any(role in messages[0]["content"] for role in ("You build", "You review")):
                continue
            text = "\n".join(m["content"] for m in messages)
            for excluded in (SOURCE, HYPOTHESIS, GOOD, "837291"):
                self.assertNotIn(excluded, text)
        self.assertEqual(r["trace"]["status"], "skipped")

    def test_reject_and_empty(self):
        for drafts, status in [(["-1", "INVALID"], "input_rejected"), ([None], "no_candidate"),
                               (["-1", None], "input_rejected")]:
            with self.subTest(status=status):
                r, path, _, box = exercise(self.state, drafts)
                self.assertEqual(r["status"], status)
                self.assertFalse((path / "candidate.stdin").exists())
                self.assertEqual((len(box.jobs), box.launches), (0, 0))

    def test_repair_before_dispatch(self):
        r, path, model, box = exercise(self.state, ("-1", GOOD))
        self.assertEqual([d["validation"]["status"] for d in r["drafts"]], ["reject", "accept"])
        self.assertEqual(box.jobs, [(SOURCE, GOOD.encode())])
        self.assertEqual(box.launches, 1)
        self.assertEqual((path / r["drafts"][0]["path"]).read_bytes(), b"-1")
        self.assertIn(STATEMENT, model.calls[-1][-1]["content"])
        self.assertEqual((path / "candidate.stdin").read_bytes(), GOOD.encode())

    def test_invalid_stdout_and_failure_phases(self):
        for outcome, verdict, launches, evidence in [
            ("normal", "structural_failure", 1, True), ("compile_error", "compile_error", 0, False),
            ("local_limit", "local_limit", 1, False), ("contest_limit", "contest_limit", 1, True),
            ("runtime_error", "runtime_error", 1, True), ("interrupted", "interrupted", 0, False),
            ("infrastructure_error", "infrastructure_error", 0, False),
        ]:
            with self.subTest(outcome=outcome):
                r, _, _, box = exercise(self.state, disposition=outcome, output=b"!")
                self.assertEqual((r["status"], r["local_failure"]), (verdict, evidence))
                self.assertEqual((len(box.jobs), box.launches), (1, launches))
                if outcome == "normal":
                    self.assertEqual(r["validation"]["output"]["rule"], STATEMENT)
                if outcome == "interrupted":
                    self.assertIsNone(r["execution_count"])

    def test_persistent_cache_after_restart_different_submission(self):
        first, _, _, _ = exercise(self.state)
        script = ("import sys; sys.path.insert(0,'tests'); from test_pipeline import exercise; "
                  "r,p,m,b=exercise(sys.argv[1],source='second source'); "
                  "print(__import__('json').dumps([r,len(m.calls),b.jobs[0][0]]))")
        line = subprocess.check_output([sys.executable, "-c", script, self.state], cwd=ROOT)
        second, model_calls, submitted_source = json.loads(line)
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(model_calls, 2)
        self.assertEqual(submitted_source, "second source")
        self.assertEqual(second["execution_count"], 1)
        self.assertTrue(all(v["cache"]["status"] == "hit" for v in second["validators"].values()))

    def test_validator_repair_and_exhaustion(self):
        r, _, model, box = exercise(self.state, broken_validator=True)
        self.assertEqual(r["status"], "semantic_unknown")
        repair = next(c[-1]["content"] for c in model.calls if "mismatches" in c[-1]["content"])
        for token in ("oops", "expected", "observed", "clause"):
            self.assertIn(token, repair)
        self.assertIn(("input", b"oops", None), box.validation_calls)
        self.assertIn(("input", b"missing", None), box.validation_calls)
        r, _, _, box = exercise(self.state, broken_validator=True, never_repair=True,
                                 switches={"validator_cache": False})
        self.assertEqual(r["status"], "validator_failure")
        self.assertEqual(len(box.jobs), 0)

    def test_syntax_repair_before_review(self):
        original = ScriptedTransport.complete
        for bad, automatic in (("input\r\n}\r\n", True), ("# syntax-repair-sentinel\ninput =\n", False)):
            with self.subTest(bad=bad):
                def reply(transport, request):
                    prompt = request["messages"][-1]["content"]
                    if prompt.startswith("Write"):
                        return Reply(json.dumps({"code": bad}), {})
                    if prompt.startswith("Fix the syntax error"):
                        self.assertEqual(len(request["messages"]), 2)
                        self.assertEqual(prompt.count(bad), 1)
                        self.assertRegex(prompt, r"validator\.py:2:\d+: SyntaxError: invalid syntax")
                        self.assertLess(prompt.index("Python syntax error"), prompt.index("Previous validator"))
                        return Reply('{"code":"input"}', {})
                    return original(transport, request)

                with patch.object(ScriptedTransport, "complete", reply):
                    report, directory, model, box = exercise(self.state, switches={"validator_cache": False})
                self.assertEqual(report["status"], "semantic_unknown")
                self.assertEqual(box.syntax_checks, [bad, "input\r\n" if automatic else "input", SINGLE_INTEGER])
                self.assertTrue(all(code != bad for code, _, _ in box.validation_calls))
                self.assertEqual(model.review_calls, 2)
                events = (directory / "events.jsonl").read_text()
                self.assertIn('"automatic_repair": true' if automatic else "Fix the syntax error", events)

    def test_unrepaired_syntax_exhausts_budget_without_review(self):
        broken = "input =\n"
        original = ScriptedTransport.complete

        def reply(transport, request):
            prompt = request["messages"][-1]["content"]
            if prompt.startswith(("Write", "Fix the syntax error")):
                return Reply(json.dumps({"code": broken}), {})
            return original(transport, request)

        with patch.object(ScriptedTransport, "complete", reply):
            report, _, model, box = exercise(self.state)
        self.assertEqual(report["status"], "validator_failure")
        self.assertIn("SyntaxError: invalid syntax", report["error"]["detail"])
        self.assertEqual(box.syntax_checks, [broken] * 3)
        self.assertEqual(model.review_calls, 0)
        self.assertEqual(box.validation_calls, [])

    def test_skipped_checks(self):
        r, _, _, box = exercise(self.state, switches={"input_validation": False})
        self.assertEqual(r["status"], "unexecuted")
        self.assertEqual(len(box.jobs), 0)
        self.assertEqual(r["stages"]["input_check"]["reason"], "disabled")
        r, _, _, _ = exercise(self.state, switches={"output_validation": False}, output=b"bad")
        self.assertEqual(r["status"], "semantic_unknown")
        self.assertEqual(r["validation"]["output"]["status"], "skipped")

    def test_compiled_integer_recipe_checks_only_decimal_syntax(self):
        # Only this fixed application constant is evaluated by the test process.
        trusted = {}
        exec(SINGLE_INTEGER, trusted)
        for token in (b"0", b"-19", b"+008", b" \t"+b"9"*5000+b"\r\n"):
            self.assertIsNone(trusted["validate"](b"", token))
        for token in (b"_1", b"1_0", b"1 2", b"", b"1.0", b"\xff"):
            self.assertIsNotNone(trusted["validate"](b"", token))
        report, directory, _, _ = exercise(self.state, output=b"-99\n")
        self.assertEqual(report["status"], "semantic_unknown")
        self.assertEqual(json.loads((directory/"output-validator.json").read_bytes())["code"], SINGLE_INTEGER)

    def test_semantically_inferred_label_returns_to_reviewer(self):
        original = ScriptedTransport.complete
        reviews = []
        def reply(transport, request):
            answer = original(transport, request)
            prompt = request["messages"][-1]["content"]
            if prompt.startswith("Review the output"):
                reviews.append(prompt)
                if len(reviews) == 1:
                    data = json.loads(answer.text)
                    data["fixtures"]["malformed"]["stdout"] = "0\n"
                    return Reply(json.dumps(data), {})
            return answer
        with patch.object(ScriptedTransport, "complete", reply):
            report, directory, _, box = exercise(self.state, output=b"0\n")
        self.assertEqual(report["status"], "semantic_unknown")
        self.assertEqual(len(box.jobs), 1)
        self.assertEqual(len(reviews), 2)
        self.assertIn("incorrect_fixture_labels", reviews[1])
        accepted = json.loads((directory/"output-validator.json").read_bytes())
        self.assertFalse(any(f["stdout"] == "0\n" and not f["expected"] for f in accepted["fixtures"]))

    def test_validator_crash_on_candidate_is_not_a_rejection(self):
        original = SandboxDouble.validate_input
        def crashing(sandbox, code, stdin):
            if stdin == GOOD.encode():
                return {"status": "crash", "rule": None, "diagnostics": "synthetic crash"}
            return original(sandbox, code, stdin)
        with patch.object(SandboxDouble, "validate_input", crashing):
            r, _, _, box = exercise(self.state)
        self.assertEqual(r["status"], "validator_failure")
        self.assertEqual(len(r["drafts"]), 1)
        self.assertEqual(len(box.jobs), 0)

    def test_corrected_label_replaces_old_label_for_same_fixture_bytes(self):
        original = ScriptedTransport.complete
        reviews = []

        def reply(transport, request):
            response = original(transport, request)
            prompt = request["messages"][-1]["content"]
            if prompt.startswith("Review the input"):
                reviews.append(prompt)
                data = json.loads(response.text)
                fixtures = data["fixtures"]
                if len(reviews) == 1:
                    fixtures["malformed"]["stdin"] = "5\n"
                else:
                    fixtures["normal"]["stdin"] = "5\n"
                return Reply(json.dumps(data), {})
            return response

        with patch.object(ScriptedTransport, "complete", reply):
            report, directory, _, box = exercise(self.state)
        self.assertEqual(report["status"], "semantic_unknown")
        self.assertEqual(len(reviews), 2)
        self.assertEqual(box.validation_calls.count(("input", b"5\n", None)), 2)
        accepted = json.loads((directory / "input-validator.json").read_bytes())
        self.assertEqual([fixture["expected"] for fixture in accepted["fixtures"] if fixture["stdin"] == "5\n"],
                         [True])
        output = json.loads((directory / "output-validator.json").read_bytes())
        self.assertEqual(len(output["fixtures"]), 3)
        self.assertEqual({fixture["stdin"] for fixture in output["fixtures"]}, {"4\n"})

    def test_conflicting_labels_wait_for_one_label_on_the_same_bytes(self):
        original = ScriptedTransport.complete
        for resolved in (True, False):
            with self.subTest(resolved=resolved), tempfile.TemporaryDirectory() as state:
                reviews = []

                def reply(transport, request):
                    response = original(transport, request)
                    prompt = request["messages"][-1]["content"]
                    if prompt.startswith("Review the input"):
                        reviews.append(prompt)
                        data = json.loads(response.text)
                        fixtures = data["fixtures"]
                        if len(reviews) == 1:
                            fixtures["malformed"]["stdin"] = fixtures["normal"]["stdin"]
                        elif not resolved:
                            fixtures["normal"]["stdin"] = "4\r\n"
                        return Reply(json.dumps(data), {})
                    return response

                with patch.object(ScriptedTransport, "complete", reply):
                    report, _, model, box = exercise(state)
                self.assertIn("conflicting_fixture_labels", reviews[1])
                self.assertEqual(model.builder_calls, 1)
                self.assertEqual(box.validation_calls.count(("input", b"4\n", None)), int(resolved))
                if resolved:
                    self.assertEqual(report["status"], "semantic_unknown")
                    self.assertEqual(len(reviews), 2)
                else:
                    self.assertEqual(report["status"], "validator_failure")
                    self.assertEqual(len(reviews), 3)
                    self.assertEqual(box.jobs, [])

    def test_bad_model_reply_leaves_a_report(self):
        with patch.object(ScriptedTransport, "complete", return_value=Reply("{}", {})):
            r, directory, _, box = exercise(self.state)
        self.assertEqual(r["status"], "malformed_response")
        self.assertEqual(json.loads((directory / "report.json").read_bytes())["status"], r["status"])
        self.assertEqual(len(box.jobs), 0)


if __name__ == "__main__":
    unittest.main()
