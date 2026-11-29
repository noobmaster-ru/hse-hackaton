"""Native search tools, constrained helper results and isolation."""
from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from harness.dataset import Program, TaskSet
from harness.engine import ExperimentEngine, VERIFIED
from harness.runtime.trace import Trace
from tests.test_harness_engine import MemoryBox
from harness.generated import ExperimentTools, GENERATOR_STDOUT_BYTES, HELPER_STDOUT_BYTES, Helper, HelperError
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import ROOT, configuration
from harness.runtime.sandbox import Execution


GENERATOR = "def generate(seed, count):\n    return ['x\\r\\n']\n"
CHECKER = ("def validate_input(stdin):\n    return stdin.strip().isalpha()\n"
           "def compare_outputs(stdin, reference_stdout, submission_stdout):\n"
           "    return 'match' if reference_stdout.strip() == submission_stdout.strip() else 'wrong_answer'\n")


class ToolEngine:
    def __init__(self, files):
        self.files = files
        self.trace = None
        self.image_id = None
        self.remaining_cases = 100
        self.counts = Counter()
        self.complete = False
        self.observed = []

    def summary(self, status="ok", **fields):
        return {"status": status, "open_targets": ["variant-1"], **fields}

    def test_inputs(self, values, *, detailed=False):
        self.observed.extend(values)
        return self.summary(tested=len(values), detailed=detailed)

class SandboxDouble:
    """Simulate Docker's typed response without running generated Python in host tests."""
    metadata = {"container_id": "fixture", "image_id": "fixture-image"}

    def __init__(self, *args):
        self.messages = []
        self.result = ["x\r\n"]
        self.overrides = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def perform(self, phase, role, language, data):
        if phase == "build":
            return Execution("success")
        entry, *args = json.loads(data)
        self.messages.append((entry, args))
        if entry in self.overrides:
            return self.overrides[entry]
        if entry == "compare_outputs":
            value = "match" if args[1].lower() == args[2].lower() else "wrong_answer"
        elif entry == "validate_input":
            value = len(args[0].strip()) == 1 and args[0].strip().isascii() and args[0].strip().isalpha()
        else:
            value = self.result
        return Execution("success", json.dumps(value).encode(), stderr=b"helper stderr")


class ToolsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = ToolEngine(Artifacts(self.root))
        self.box = SandboxDouble()
        self.cfg = configuration(ROOT / "config.json")
        self.tools = ExperimentTools(self.engine, self.cfg, time.monotonic() + 60, factory=lambda *_: self.box)
        self.addCleanup(self.tools.helpers.close)

    def generate(self, **args):
        return self.tools.dispatch("run_generator", {"python_code": GENERATOR, "seed": 4, "count": 2, **args})

    def test_schemas_arguments_and_recoverable_diagnostics(self):
        self.assertEqual([x["function"]["name"] for x in self.tools.tools],
                         ["test_input", "run_generator", "verify_candidates"])
        for tool in self.tools.tools:
            schema = tool["function"]["parameters"]
            self.assertFalse(schema["additionalProperties"])
            expected = set() if tool["function"]["name"] == "verify_candidates" else set(schema["properties"])
            self.assertEqual(expected, set(schema["required"]))
            self.assertTrue(all(field["description"] for field in schema["properties"].values()))
        for args, reason in (({"python_code": "task_statement"}, "generate(seed, count)"),
                             ({"python_code": "def generate("}, "syntax"),
                             ({"python_code": "def outer():\n def generate(seed, count): pass"}, "top-level"),
                             ({"python_code": "async def generate(seed, count): pass"}, "top-level"),
                             ({"python_code": "def generate(seed, count=1): pass"}, "signature"),
                             ({"python_code": " " * 24000 + "x"}, "24000"),
                             ({"count": True}, "integer"), ({"count": 51}, "limits"),
                             ({"seed": -1}, "limits"), ({"scale": 3}, "unexpected")):
            with self.subTest(args=str(args)[:60]):
                response = self.generate(**args)
                self.assertIn(reason, response["error"])
                self.assertTrue(response["open_targets"])
        self.assertFalse(self.box.messages)
        result = self.tools.dispatch("test_input", {"stdin": " \r\n"})
        self.assertTrue(result["detailed"])
        self.assertEqual(self.engine.observed, [" \r\n"])

    def test_generator_type_caps_empty_and_provenance(self):
        for malformed in ([1], "word", [None], ["1", "2", "3"]):
            self.box.result = malformed
            self.assertIn("list", self.generate()["error"])
        self.box.result = []
        empty = self.generate()
        self.assertEqual((empty["tested"], empty["status"], empty["returned"]), (0, "no_new_inputs", 0))
        self.tools.call_origin = {"call_id": 3, "tool_call_id": "gen"}
        self.box.result = ["x\r\n"]
        self.assertEqual(self.generate(seed=5)["tested"], 1)
        path = self.root / self.engine.call_origin["generator_manifest"]
        data = json.loads(path.read_bytes())
        self.assertEqual(data["sha256"], sha256(GENERATOR.encode()).hexdigest())
        self.assertEqual(data["parameters"], {"seed": 5, "count": 2})
        self.assertEqual(data["origin"], self.tools.call_origin)
        self.assertEqual((path.parent / "source.py").read_bytes(), GENERATOR.encode())
        self.assertEqual(json.loads((path.parent / "1/stdout").read_bytes()), self.engine.observed)
        self.assertEqual((path.parent / "1/stderr").read_bytes(), b"helper stderr")
        self.assertEqual(self.box.messages[-1], ("generate", [5, 2]))
        self.assertEqual(self.engine.counts["helper_executions"], 6)

    def test_truncated_json_and_incomplete_capture_are_not_results(self):
        self.box.overrides["generate"] = Execution("local_limit", b'["', metrics={"stdout_truncated": True})
        self.assertIn("reduce count or size", self.generate()["error"])
        self.box.overrides["generate"] = Execution("success", b'["ok"]', metrics={"capture_incomplete": True})
        self.assertIn("error", self.generate())
        self.box.overrides["generate"] = Execution("success", b'not json')
        self.assertIn("invalid JSON", self.generate()["error"])
        self.assertEqual(self.engine.observed, [])

    def test_generator_only_cap_and_string_array_format(self):
        with ExitStack() as stack:
            checker = Helper(stack, CHECKER, ["validate_input", "compare_outputs"], settings=self.cfg["sandbox"],
                             files=self.engine.files, deadline=time.monotonic() + 30, factory=lambda *_: self.box)
            manifest = json.loads((self.root / checker.directory / "manifest.json").read_bytes())
            self.assertEqual(manifest["json_stdout_bytes"], HELPER_STDOUT_BYTES)
            self.box.overrides["validate_input"] = Execution("success", b" " * HELPER_STDOUT_BYTES + b"1")
            with self.assertRaisesRegex(HelperError, "2100000 JSON bytes"):
                checker("validate_input", "x")
        for bad in (b'["a",]', b'["a"] []', b'[{}]', b'[["a"]]', b'["a", "b", "c"]', b'["\xff"]'):
            self.box.overrides["generate"] = Execution("success", bad)
            self.assertIn("invalid JSON", self.generate()["error"])
        self.box.overrides["generate"] = Execution("success", b' \r\n[ "\\u03c0", "" ] \t\n')
        self.assertEqual(self.generate()["tested"], 2)
        self.assertEqual(self.engine.observed, ["π", ""])

    def letter_experiment(self, max_cases=3):
        # One-letter input. Either uppercase or lowercase representation is accepted.
        # The two erroneous variants print a different character. This task is synthetic.
        task = TaskSet("spelling", b"Print the input letter in either case.", Program(b"upper", "py"),
                       {str(i): Program(role, "py") for i, role in enumerate((b"lower", b"other", b"wrong"))}, {})
        def spell(box, role, data):
            answer = {b"upper": data.strip().upper(), b"lower": data.strip().lower(),
                      b"other": b"!", b"wrong": b"?"}
            return Execution("success", answer[role])
        boxes = []
        def factory(*_):
            box = MemoryBox(len(boxes), spell)
            boxes.append(box)
            return box
        self.engine = ExperimentEngine(task, self.cfg, Artifacts(self.root), Trace("spelling", self.root, {}),
                                       factory=factory, max_cases=max_cases, deadline=time.monotonic()+60)
        self.addCleanup(self.engine.__exit__, None, None, None)
        self.tools = ExperimentTools(self.engine, self.cfg, self.engine.deadline, factory=lambda *_: self.box)
        self.addCleanup(self.tools.helpers.close)
        return boxes

    def verify(self, **arguments):
        return self.tools.dispatch("verify_candidates", arguments)

    def test_group_checks_unknown_alternative_wrong_and_closed_targets_once(self):
        self.letter_experiment(max_cases=1)
        self.assertEqual(self.verify(python_code=CHECKER)["status"], "no_pending_candidates")
        self.assertFalse(list(self.root.glob("helpers/*")))
        self.tools.dispatch("test_input", {"stdin": "a\n"})
        self.assertEqual(self.generate()["status"], "case_budget_exhausted")
        self.assertFalse(self.engine.complete)
        for bad, message in (({}, "Supply python_code"),
                             ({"python_code": "def validate_input(stdin): return True"}, "compare_outputs"),
                             ({"python_code": GENERATOR}, "validate_input")):
            response = self.verify(**bad)
            self.assertIn(message, response["error"])
            self.assertFalse(response["state"]["checker_ready"])
        self.assertFalse(self.box.messages)
        result = self.verify(candidate_ids=["missing", "candidate-0001", "candidate-0002"], python_code=CHECKER)
        self.assertEqual([item["status"] for item in result["results"]], ["unknown_candidate", "semantic_match", VERIFIED])
        self.assertTrue(result["state"]["checker_ready"])
        self.assertEqual(result["state"]["pending_count"], 1)
        self.assertIn("revision_reason", self.verify(python_code=CHECKER+"\n")["error"])
        result = self.verify(candidate_ids=["candidate-0001", "candidate-0002", "candidate-0003", "candidate-0003"])
        self.assertEqual([row["status"] for row in result["results"]],
                         ["already_checked", "already_verified", VERIFIED, "already_verified"])
        self.assertEqual(self.engine.counts["checker_builds"], 1)
        self.assertEqual(self.engine.counts["checker_creations"], 1)
        self.assertEqual(self.engine.counts["checker_reuses"], 1)
        self.assertEqual(self.engine.counts["candidate_checks"], 3)
        self.assertEqual(len(list(self.root.glob("checker/*/source.py"))), 1)
        self.assertTrue(self.engine.complete)
        self.assertEqual(self.engine.stop_reason, "case_budget")
        self.assertEqual(result["state"]["pending_by_target"], {})

    def test_error_in_checker_can_be_repaired_before_confirmation(self):
        self.letter_experiment(max_cases=1)
        self.tools.dispatch("test_input", {"stdin": "x"})
        self.box.overrides["validate_input"] = Execution("runtime_error", stderr=b"synthetic import failure")
        old = CHECKER + "# first version\n"
        result = self.verify(candidate_ids=["candidate-0002"], python_code=old)
        self.assertEqual(result["results"][0]["status"], "inconclusive")
        self.assertIn("synthetic import failure", result["results"][0]["diagnostic"])
        self.assertFalse(result["state"]["checker_ready"])
        self.assertEqual(result["state"]["pending_count"], 3)
        self.assertEqual(self.verify(candidate_ids=["candidate-0002"], python_code=old)["results"][0]["status"],
                         "already_checked")
        self.assertEqual(self.engine.counts["checker_builds"], 1)
        self.box.overrides.clear()
        fixed = self.verify(candidate_ids=["candidate-0002"], python_code=CHECKER)
        self.assertEqual(fixed["results"][0]["status"], VERIFIED)
        self.assertEqual(self.engine.counts["checker_builds"], 2)
        self.assertEqual(len(list(self.root.glob("verification/candidate-0002/*/summary.json"))), 2)
        self.assertEqual(len(list(self.root.glob("checker/*/source.py"))), 2)

    def test_broken_comparator_after_successful_validation_at_case_limit_is_repairable(self):
        self.letter_experiment(max_cases=1)
        self.tools.dispatch("test_input", {"stdin": "x"})
        self.box.overrides["compare_outputs"] = Execution("runtime_error", stderr=b"synthetic check error")
        old = CHECKER + "# broken comparator\n"
        result = self.verify(python_code=old)
        self.assertEqual([r["checker_error"] for r in result["results"]], ["compare_outputs"] * 3)
        self.assertFalse(result["state"]["checker_ready"])
        self.assertEqual(result["state"]["pending_count"], 3)
        self.assertFalse(self.engine.complete)
        repeats = self.verify(candidate_ids=list(self.engine.candidates), python_code=old)
        self.assertTrue(all(row["status"] == "already_checked" for row in repeats["results"]))
        self.assertEqual(self.engine.counts["checker_builds"], 1)
        self.box.overrides.clear()
        fixed = self.verify(python_code=CHECKER)
        self.assertEqual([r["status"] for r in fixed["results"]], ["semantic_match", VERIFIED, VERIFIED])
        self.assertTrue(self.engine.complete)
        self.assertEqual(self.engine.counts["checker_builds"], 2)

    def test_deliberately_uncertain_validator_remains_ready(self):
        self.letter_experiment(max_cases=1)
        self.tools.dispatch("test_input", {"stdin": "x"})
        self.box.overrides["validate_input"] = Execution("success", b"null")
        result = self.verify(python_code=CHECKER)
        self.assertTrue(all(r["status"] == "inconclusive" and "checker_error" not in r for r in result["results"]))
        self.assertTrue(result["state"]["checker_ready"])
        self.assertEqual(self.engine.counts["verification_pairs"], 0)

    def test_repeat_series_skips_helper_and_uses_current_pending_state(self):
        self.letter_experiment(max_cases=2)
        self.box.result = ["a", "b"]
        self.tools.call_origin = {"call_id": 3, "tool_call_id": "first"}
        first = self.generate()
        self.assertEqual((first["status"], first["tested"], first["returned"]), ("ok", 2, 2))
        self.assertEqual(self.engine.counts["helper_executions"], 1)
        self.tools.call_origin = {"call_id": 4, "tool_call_id": "check"}
        self.verify(candidate_ids=["candidate-0002"], python_code=CHECKER)
        counts = self.engine.counts.copy()
        self.tools.call_origin = {"call_id": 5, "tool_call_id": "again"}
        repeat = self.generate()
        self.assertEqual((repeat["status"], repeat["repeat_of_call"], repeat["requested"], repeat["returned"],
                          repeat["previous_returned"], repeat["tested"], repeat["duplicates"]),
                         ("duplicate_generator", 3, 2, 0, 2, 0, 0))
        self.assertIn("variant-2", repeat["state"]["verified_targets"])
        self.assertEqual(repeat["state"]["remaining_cases"], 0)
        self.assertGreater(repeat["state"]["pending_count"], 0)
        for key in ("helper_executions", "search_reference_executions", "search_submission_executions"):
            self.assertEqual(self.engine.counts[key], counts[key])
        self.assertEqual(self.engine.counts["suppressed_generator_calls"], 1)
        self.assertEqual(self.engine.counts["known_inputs_skipped"], 2)
        self.assertEqual(self.generate(seed=8)["status"], "case_budget_exhausted")

    def test_direct_repeat_and_distinct_generator_arguments(self):
        self.letter_experiment(max_cases=6)
        self.tools.dispatch("test_input", {"stdin": "x"})
        duplicate = self.tools.dispatch("test_input", {"stdin": "x"})
        self.assertEqual((duplicate["status"], duplicate["case_id"], duplicate["tested"], duplicate["duplicates"]),
                         ("duplicate_input", "case-0001", 0, 1))
        self.assertNotIn("observation", duplicate)
        self.assertGreater(duplicate["state"]["pending_count"], 0)
        self.box.result = ["x"]
        for options in ({}, {"seed": 5}, {"count": 1}, {"python_code": GENERATOR+"\n"}):
            no_new = self.generate(**options)
            self.assertEqual((no_new["status"], no_new["tested"], no_new["returned"], no_new["duplicates"]),
                             ("no_new_inputs", 0, 1, 1))
        self.assertEqual(self.engine.counts["helper_executions"], 4)
        self.assertEqual(self.engine.counts["search_reference_executions"], 1)
        self.assertEqual(self.engine.counts["known_inputs_skipped"], 5)
        self.assertEqual(self.engine.counts["suppressed_generator_calls"], 0)
        # Search evidence and series identities start fresh, even for the same task and source.
        self.root = self.root / "another-task"
        self.root.mkdir()
        self.letter_experiment()
        fresh = self.generate()
        self.assertEqual((fresh["status"], fresh["tested"], self.engine.counts["helper_executions"]), ("ok", 1, 1))

    def test_failed_and_partially_rejected_series_remain_retryable(self):
        self.letter_experiment(max_cases=4)
        self.box.overrides["generate"] = Execution("runtime_error", stderr=b"synthetic failure")
        self.assertEqual(self.generate()["status"], "invalid_request")
        self.box.overrides.clear()
        self.engine.config["sandbox"]["max_input_bytes"] = 2
        self.box.result = ["x", "oversized"]
        result = self.generate()
        self.assertEqual((result["status"], result["tested"]), ("invalid_request", 1))
        retry = self.generate()
        self.assertEqual((retry["status"], retry["tested"], retry["duplicates"]), ("invalid_request", 0, 1))
        self.assertEqual(self.engine.counts["helper_executions"], 3)
        self.assertEqual(self.engine.counts["suppressed_generator_calls"], 0)

    def test_fully_returned_reference_failure_series_is_not_repeated(self):
        self.letter_experiment()
        for program in self.engine.task.submissions:
            self.assertEqual(self.engine.solutions[program]["observations"], 0)
        self.engine.factory = lambda *_: MemoryBox(0, lambda *_: Execution("runtime_error"))
        self.box.result = ["x", "y"]
        first = self.generate()
        self.assertEqual((first["status"], first["tested"], first["returned"]), ("reference_failures_only", 2, 2))
        self.assertEqual(self.generate()["status"], "duplicate_generator")
        self.assertEqual(self.engine.counts["search_reference_executions"], 2)
        self.assertEqual(self.engine.counts["helper_executions"], 1)

    def test_empty_successful_series_has_zero_known_rows_when_suppressed(self):
        self.letter_experiment()
        self.box.result = []
        first = self.generate()
        repeat = self.generate()
        self.assertEqual((first["status"], first["requested"], first["returned"], first["duplicates"]),
                         ("no_new_inputs", 2, 0, 0))
        self.assertEqual((repeat["status"], repeat["known_inputs_skipped"]), ("duplicate_generator", 0))
        self.assertEqual(self.engine.counts["helper_executions"], 1)

    def test_invalid_validator_and_comparator_types_are_inconclusive(self):
        self.letter_experiment()
        self.tools.dispatch("test_input", {"stdin": "x"})
        for i, (entry, value) in enumerate((("validate_input", 1), ("compare_outputs", {"status": "match"}))):
            self.box.overrides = {entry: Execution("success", json.dumps(value).encode())}
            result = self.verify(candidate_ids=["candidate-0002"], python_code=CHECKER+f"# v{i}\n")
            self.assertEqual(result["results"][0]["status"], "inconclusive")
            self.assertIn(entry+" must return", result["results"][0]["diagnostic"])
        self.assertEqual(self.engine.report()["locally_verified_pairs"], 0)

    def test_default_group_fair_invalid_input_keeps_other_checks_alive(self):
        self.letter_experiment()
        self.tools.dispatch("test_input", {"stdin": "xy"})
        self.tools.dispatch("test_input", {"stdin": "az"})
        # Equal-size candidates preserve temporal order within a target; default batch
        # traverses all three targets before a second input on any one of them.
        ids = self.engine.recommended_ids(5)
        self.assertEqual(ids, ["candidate-0001", "candidate-0002", "candidate-0003", "candidate-0004", "candidate-0005"])
        rows = self.verify(python_code=CHECKER)["results"]
        self.assertEqual([x["status"] for x in rows], ["invalid_input"]*6)
        self.tools.dispatch("test_input", {"stdin": "s"})
        result = self.verify()
        self.assertEqual([row["status"] for row in result["results"]], ["semantic_match", VERIFIED, VERIFIED])
        self.assertEqual(self.engine.counts["checker_builds"], 1)
        self.assertEqual(self.engine.counts["verification_pairs"], 3)


