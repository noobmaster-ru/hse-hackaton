"""Validator gates exercised with fixed, trusted modules and deterministic model replies."""

import json
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_roles import RecordingTransport, SPEC
from v2 import validator_checks as checks
from v2.pipeline import check_config
from v2.roles import Agents, ProviderError, ResponseError
from v2.validators import StageFailure, accepted_validator, SINGLE_INTEGER


ROOT = Path(__file__).resolve().parents[1]
NUMERIC = """Constraints

- All values in the input are integers.

Input

Input is given from Standard Input in the following format:

L R

Output
Print a word.
"""
# Deliberately permissive Unicode parsing; the trusted wrapper supplies lexical checks.
TWO = """def validate_input(input):
    try:
        a, b = map(int, input.decode().split())
    except ValueError:
        return 'Expected two numbers'
    return None if a <= b else 'Expected ordered numbers'
"""
OUTPUT = """def validate(input, output):
    n, = map(int, input.split())
    return None if len(output.split()) == n else "Expected n fields"
"""


class TrustedCases:
    """Execute only test-owned source constants. Production modules always run in Docker."""

    def validator_runtime_id(self):
        return "test-image"

    def check_validator_syntax(self, code):
        try:
            compile(code, "validator.py", "exec")
        except SyntaxError as exc:
            return {"status": "syntax_error", "error": {"message": exc.msg, "line": exc.lineno,
                    "column": exc.offset, "source": (exc.text or "").rstrip("\r\n")}}
        return {"status": "ok"}

    def _call(self, code, name, *streams):
        namespace = {}
        try:
            exec(code, namespace)
            rule = namespace[name](*streams)
        except Exception as exc:
            return {"status": "crash", "diagnostics": str(exc)}
        return {"status": "accept" if rule is None else "reject", "rule": rule}

    def validate_input(self, code, input):
        return self._call(code, "validate_input", input)

    def validate(self, code, input, output):
        return self._call(code, "validate", input, output)


