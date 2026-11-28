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
from v2.sandbox import ProgramBuild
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
        elif request["response_format"]["json_schema"]["name"] == "build":
            kind = "input" if "for the input specification" in prompt else "output"
            self.builder_calls += 1
            broken = self.broken_validator and (self.builder_calls == 1 or self.never_repair)
            value = {"code": "broken" if broken else kind}
        elif prompt.startswith("Review"):
            self.review_calls += 1
            value = {"findings": []}
        elif request["response_format"]["json_schema"]["name"] == "round_feedback":
            ids = re.findall(r'"candidate_id": "(c\d+)"', prompt)
            value = {"comment": f"{ids[0]} was observed. Does equality change the result?" if ids else
                                "No observed inputs. Which equality case is legal?"}
        elif request["response_format"]["json_schema"]["name"] == "judge":
            value = {"selected_candidate_id": request["response_format"]["json_schema"]["schema"]
                     ["properties"]["selected_candidate_id"]["enum"][0]}
        else:
            draft = next(self.drafts)
            value = {"input": draft, "hypothesis": HYPOTHESIS if draft is not None else None}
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

    def validate_input(self, code, input):
        return self._validate(code, input, None)

    def validate(self, code, input, output):
        return self._validate(code, input, output)

    def _validate(self, code, input, output):
        self.validation_calls.append((code, input, output))
        if code == "broken":
            accepted = False
        elif code == SINGLE_INTEGER:
            accepted = re.fullmatch(rb"[+-]?[0-9]+", output.strip()) is not None
        else:
            tokens = (input if code.strip() == "input" else output).split()
            accepted = len(tokens) == 1 and tokens[0].isdigit()
            if accepted and code.strip() == "input":
                accepted = 0 <= int(tokens[0]) <= 9
        return {"status": "accept" if accepted else "reject", "rule": None if accepted else STATEMENT}

    def submit(self, source, input, limits, directory):
        self.jobs.append((source, input))
        if self.disposition in ("normal", "runtime_error", "local_limit", "contest_limit"):
            self.launches += 1
            (directory / "program.output").write_bytes(self.output)
            (directory / "program.stderr").write_bytes(b"")
        return {"status": self.disposition,
                "execution_count": None if self.disposition == "interrupted" else int(self.disposition in ("normal", "runtime_error", "local_limit", "contest_limit"))}

    def compile_program(self, source, workdir, *, language):
        return ProgramBuild(workdir, {}, source.encode())

    def execute_program(self, build, input, limits, directory):
        return self.submit(build.binary.decode(), input, limits, directory)


