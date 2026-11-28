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

from harness.generated import ExperimentTools, HELPER_STDOUT_BYTES, Helper, HelperError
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
        self.candidates = {"c1": {"failure_type": "wrong_answer"}}
        self.counts = Counter()
        self.complete = False
        self.observed = []

    def summary(self, status="ok", **fields):
        return {"status": status, "open_targets": ["variant-1"], **fields}

    def test_inputs(self, values, *, detailed=False):
        self.observed.extend(values)
        return self.summary(tested=len(values), detailed=detailed)

    def verify_candidate(self, cid, checker, *, checker_source):
        return {"valid": checker("validate_input", "word"), "same": checker("compare_outputs", "word", "1", "1")}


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
        value = {"generate": self.result, "validate_input": True, "compare_outputs": "match"}[entry]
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
                         ["test_input", "run_generator", "verify_candidate"])
        for tool in self.tools.tools:
            schema = tool["function"]["parameters"]
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(set(schema["properties"]), set(schema["required"]))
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
        self.assertEqual(self.generate()["tested"], 0)
        self.tools.call_origin = {"call_id": 3, "tool_call_id": "gen"}
        self.box.result = ["x\r\n"]
        self.assertEqual(self.generate()["tested"], 1)
        path = self.root / self.engine.call_origin["generator_manifest"]
        data = json.loads(path.read_bytes())
        self.assertEqual(data["sha256"], sha256(GENERATOR.encode()).hexdigest())
        self.assertEqual(data["parameters"], {"seed": 4, "count": 2})
        self.assertEqual(data["origin"], self.tools.call_origin)
        self.assertEqual((path.parent / "source.py").read_bytes(), GENERATOR.encode())
        self.assertEqual(json.loads((path.parent / "1/stdout").read_bytes()), self.engine.observed)
        self.assertEqual((path.parent / "1/stderr").read_bytes(), b"helper stderr")
        self.assertEqual(self.box.messages[-1], ("generate", [4, 2]))
        self.assertEqual(self.engine.counts["helper_executions"], 6)

    def test_truncated_json_and_incomplete_capture_are_not_results(self):
        self.box.overrides["generate"] = Execution("local_limit", b'["', metrics={"stdout_truncated": True})
        self.assertIn("reduce count or size", self.generate()["error"])
        self.box.overrides["generate"] = Execution("success", b'["ok"]', metrics={"capture_incomplete": True})
        self.assertIn("error", self.generate())
        self.box.overrides["generate"] = Execution("success", b'not json')
        self.assertIn("invalid JSON", self.generate()["error"])
        self.assertEqual(self.engine.observed, [])

    def test_checker_interface_and_one_isolated_program_per_call(self):
        for cid, src, message in (("lost", CHECKER, "Unknown candidate_id"),
                                  ("c1", "def validate_input(stdin): return True", "compare_outputs"),
                                  ("c1", GENERATOR, "validate_input")):
            ret = self.tools.dispatch("verify_candidate", {"candidate_id": cid, "python_code": src})
            self.assertIn(message, ret["error"])
        self.assertFalse(self.box.messages)
        ok = self.tools.dispatch("verify_candidate", {"candidate_id": "c1", "python_code": CHECKER})
        self.assertEqual(ok, {"valid": True, "same": "match"})
        self.assertEqual(len(list(self.root.glob("helpers/*/build/execution.json"))), 1)
        self.assertEqual(len(self.box.messages), 2)
        for entry, value in (("validate_input", 1), ("compare_outputs", {"status": "match"})):
            with self.subTest(entry=entry):
                self.box.overrides[entry] = Execution("success", json.dumps(value).encode())
                result = self.tools.dispatch("verify_candidate", {"candidate_id": "c1", "python_code": CHECKER})
                self.assertIn(entry + " must return", result["error"])
                self.box.overrides.clear()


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
                                     (f"return ['x' * {HELPER_STDOUT_BYTES}]", "reduce count or input size")]:
                fn = Helper(stack, "def generate(seed, count): " + body, ["generate"], settings=cfg,
                            files=Artifacts(Path(tmp)), deadline=time.monotonic() + 60)
                with self.assertRaisesRegex(HelperError, diagnostic):
                    fn("generate", 0, 1)