class ValidatorProfileTests(unittest.TestCase):
    def setUp(self):
        self.profile = json.loads((ROOT / "profile.json").read_bytes())

    def test_legacy_normalization_is_isolated(self):
        legacy = deepcopy(self.profile)
        del legacy["validator_review"], legacy["repairs"]["validator_response"]
        del legacy["generation"], legacy["sandbox"]["generated_input_bytes"]
        legacy["repairs"]["validator"] = 2
        legacy["model_settings"]["max_tokens"] = 320
        original = deepcopy(legacy)
        actual = check_config(legacy)
        self.assertEqual(legacy, original)
        self.assertEqual(actual["repairs"], {"input": 1, "validator": 2, "validator_response": 2})
        self.assertEqual(actual["validator_review"], {"max_tokens": 320, "retry_max_tokens": 16384})
        self.assertEqual(actual["sandbox"]["generated_input_bytes"], 1048576)
        self.assertEqual(actual["generation"]["strategies"], {
            "logic": True, "boundary": True, "compiler_guided": False, "stress": False, "knowledge_guided": False, "differential": False})
        self.assertEqual(check_config(actual), actual)

    def test_validator_limits_and_exact_keys(self):
        for field, bad in (("max_tokens", [True, 0, 2.5, 16385]),
                           ("retry_max_tokens", [True, 0, 8191, 131073])):
            for value in bad:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    check_config({**self.profile, "validator_review": {
                        **self.profile["validator_review"], field: value}})
        for value in (True, -1, 9, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                check_config({**self.profile, "repairs": {**self.profile["repairs"], "validator_response": value}})
        for block in (None, {}, {"max_tokens": 1}, {**self.profile["validator_review"], "extra": 1}):
            with self.subTest(block=block), self.assertRaises(ValueError):
                check_config({**self.profile, "validator_review": block})
        self.profile["repairs"]["validator_response"] = 0
        self.assertEqual(check_config(self.profile)["repairs"]["validator_response"], 0)


class ValidatorGateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        self.profile = json.loads((ROOT / "profile.json").read_bytes())
        self.profile["repairs"].update(validator=1, validator_response=2)
        self.profile["validator_review"] = {"max_tokens": 8192, "retry_max_tokens": 16384}
        self.box = TrustedCases()
        self.agents = Mock()
        self.agents.extract.return_value = {"rules": [], "time_seconds": None}
        self.agents.build.return_value = {"code": TWO}
        self.agents.review.return_value = {"findings": []}
        self.trace = Mock()

    def build(self, kind="input", statement=NUMERIC, samples=(), **options):
        return accepted_validator(kind, statement, self.profile, self.agents, self.box,
                                  self.trace, self.cache, official_samples=samples, **options)

    def test_builder_only_repairs_failed_checks_and_separates_cache(self):
        samples = [(b"1 2", b"public")]
        self.agents.build.side_effect = [{"code": "def validate_input(input): return 'reject'"},
                                         {"code": TWO}, {"code": TWO}]
        artifact, first = self.build(samples=samples, review_enabled=False)
        self.assertFalse(artifact["checks"]["review_enabled"])
        self.assertEqual(artifact["iteration"], 1)
        self.assertEqual(self.agents.build.call_args.args[4]["mismatches"][0]["observed"], "reject")
        self.agents.review.assert_not_called()
        steps = [call.args[2] for call in self.trace.event.call_args_list
                 if call.args[0] == "validator.evaluation"]
        self.assertEqual([step["accepted"] for step in steps], [False, True])
        self.assertTrue(all("findings" not in step for step in steps))
        _, hit = self.build(samples=samples, review_enabled=False)
        self.assertEqual((first["status"], hit["status"]), ("built", "hit"))
        checked, second = self.build(samples=samples)
        self.assertTrue(checked["checks"]["review_enabled"])
        self.assertNotEqual(first["lookup_key"], second["lookup_key"])
        self.assertEqual(second["status"], "built")
        self.agents.review.assert_called_once()

    def test_builder_only_exhausted_checks_fail_and_do_not_publish(self):
        self.agents.build.return_value = {"code": "def validate_input(input): return 'reject'"}
        with self.assertRaises(StageFailure) as cause:
            self.build(samples=[(b"1 2", b"public")], review_enabled=False)
        self.assertEqual(cause.exception.status, "validator_failure")
        self.assertEqual(self.agents.build.call_count, 2)
        self.agents.review.assert_not_called()
        self.assertFalse(list(self.cache.glob("*.json")))

    def test_numeric_guard_preserves_grammar_shape_and_raw_bytes(self):
        role, _ = self.build(samples=[(b"+1 002\n", b"text")])
        self.assertTrue(role["checks"]["integer_input_guard"])
        self.assertEqual(role["checks"]["official_count"], 1)
        self.assertNotIn("output", role["fixtures"][0])
        for sep in (b" ", b"\t", b"\n", b"\r\n", b"\v", b"\f"):
            self.assertEqual(self.box.validate_input(role["code"], b" +1" + sep + b"002 \r\n")["status"], "accept")
        for bad in ("1\u00a02", "1\u202f2", "1\u20032", "١ 2", "1_0 12", "1 2 3", "2", "3 1"):
            self.assertEqual(self.box.validate_input(role["code"], bad.encode())["status"], "reject", repr(bad))
        # Put the determining field after the submission output cap.
        data = b"7" + b" " * (1024 * 1024 - 2) + b"6"
        self.assertEqual(self.box.validate_input(role["code"], data)["status"], "reject")
        self.assertEqual(self.box.validate_input(role["code"], data[:-1] + b"8")["status"], "accept")

    def test_mixed_unicode_and_significant_lines(self):
        raw = "a\u00a0 b\r\n\t𝟛\r\n".encode()
        self.agents.build.return_value = {"code": f"def validate_input(input):\n return None if input == {raw!r} else 'byte mismatch'"}
        for text in ("Input\nAn arbitrary UTF-8 string on two lines.\nOutput\nText",
                     NUMERIC.replace("L R", "L,R"), NUMERIC.replace("L R", "L plus R"),
                     NUMERIC.replace("L R", "L : R"), NUMERIC.replace("L R", "L\u00a0R"),
                     NUMERIC.replace("- All values in the input are integers.", "- Some values are integers."),
                     NUMERIC + "\nUnicode digits are legal."):
            with self.subTest(text=text):
                role, _ = self.build(statement=text, samples=[(raw, b"")])
                self.assertFalse(role["checks"]["integer_input_guard"])
                self.assertEqual(self.box.validate_input(role["code"], raw)["status"], "accept")
                self.assertEqual(self.box.validate_input(role["code"], raw.replace(b"\r", b""))["status"], "reject")

    def test_fenced_samples_preserve_bytes_and_abstain_on_ambiguous_prose(self):
        text = "## Sample Input 1\r\n```text\r\n+01 2\r\n\r\n```\r\n## Sample Output 1\r\n```\r\ny\r\n```\r\nExplanation."
        self.assertEqual(checks.fenced_samples(text), ((b"+01 2\r\n\r\n", b"y\r\n"),))
        self.assertFalse(checks.fenced_samples(text.replace("Output 1", "Output 2")))
        self.assertFalse(checks.fenced_samples(text.replace("```text", "Here is some prose")))
        self.assertFalse(checks.fenced_samples(text.rsplit("```", 1)[0]))
        built, _ = self.build(statement=text)
        self.assertEqual(built["checks"]["sample_source"], "fenced_statement")
        built, _ = self.build(statement="An opaque statement with no samples.")
        self.assertEqual(built["checks"]["official_samples"], "not_available")
        self.assertEqual([f["category"] for f in built["fixtures"]], ["input_abi"])

    def test_failed_required_sample_reaches_builder_before_review(self):
        self.agents.build.side_effect = [{"code": "def validate_input(input): return 'Reject all'"}, {"code": TWO}]
        result, _ = self.build(samples=[(b"1 2\n", b"private output")])
        self.assertEqual(result["iteration"], 1)
        feedback = self.agents.build.call_args_list[1].args[4]
        self.assertEqual(feedback["mismatches"][0]["observed"], "reject")
        self.assertNotIn("private output", str(feedback))
        self.assertEqual(self.agents.review.call_count, 1)
        self.assertEqual(self.agents.review.call_args.args[3], result["code"])

    def test_crash_triggers_repair_even_when_rejection_would_be_expected(self):
        self.agents.extract.return_value = {"rules": [], "form": "single_integer"}
        self.agents.review.side_effect = [{"findings": ["Inspect zero."]}, {"findings": []}]
        self.agents.build.return_value = {"code": "def validate(input, output):\n return None if int(output) >= -100 else 'x'"}
        with self.assertRaises(StageFailure) as error:
            self.build("output")
        self.assertEqual(error.exception.status, "validator_failure")
        self.assertEqual(self.agents.review.call_count, 1)
        self.assertFalse(list(self.cache.glob("*.json")))
        events = [call for call in self.trace.event.call_args_list if call.args[0] == "validator.fixture"]
        self.assertTrue(any(call.args[2]["observed"]["status"] == "crash" and not call.args[2]["agrees"]
                            for call in events))

    def test_malformed_review_retries_same_code_without_spending_code_budget(self):
        self.profile["repairs"]["validator"] = 0
        transport = RecordingTransport(SPEC, {"code": TWO}, {"accepted": True}, {"findings": []})
        self.agents = Agents(self.profile, self.trace, transport)
        role, _ = self.build(samples=[(b"1 2", b"public")])
        self.assertEqual((role["iteration"], self.agents.call_count), (0, 4))
        self.assertEqual([r["response_format"]["json_schema"]["name"] for r in transport.requests],
                         ["extract", "build", "review_input", "review_input"])
        for request in transport.requests[-2:]:
            self.assertIn(role["code"], request["messages"][-1]["content"])
            self.assertEqual(len(request["messages"]), 2)
        calls = [c for c in self.trace.event.call_args_list if c.kwargs.get("kind") == "generation"]
        self.assertEqual(sum(c.kwargs["usage"]["completion_tokens"] for c in calls), 8)

    def test_exhausted_format_and_provider_errors_never_publish_a_cache_entry(self):
        for errors, exception, calls in (([{}] * 3, ResponseError, 5),
                                         ([ProviderError("unavailable")], ProviderError, 3)):
            with self.subTest(exception=exception):
                transport = RecordingTransport(SPEC, {"code": TWO}, *errors)
                self.agents = Agents(self.profile, self.trace, transport)
                with self.assertRaises(exception):
                    self.build(samples=[(b"0 2", b"public")])
                self.assertEqual(self.agents.call_count, calls)
                self.assertFalse(list(self.cache.glob("*.json")))

    def test_infrastructure_failure_does_not_become_repair_or_rejection(self):
        with patch.object(self.box, "validate_input", return_value={"status": "infrastructure_error"}):
            with self.assertRaises(StageFailure) as error:
                self.build()
        self.assertEqual(error.exception.status, "infrastructure_error")
        self.agents.build.assert_called_once()
        self.agents.review.assert_not_called()
        self.assertFalse(list(self.cache.glob("*.json")))

    def test_custom_output_with_no_sample_checks_abi_without_guessing_valid_input(self):
        self.agents.extract.return_value = {"rules": [], "form": "custom"}
        self.agents.build.side_effect = [{"code": "def validate(input): return None"}, {"code": OUTPUT}]
        role, _ = self.build("output")
        self.assertEqual(role["iteration"], 1)
        self.assertEqual(role["checks"]["official_samples"], "not_available")
        self.assertEqual(role["fixtures"][0]["category"], "output_abi")
        self.assertEqual(self.box.validate(role["code"], b"2", b"-1 0")["status"], "accept")

    def test_official_non_scalar_output_can_correct_wrongly_chosen_form(self):
        self.agents.extract.return_value = {"rules": [], "form": "single_integer"}
        self.agents.build.return_value = {"code": OUTPUT}
        role, _ = self.build("output", samples=[(b"2", b"-1 0")])
        self.assertEqual((role["iteration"], role["spec"]["form"], role["code"]), (1, "custom", OUTPUT))
        self.assertEqual(self.agents.build.call_args.args[3], SINGLE_INTEGER)
        self.assertIn("form_correction", self.agents.build.call_args.args[4])

    def test_reviewer_can_correct_scalar_form_using_a_literal_output_instruction(self):
        instruction = "Print either two decimal integers or the single token -1."
        self.agents.extract.return_value = {"rules": [instruction], "form": "single_integer"}
        self.agents.review.side_effect = [{"findings": ["A pair of decimal integers is also legal."]},
                                          {"findings": []}]
        self.agents.build.return_value = {"code": """import re
def validate(input, output):
    tokens = output.split()
    if tokens == [b"-1"] or len(tokens) == 2 and all(re.fullmatch(rb"[+-]?[0-9]+", t) for t in tokens):
        return None
    return "Expected two integers or -1"
"""}
        role, _ = self.build("output", statement="Output\n" + instruction, samples=[(b"0", b"-1")])
        self.assertEqual((role["iteration"], role["spec"]["form"]), (1, "custom"))
        feedback = self.agents.build.call_args.args[4]
        self.assertEqual(feedback["form_correction"], {"source": "statement_output", "clause": instruction})
        self.assertEqual(self.box.validate(role["code"], b"0", b"1 2")["status"], "accept")
        self.assertEqual(self.box.validate(role["code"], b"0", b"0")["status"], "reject")
        self.assertEqual(role["checks"]["official_count"], 1)

    def test_semantic_findings_keep_scalar_checks_for_established_integer_form(self):
        self.agents.extract.return_value = {"rules": [], "form": "single_integer"}
        self.agents.review.side_effect = [{"findings": ["The distance is nonnegative."]}, {"findings": []}]
        self.agents.build.return_value = {"code": SINGLE_INTEGER}
        role, _ = self.build("output", statement="Input\nPrint two integers.\nOutput\nPrint one integer.")
        self.assertEqual(role["spec"]["form"], "single_integer")
        self.assertNotIn("form_correction", self.agents.build.call_args.args[4])
        self.assertTrue(any(f["output"] == "-2\n" and f["expected"] for f in role["fixtures"]))

    def test_explicit_numeric_representation_and_contradictory_sample_preserve_legal_bytes(self):
        for instruction in ("A single U+202F separates the fields.", "Use Arabic-Indic digits.",
                            "Separate fields with a THIN SPACE.", "Values are encoded in octal."):
            with self.subTest(instruction=instruction):
                self.assertFalse(checks.integer_input_policy(NUMERIC.replace("Constraints", instruction + "\nConstraints")))
        sin, sout = b"1\xff2", b"answer\xfe"
        self.agents.build.return_value = {"code": f"def validate_input(input): return None if input == {sin!r} else 'raw bytes'"}
        role, _ = self.build(samples=[(sin, sout)])
        self.assertFalse(role["checks"]["integer_input_guard"])
        self.assertEqual(role["checks"]["integer_policy_conflict_sample"], 1)
        self.assertEqual(role["fixtures"][0]["input"], {"encoding": "base64", "data": "Mf8y"})
        self.assertNotIn("output", role["fixtures"][0])
        self.agents.extract.return_value = {"form": "custom", "rules": []}
        self.agents.build.return_value = {"code": f"def validate(input, output): return None if output == {sout!r} else 'mismatch'"}
        output, _ = self.build("output", samples=[(sin, sout)])
        self.assertEqual(output["fixtures"][0]["output"], {"encoding": "base64", "data": "YW5zd2Vy/g=="})

    def test_cache_uses_only_effective_validator_settings_and_public_samples(self):
        samples = [(b"1 2", b"word")]
        _, initial = self.build(samples=samples)
        self.profile["generation"]["max_rounds"] += 1
        self.profile["sandbox"]["generated_input_bytes"] += 1
        self.profile["repairs"]["input"] += 1
        _, hit = self.build(samples=[(b"1 2", b"unrelated output for input validator")])
        self.assertEqual((hit["status"], hit["lookup_key"]), ("hit", initial["lookup_key"]))
        for key, nested in (("validator_response", "repairs"), ("max_tokens", "validator_review"),
                            ("retry_max_tokens", "validator_review"), ("validator", "repairs")):
            self.profile[nested][key] += 1
            self.assertEqual(self.build(samples=samples)[1]["status"], "built")
        self.assertEqual(self.build(samples=[(b"2 3", b"word")])[1]["status"], "built")
        with patch.object(checks, "CHECKS_VERSION", "changed"):
            self.assertEqual(self.build(samples=samples)[1]["status"], "built")