@unittest.skipUnless(os.getenv("V3_DOCKER_TESTS") == "1", "requires rootful Linux Docker/cgroup v2")
class HelperIsolationTest(unittest.TestCase):
    def test_helper_has_no_host_files_network_or_subprocesses(self):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            marker = Path(tmp) / "private-marker"
            marker.write_text("private to host")
            source = """def generate(seed, count):
    import os, socket, subprocess
    from pathlib import Path
    assert not Path(%r).exists()
    assert not Path('/control').exists()
    for call in (socket.socket, lambda: subprocess.run(['/bin/true']),
                 lambda: os.execv('/bin/true', ['true'])):
        try:
            call()
        except PermissionError:
            continue
        raise RuntimeError('unexpected permission')
    return ['isolated']
""" % str(marker)
            config = configuration(ROOT / "config.json")
            helper = Helper(stack, source, ["generate"], settings=config["sandbox"],
                            files=Artifacts(Path(tmp)), deadline=time.monotonic() + 60)
            self.assertEqual(helper("generate", 1, 1), ["isolated"])

    def test_native_return_type_and_json_cap(self):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            cfg = configuration(ROOT / "config.json")["sandbox"]
            for body, diagnostic in [("return ('x',)", "list of at most"), ("return ['x'] * (count + 1)", "list of at most"),
                                     ("return [chr(0) * 6_000_000]", "reduce count or input size")]:
                fn = Helper(stack, "def generate(seed, count): " + body, ["generate"], settings=cfg,
                            files=Artifacts(Path(tmp)), deadline=time.monotonic() + 60)
                with self.assertRaisesRegex(HelperError, diagnostic):
                    fn("generate", 0, 1)

    def test_large_generator_boundary_through_native_tool(self):
        cfg = configuration(ROOT / "config.json")
        max_input = cfg["sandbox"]["max_input_bytes"]
        cap = GENERATOR_STDOUT_BYTES
        # The final value includes one- and four-byte characters and JSON escapes.
        ending = 'π🙂"\\\n\x00'
        overhead = len(json.dumps(["", "", "", ending], ensure_ascii=False, separators=(",", ":")).encode()) + 1
        padding = cap - 3 * max_input - overhead
        self.assertTrue(0 < padding < max_input)
        source = f"""def generate(seed, count):
    packet = 'a' * {max_input}
    if seed == 2:
        return ['short', packet + 'x', packet]
    return [packet, packet, packet, 'b' * ({padding} + seed) + {ending!r}]
"""
        program = Program(b"import sys\nprint(len(sys.stdin.buffer.read()))\n", "py")
        task = TaskSet("length", b"Print input byte length.", program, {"length-copy": program},
                       {"cpu": {"effective": 2}, "memory": {"effective": 128 * 1024**2}})
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            engine = stack.enter_context(ExperimentEngine(task, cfg, Artifacts(root), Trace("size", root, {}),
                                                          deadline=time.monotonic() + 120))
            tools = ExperimentTools(engine, cfg, engine.deadline)
            stack.enter_context(tools.helpers)

            def batch(seed):
                return tools.dispatch("run_generator", {"python_code": source, "seed": seed, "count": 4})

            result = batch(0)
            self.assertEqual((result["tested"], result["duplicates"], result["returned"]), (2, 2, 4))
            self.assertLess(len(json.dumps(result).encode()), 10000)
            first, second = sorted((root / "observations").glob("*/input.txt"))
            self.assertEqual(first.read_bytes(), b"a" * max_input)
            self.assertEqual(second.read_bytes(), b"b" * padding + ending.encode())
            manifest, = root.glob("helpers/*/manifest.json")
            self.assertEqual(json.loads(manifest.read_bytes())["json_stdout_bytes"], cap)
            self.assertEqual((manifest.parent / "1/stdout").stat().st_size, cap)
            self.assertEqual(batch(0)["status"], "duplicate_generator")
            self.assertIn("reduce count or input size", batch(1)["error"])
            self.assertEqual(len(engine.cases), 2)
            limited = batch(2)
            self.assertEqual((limited["status"], limited["tested"], limited["duplicates"], limited["rejected_inputs"]),
                             ("invalid_request", 1, 1, 1))
            self.assertIn(str(max_input), limited["error"])
