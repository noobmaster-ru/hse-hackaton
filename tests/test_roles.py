import json
import socket
import ssl
import unittest
from unittest.mock import Mock, patch

from v2.contracts import parse
from v2.provider import OpenRouter, ProviderError, Reply, ResponseError, TunnelConnection
from v2.roles import Agents, VALIDATOR_VERSION


CONFIG = {"model": "qwen/qwen3.6-27b", "model_settings": {
    "temperature": 0.0, "max_tokens": 8192, "timeout_seconds": 150}, "prompt_version": "v1"}
RULE = "Print one integer."
STATEMENT = "===DATA===\r\n  Read one integer.\r\n" + RULE
SPEC = {"rules": [RULE], "time_seconds": None, "time_clause": None,
        "memory_mib": None, "memory_clause": None}
OUTPUT_SPEC = dict(SPEC, form="single_integer")
CODE = {"code": "def validate(stdin, stdout):\n    return None\n"}
INPUT_CODE = {"code": "def validate_input(stdin):\n    return None\n"}
REVIEW = {"accepted": True, "findings": [], "fixtures": {
    "normal": {"stdin": "2\n", "stdout": "7\n", "expected": True, "clause_id": 3},
    "boundary": {"stdin": "0\n", "stdout": "0", "expected": True, "clause_id": 3},
    "malformed": {"stdin": "1\n", "stdout": "x", "expected": False, "clause_id": 3}}}
INPUT_REVIEW = {**REVIEW, "fixtures": {
    name: {key: value for key, value in fixture.items() if key != "stdout"}
    for name, fixture in REVIEW["fixtures"].items()}}


class RecordingTransport:
    def __init__(self, *values):
        self.values = list(values)
        self.requests = []

    def complete(self, request):
        self.requests.append(request)
        value = self.values.pop(0)
        if isinstance(value, BaseException):
            raise value
        text = json.dumps(value) if not isinstance(value, str) else value
        return Reply(text, {"prompt_tokens": 3, "completion_tokens": 2}, "test-id")