def exercise(state, drafts=(GOOD,), disposition="normal", output=b"7\n", source=SOURCE,
             broken_validator=False, never_repair=False, switches=None, statement=STATEMENT, repairs=None):
    config = json.loads((ROOT / "profile.json").read_bytes())
    config["tracing"]["enabled"] = False
    config["generation"] = {"strategies": {"logic": True, "boundary": False}, "max_rounds": 1, "max_unique_inputs": 2}
    config["generation"]["local_attempts"] = 1
    config["modules"].update(input_validation=True, output_validation=True)
    config["modules"].update(switches or {})
    config["repairs"].update(repairs or {})
    transport = ScriptedTransport(drafts, broken_validator, never_repair)
    sandbox = SandboxDouble(disposition, output)
    report = run(statement, source, config, state,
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
        self.assertEqual((directory / "candidate.input").read_bytes(), GOOD.encode())
        self.assertEqual((directory / "program.output").read_bytes(), b"837291\r\n")
        self.assertEqual((len(box.jobs), box.launches), (2, 2))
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
                self.assertFalse((path / "candidate.input").exists())
                self.assertEqual((len(box.jobs), box.launches), (0, 0))
                self.assertEqual(r["ordinary_builds"], 0)

    def test_repair_before_dispatch(self):
        r, path, model, box = exercise(self.state, ("-1", GOOD))
        self.assertEqual([d["validation"]["status"] for d in r["drafts"]], ["reject", "accept"])
        self.assertEqual(box.jobs, [(SOURCE, GOOD.encode())] * 2)
        self.assertEqual(box.launches, 2)
        self.assertEqual((path / r["drafts"][0]["path"]).read_bytes(), b"-1")
        self.assertIn(STATEMENT, model.calls[-1][-1]["content"])
        self.assertEqual((path / "candidate.input").read_bytes(), GOOD.encode())

    def test_invalid_output_and_failure_phases(self):
        for outcome, verdict, launches, evidence in [
            ("normal", "structural_failure", 1, True), ("compile_error", "compile_error", 0, False),
            ("local_limit", "local_limit", 1, False), ("contest_limit", "contest_limit", 1, True),
            ("runtime_error", "runtime_error", 1, True), ("interrupted", "interrupted", 0, False),
            ("infrastructure_error", "infrastructure_error", 0, False),
        ]:
            with self.subTest(outcome=outcome):
                r, _, _, box = exercise(self.state, disposition=outcome, output=b"!")
                self.assertEqual((r["status"], r["local_failure"]), (verdict, evidence))
                self.assertEqual((len(box.jobs), box.launches), (2, 2 * launches))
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
        self.assertEqual(model_calls, 3)
        self.assertEqual(submitted_source, "second source")
        self.assertEqual(second["execution_count"], 2)
        self.assertTrue(all(v["cache"]["status"] == "hit" for v in second["validators"].values()))

    def test_validator_repair_and_exhaustion(self):
        statement = STATEMENT + "\nSample Input 1\n```\n4\n```\nSample Output 1\n```\n7\n```\n"
        r, directory, model, box = exercise(self.state, broken_validator=True, statement=statement)
        self.assertEqual(r["status"], "semantic_unknown")
        repair = next(c[-1]["content"] for c in model.calls if "mismatches" in c[-1]["content"])
        for token in ("official_sample", "expected", "observed", "reject"):
            self.assertIn(token, repair)
        self.assertIn(("broken", b"4\n", None), box.validation_calls)
        self.assertIn(("input", b"4\n", None), box.validation_calls)
        accepted = json.loads((directory/"input-validator.json").read_bytes())
        self.assertEqual(accepted["iteration"], 1)
        self.assertEqual(accepted["checks"]["official_count"], 1)
        self.assertNotIn("output", accepted["fixtures"][0])
        self.assertEqual(model.review_calls, 2)  # The invalid module was never sent for review.
        r, _, failing_model, box = exercise(self.state, broken_validator=True, never_repair=True,
                                            statement=statement, switches={"validator_cache": False})
        self.assertEqual(r["status"], "validator_failure")
        self.assertEqual(failing_model.review_calls, 0)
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
        self.assertEqual(box.syntax_checks, [broken] * (report["configuration"]["repairs"]["validator"] + 1))
        self.assertEqual(model.review_calls, 0)
        self.assertEqual(box.validation_calls, [])

    def test_skipped_checks(self):
        r, _, _, box = exercise(self.state, switches={"input_validation": False})
        self.assertEqual(r["status"], "semantic_unknown")
        self.assertEqual(len(box.jobs), 2)
        self.assertEqual(r["validation"]["output"]["status"], "accept")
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

    def test_fixed_output_controls_are_independent_of_answer_values(self):
        report, directory, model, box = exercise(self.state, output=b"0\n")
        self.assertEqual(report["status"], "semantic_unknown")
        self.assertEqual((len(box.jobs), model.review_calls), (2, 2))
        output = json.loads((directory/"output-validator.json").read_bytes())
        self.assertEqual(output["checks"]["official_samples"], "not_available")
        controls = [case for case in output["fixtures"] if case["category"] == "single_integer_grammar"]
        self.assertTrue(controls)
        for stream, expected in (("0\n", True), ("-2\n", True), ("1 2\n", False), ("1_0\n", False)):
            case = next(case for case in controls if case["output"] == stream)
            self.assertIs(case["expected"], expected)
            self.assertEqual(case["observed"], "accept" if expected else "reject")
            self.assertIn((SINGLE_INTEGER, b"", stream.encode()), box.validation_calls)

    def test_validator_crash_on_candidate_is_not_a_rejection(self):
        original = SandboxDouble.validate_input
        def crashing(sandbox, code, input):
            if input == GOOD.encode():
                return {"status": "crash", "rule": None, "diagnostics": "synthetic crash"}
            return original(sandbox, code, input)
        with patch.object(SandboxDouble, "validate_input", crashing):
            r, _, _, box = exercise(self.state)
        self.assertEqual(r["status"], "validator_failure")
        self.assertEqual(len(r["drafts"]), 1)
        self.assertEqual(len(box.jobs), 0)

    def test_concrete_review_finding_triggers_code_repair(self):
        original = ScriptedTransport.complete
        finding = "Accepting a valid prefix ignores extra integer tokens."
        def reply(transport, request):
            result = original(transport, request)
            if (request["response_format"]["json_schema"]["name"] == "review_input"
                    and transport.review_calls == 1):
                return Reply(json.dumps({"findings": [finding]}), {})
            return result

        with patch.object(ScriptedTransport, "complete", reply):
            report, directory, model, box = exercise(self.state)
        self.assertEqual(report["status"], "semantic_unknown")
        self.assertEqual((model.builder_calls, model.review_calls), (2, 3))
        self.assertEqual(json.loads((directory/"input-validator.json").read_bytes())["iteration"], 1)
        builds = [messages[-1]["content"] for messages in model.calls if messages[-1]["content"].startswith("Write")]
        self.assertNotIn(finding, builds[0])
        self.assertIn(finding, builds[1])
        self.assertEqual(len(box.jobs), 2)

    def test_reviewer_exhaustion_preserves_failed_attempts_and_caches_nothing(self):
        original = ScriptedTransport.complete
        def legacy_review(transport, request):
            result = original(transport, request)
            if request["response_format"]["json_schema"]["name"] == "review_input":
                return Reply('{"accepted":true,"findings":[],"fixtures":{}}', {"total_tokens": 5})
            return result

        with patch.object(ScriptedTransport, "complete", legacy_review):
            report, directory, model, box = exercise(self.state, repairs={"validator": 0, "validator_response": 2})
        self.assertEqual(report["status"], "malformed_response")
        self.assertIn("input review malformed after 3 response", report["error"]["detail"])
        self.assertEqual((model.builder_calls, model.review_calls, len(box.jobs)), (1, 3, 0))
        self.assertFalse((directory/"input-validator.json").exists())
        self.assertFalse(list((Path(self.state)/"cache").glob("*.json")))
        events = map(json.loads, (directory/"events.jsonl").read_bytes().splitlines())
        reviews = [event for event in events if event["name"] == "evaluator.review"]
        self.assertEqual([event["input"]["response_attempt"] for event in reviews], [1, 2, 3])
        self.assertTrue(all(event["output"]["status"] == "malformed_response" for event in reviews))
        self.assertEqual(sum(event["usage"]["total_tokens"] for event in reviews), 15)

    def test_bad_model_reply_leaves_a_report(self):
        with patch.object(ScriptedTransport, "complete", return_value=Reply("{}", {})):
            r, directory, _, box = exercise(self.state)
        self.assertEqual(r["status"], "malformed_response")
        self.assertEqual(json.loads((directory / "report.json").read_bytes())["status"], r["status"])
        self.assertEqual(len(box.jobs), 0)


if __name__ == "__main__":
    unittest.main()