class RoleTests(unittest.TestCase):
    def test_separate_histories_and_exact_bytes(self):
        source = "// RESTRICTED_SOURCE\r\n// ===DATA===\r\n"
        draft = {"stdin": " CANDIDATE_DATA\r\n", "hypothesis": "GENERATOR_HYPOTHESIS"}
        transport = RecordingTransport(draft, OUTPUT_SPEC, CODE, REVIEW, draft)
        trace = Mock()
        agents = Agents(CONFIG, trace, transport)
        self.assertEqual(agents.generate(STATEMENT, source, None, None, 0), draft)
        self.assertEqual(agents.extract("output", STATEMENT), OUTPUT_SPEC)
        agents.build("output", STATEMENT, SPEC, None, [], 0)
        agents.review("output", STATEMENT, SPEC, CODE["code"], 0)
        agents.generate(STATEMENT, source, draft, "Only numbers.", 1)
        contracts = ("generate", "extract_output", "build", "review", "generate")
        for request, span, contract in zip(transport.requests, trace.event.call_args_list, contracts, strict=True):
            output_format = request["response_format"]
            self.assertEqual(output_format["type"], "json_schema")
            schema = output_format["json_schema"]
            self.assertEqual(schema["name"], contract)
            self.assertIs(schema["strict"], True)
            self.assertIs(schema["schema"]["additionalProperties"], False)
            self.assertEqual(request["provider"], {"require_parameters": True})
            self.assertEqual(span.args[1]["request"], request)
            self.assertNotIn("stop", request)
            self.assertNotIn("END_RESPONSE", request["messages"][0]["content"])
        for request in transport.requests[1:4]:
            messages = "\n".join(m["content"] for m in request["messages"])
            self.assertIn(STATEMENT, messages)
            for forbidden in ("RESTRICTED_SOURCE", "CANDIDATE_DATA", "GENERATOR_HYPOTHESIS", "Only numbers."):
                self.assertNotIn(forbidden, messages)
            self.assertNotIn("tools", request)
        self.assertNotEqual(transport.requests[1]["messages"][0], transport.requests[3]["messages"][0])
        generator_initial = transport.requests[0]["messages"][1]["content"]
        self.assertIn(source, generator_initial)
        self.assertIn(STATEMENT, generator_initial)
        repair = transport.requests[-1]["messages"][-1]["content"]
        self.assertIn(draft["stdin"], repair)
        self.assertIn("Only numbers.", repair)
        self.assertEqual(len(transport.requests[0]["messages"]), 2)
        self.assertEqual(len(transport.requests[3]["messages"]), 2)
        self.assertEqual(trace.event.call_count, 5)
        name, inputs, outputs = trace.event.call_args.args
        self.assertEqual(inputs["iteration"], 1)
        self.assertEqual(inputs["role"], "generator")
        self.assertEqual(inputs["prompt_sha256"], VALIDATOR_VERSION)
        self.assertEqual(trace.event.call_args.kwargs["usage"]["completion_tokens"], 2)
        self.assertEqual(outputs["status"], "ok")

    def test_output_scope_is_applied_at_extraction_build_and_review(self):
        transport = RecordingTransport(OUTPUT_SPEC, CODE, REVIEW, SPEC)
        agents = Agents(CONFIG, Mock(), transport)
        agents.extract("output", STATEMENT)
        agents.build("output", STATEMENT, SPEC, None, [], 0)
        agents.review("output", STATEMENT, SPEC, CODE["code"], 0)
        agents.extract("input", STATEMENT)
        prompts = [request["messages"][-1]["content"] for request in transport.requests]
        for prompt in prompts[:3]:
            self.assertIn("Never derive an output range", prompt)
        self.assertNotIn("Never derive an output range", prompts[3])
        self.assertIn("[+-]?[0-9]+", prompts[1])
        self.assertIn(r'return None\n"}', prompts[1])
        self.assertIn("use -2 or 0", prompts[2])
        self.assertIn("1_0", prompts[2])

    def test_input_scope_covers_lexical_syntax_and_surplus_data(self):
        transport = RecordingTransport(SPEC, INPUT_CODE, INPUT_REVIEW)
        agents = Agents(CONFIG, Mock(), transport)
        agents.extract("input", STATEMENT)
        agents.build("input", STATEMENT, SPEC, None, [], 0)
        result = agents.review("input", STATEMENT, SPEC, INPUT_CODE["code"], 0)
        prompts = [request["messages"][-1]["content"] for request in transport.requests]
        for prompt in prompts:
            self.assertIn("including additional tokens or rows", prompt)
            self.assertIn("Permit ordinary trailing whitespace", prompt)
            self.assertIn("signed ASCII decimal syntax", prompt)
        self.assertIn("Inspect EOF handling explicitly", prompts[2])
        self.assertIn("[+-]?[0-9]+", prompts[1])
        self.assertIn("validate_input(stdin: bytes)", prompts[1])
        self.assertNotIn("stdout", prompts[1])
        self.assertNotIn('"stdout"', prompts[2])
        schema = transport.requests[-1]["response_format"]["json_schema"]
        self.assertEqual(schema["name"], "review_input")
        for fixture in schema["schema"]["properties"]["fixtures"]["properties"].values():
            self.assertEqual(set(fixture["required"]), {"stdin", "expected", "clause_id"})
            self.assertFalse(fixture["additionalProperties"])
        self.assertTrue(all("stdout" not in fixture for fixture in result["fixtures"]))
        for stdout in ("", "Yes\n"):
            fixtures = dict(INPUT_REVIEW["fixtures"])
            fixtures["normal"] = dict(fixtures["normal"], stdout=stdout)
            with self.subTest(stdout=stdout), self.assertRaises(ResponseError):
                parse(json.dumps(dict(INPUT_REVIEW, fixtures=fixtures)), "review_input", STATEMENT)

    def test_hypothesis_single_line_with_unicode_character_limit(self):
        obj = {"stdin": "1\n", "hypothesis": "The count changes at " + "≥" * 379}
        self.assertEqual(parse(json.dumps(obj), "generate", STATEMENT), obj)
        for hypothesis in (obj["hypothesis"] + "≥", "字" * 400, "First thought.\nLater thought."):
            with self.assertRaises(ResponseError):
                parse(json.dumps(dict(obj, hypothesis=hypothesis)), "generate", STATEMENT)
        self.assertEqual(parse(json.dumps(obj) + "\nEND_RESPONSE", "generate", STATEMENT), obj)

    def test_extracts_only_one_complete_outer_object_and_keeps_raw_trace(self):
        obj = {"stdin": ' {x} "\\ \r\n', "hypothesis": "The count differs."}
        source = json.dumps(obj)
        wrapped = f"Here is the result [draft].\n```json\n{source}\n```\nEND_RESPONSE"
        trace = Mock()
        transport = RecordingTransport(wrapped, obj)
        agents = Agents(CONFIG, trace, transport)
        self.assertEqual(agents.generate(STATEMENT, "source", None, None, 0), obj)
        self.assertEqual(trace.event.call_args.args[2]["response"], wrapped)
        agents.generate(STATEMENT, "source", obj, "Try again.", 1)
        self.assertEqual(transport.requests[-1]["messages"][2]["content"], source)
        for invalid in (source + source, "[" + source + "]", source[:-1],
                        source + '\n{"x":', '{"stdin":"a\nb","hypothesis":"x"}',
                        'prefix {"stdin":"a","stdin":"b","hypothesis":"x"} END_RESPONSE'):
            with self.subTest(invalid=invalid), self.assertRaises(ResponseError):
                parse(invalid, "generate", STATEMENT)

    def test_structural_form_is_required_only_for_output_extraction(self):
        for form in ("single_integer", "custom"):
            result = parse(json.dumps(dict(SPEC, form=form)), "extract_output", STATEMENT)
            self.assertEqual(result["form"], form)
        for spec, operation in [(SPEC, "extract_output"), (dict(SPEC, form="numeric"), "extract_output"),
                                (OUTPUT_SPEC, "extract")]:
            with self.assertRaises(ResponseError):
                parse(json.dumps(spec), operation, STATEMENT)

    def test_interrupted_model_call_records_span_and_propagates(self):
        trace = Mock()
        agents = Agents(CONFIG, trace, RecordingTransport(KeyboardInterrupt()))
        with self.assertRaises(KeyboardInterrupt):
            agents.extract("input", STATEMENT)
        self.assertEqual(trace.event.call_args.args[2]["status"], "interrupted")

    def test_single_integer_review_explains_lexical_labels_and_isolates_feedback(self):
        transport = RecordingTransport(REVIEW, SPEC, INPUT_REVIEW)
        agents = Agents(CONFIG, Mock(), transport)
        message = "The previous malformed fixture is a syntactically valid integer."
        agents.review("output", STATEMENT, OUTPUT_SPEC, CODE["code"], 1, feedback=message)
        agents.extract("input", STATEMENT)
        agents.review("input", STATEMENT, SPEC, INPUT_CODE["code"], 0)
        output_prompt = transport.requests[0]["messages"][-1]["content"]
        self.assertIn("Malformed stdout MUST have a lexical or token-count error", output_prompt)
        self.assertIn("two integer tokens", output_prompt)
        self.assertIn("Cite the", output_prompt)
        self.assertIn("Review feedback on prior fixture labels", output_prompt)
        self.assertIn(message, output_prompt)
        for request in transport.requests[1:]:
            self.assertNotIn(message, json.dumps(request))
            self.assertNotIn("single_integer form explicitly", json.dumps(request))

    def test_failure_types_never_retry(self):
        for result, error, status in [
            (ProviderError("HTTP 503"), ProviderError, "provider_error"),
            ("non JSON", ResponseError, "malformed_response"),
            ('{"stdin":"x","stdin":"y","hypothesis":"x"}', ResponseError, "malformed_response"),
            ({"stdin": None, "hypothesis": "guess"}, ResponseError, "malformed_response"),
        ]:
            with self.subTest(status=status, result=result):
                transport = RecordingTransport(result)
                trace = Mock()
                with self.assertRaises(error):
                    Agents(CONFIG, trace, transport).generate("statement", "source", None, None, 0)
                self.assertEqual(len(transport.requests), 1)
                self.assertEqual(trace.event.call_args.args[2]["status"], status)

    def test_schema_limits_and_clauses(self):
        self.assertEqual(parse(json.dumps(SPEC), "extract", STATEMENT), SPEC)
        self.assertEqual(parse('{"stdin":"","hypothesis":"empty input"}', "generate", "")["stdin"], "")
        self.assertEqual(parse('{"stdin":null,"hypothesis":null}', "generate", "")["stdin"], None)
        bad = [(dict(SPEC, time_seconds=1), "extract"),
               (dict(SPEC, time_seconds=True, time_clause=RULE), "extract"),
               (dict(SPEC, time_seconds=2, time_clause="not in statement"), "extract"),
               (dict(REVIEW, accepted=True, findings=["contradiction"]), "review"),
               (dict(REVIEW, fixtures={}), "review"),
               (dict(REVIEW, fixtures=list(REVIEW["fixtures"].values())), "review"),
               ({"stdin":"x", "hypothesis": "x", "priority": 0}, "generate")]
        for value, operation in bad:
            with self.subTest(value=value), self.assertRaises(ResponseError):
                parse(json.dumps(value), operation, STATEMENT)

    def test_review_index_preserves_statement_and_exact_citations(self):
        clause = "  Пусть $$$1 \\leq n \\leq 10^4$$$.  "
        statement = "Задача.\r\n\r\n" + clause
        trace = Mock()
        transport = RecordingTransport(INPUT_REVIEW)
        agents = Agents(CONFIG, trace, transport)
        result = agents.review("input", statement, SPEC, INPUT_CODE["code"], 0)
        messages = transport.requests[0]["messages"]
        self.assertIn(statement, messages[1]["content"])
        self.assertIn("1 | Задача.\n3 | " + clause, messages[1]["content"])
        self.assertNotIn("2 | ", messages[1]["content"])
        self.assertEqual([f["category"] for f in result["fixtures"]], ["normal","boundary","malformed"])
        self.assertTrue(all(f["clause"] == clause and "clause_id" not in f for f in result["fixtures"]))
        self.assertEqual(json.loads(trace.event.call_args.args[2]["response"]), INPUT_REVIEW)

    def test_invalid_review_categories_labels_and_ids(self):
        statement = "header\n\n" + RULE
        for category, updates in [("normal", {"expected": False}), ("malformed", {"expected": True}),
                                  ("normal", {"clause_id": 2}), ("boundary", {"clause_id": 4}),
                                  ("normal", {"clause_id": True}), ("normal", {"clause_id": "3"})]:
            with self.subTest(category=category, updates=updates):
                fixtures = dict(REVIEW["fixtures"])
                fixtures[category] = dict(fixtures[category], **updates)
                with self.assertRaises(ResponseError):
                    parse(json.dumps(dict(REVIEW, fixtures=fixtures)), "review", statement)

    def test_unambiguous_quoted_limit_must_match_units(self):
        cases = [
            ("time_seconds", "time_clause", "2 seconds", 2),
            ("time_seconds", "time_clause", "Time limit per test: 1 500 ms", 1.5),
            ("time_seconds", "time_clause", "Ограничение по времени: 750 миллисекунд", .75),
            ("time_seconds", "time_clause", "Лимит времени: 0,25 с.", .25),
            ("memory_mib", "memory_clause", "Memory limit per test: 256.0 megabytes", 256),
            ("memory_mib", "memory_clause", "Лимит памяти: 32768 КиБ", 32),
            ("memory_mib", "memory_clause", "Memory limit: 32768 KB", 32),
            ("memory_mib", "memory_clause", "Memory limit: 0.5 GiB", 512),
            ("memory_mib", "memory_clause", "Ограничение по памяти: 1 гигабайт", 1024),
            ("memory_mib", "memory_clause", "Time limit 2 s, memory limit 256 MiB", 256),
            ("time_seconds", "time_clause", "Time limit 2 s, memory limit 256 MiB", 2),
        ]
        for key, clause, text, expected in cases:
            with self.subTest(key=key, quote=text):
                spec = dict(SPEC, **{key: expected, clause: text})
                self.assertEqual(parse(json.dumps(spec), "extract", text), spec)
                with self.assertRaisesRegex(ResponseError, "disagrees"):
                    parse(json.dumps(dict(spec, **{key: expected * 2})), "extract", text)

    def test_limit_extraction_retains_freeform_and_does_not_infer(self):
        phrases = ["เวลา ๒ วินาที", "A road takes 2 seconds to traverse.",
                   "Time limit 1 to 3 seconds depending on language", "Time limit 1s or 2s"]
        for text in phrases:
            with self.subTest(text=text):
                quoted = dict(SPEC, time_seconds=1, time_clause=text)
                self.assertEqual(parse(json.dumps(quoted), "extract", text), quoted)
                self.assertEqual(parse(json.dumps(SPEC), "extract", text), SPEC)

    def test_tls_and_host(self):
        context = ssl.create_default_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        sock = Mock()
        with patch.object(socket, "create_connection", return_value=sock) as create, \
                patch.object(context, "wrap_socket", return_value=Mock()) as wrap:
            connection = TunnelConnection("openrouter.ai", timeout=15, context=context)
            connection.request("POST", "/api/v1/chat/completions")
            create.assert_called_once_with(("127.0.0.1", 18443), 15)
            wrap.assert_called_once_with(sock, server_hostname="openrouter.ai")
            wire = connection.sock.sendall.call_args.args[0]
            self.assertIn(b"\r\nHost: openrouter.ai\r\n", wire)
            self.assertNotIn(b"127.0.0.1", wire)

    def test_truncated_completion_records_evidence_before_schema_check(self):
        partial = '{"fixtures":[{"stdin":"  \\n'
        tokens = {"prompt_tokens": 121, "completion_tokens": 8192, "total_tokens": 8313}
        envelope = {"id": "gen-test", "choices": [{"finish_reason": "length",
                    "message": {"content": partial}}], "usage": tokens}
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-secret"}), \
                patch("v2.provider.TunnelConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(envelope).encode()
            trace, parser = Mock(), Mock()
            agents = Agents(CONFIG, trace, parser=parser)
            with self.assertRaisesRegex(ResponseError, "finish_reason='length'"):
                agents.review("input", STATEMENT, SPEC, CODE["code"], 0)
            parser.assert_not_called()
            connection.return_value.request.assert_called_once()
            name, inputs, outputs = trace.event.call_args.args
            self.assertEqual(name, "evaluator.review")
            self.assertEqual(outputs["status"], "malformed_response")
            self.assertEqual(outputs["finish_reason"], "length")
            self.assertEqual(outputs["provider_id"], "gen-test")
            self.assertEqual(outputs["response"], partial)
            self.assertEqual(trace.event.call_args.kwargs["usage"], tokens)

    def test_undelivered_request_is_typed_and_secret_free(self):
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sensitive-test-value"}), \
                patch("v2.provider.TunnelConnection") as connection:
            conn = connection.return_value
            conn.request.side_effect = OSError("sensitive-test-value")
            with self.assertRaises(ProviderError) as caught:
                OpenRouter(CONFIG["model_settings"]).complete({"messages": []})
            self.assertNotIn("sensitive-test-value", str(caught.exception))
            conn.request.assert_called_once()
            conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
