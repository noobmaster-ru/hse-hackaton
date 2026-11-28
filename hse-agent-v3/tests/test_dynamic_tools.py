"""Dynamic qualification, session registries, and restricted helper execution."""
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from harness.contracts import ValidationInconclusive
from harness.dataset import Program, TaskSet
from harness.engine import ExperimentEngine
from harness.generated import ExperimentTools, GeneratedContract, Helper, HelperError
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import ROOT, configuration
from harness.runtime.sandbox import Docker, Execution
from harness.runtime.trace import Trace
from tests.test_harness_engine import MemoryBox


# A mock sandbox recognizes only these exact fixture sources and returns scripted results.
CHECK = """def contract(mode, stdin, ref, out):
    if mode == 'valid': return stdin.isalpha()
    expected = sorted(stdin)
    ok = sorted(out.strip()) == expected
    return {'status': 'match' if ok else 'wrong_answer', 'detail': 'letter counts'}
"""
GEN = """def generate(seed, count, scale):
    return ['a' * scale for i in range(count)]
"""
EMPTY = """def generate(seed, count, scale):
    return []
"""
UNCERTAIN = """def contract(mode, stdin, ref, out):
    return {'status': 'inconclusive', 'detail': 'missing rule'}
"""
CONTROLS = [{"stdin": "ab", "valid": "ab", "invalid": "a", "alternative": "ba"},
            {"stdin": "def", "valid": "edf", "invalid": "", "alternative": "fed"}]


class DynamicToolsTest(unittest.TestCase):
    def session(self, *, bad_reference=False):
        root = Path(self.enter_temp())
        files = Artifacts(root)
        cfg = configuration(ROOT / "config.json")
        contract = GeneratedContract()
        self.boxes = []
        def behavior(box, source, data):
            if source == "letters":
                return Execution("success", b"\xff" if bad_reference else data)
            args = json.loads(data)
            if repr(CHECK) in source:
                mode, stdin, ref, out = args
                if mode == "valid":
                    value = stdin.isalpha()
                else:
                    value = {"status": "match" if sorted(stdin) == sorted(out.strip()) else "wrong_answer",
                             "detail": "letter counts"}
            elif repr(UNCERTAIN) in source:
                value = {"status": "inconclusive", "detail": "missing rule"}
            elif repr(GEN) in source:
                seed, count, scale = args
                value = ["a" * scale] * count
            elif repr(EMPTY) in source:
                value = []
            else:
                return Execution("runtime_error", stderr=b"unknown fixture")
            return Execution("success", json.dumps(value).encode())
        def factory(*args):
            box = MemoryBox(len(self.boxes), behavior)
            self.boxes.append(box)
            return box
        program = Program(b"letters", "py")
        task = TaskSet("letters", b"Permute the input letters.", program, {"x": program}, {})
        engine = ExperimentEngine(task, cfg, files, Trace("qualify", root, cfg), contract=contract, factory=factory)
        self.addCleanup(engine.__exit__, None, None, None)
        result = ExperimentTools(engine, cfg, contract, float("inf"), factory)
        self.addCleanup(result.helpers.close)
        return result

    def enter_temp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return temp.name

    def test_correctable_checker_and_frozen_manifest(self):
        tools = self.session()
        register = lambda source: tools.dispatch("register_contract", {"source": source, "controls": CONTROLS})
        tools.call_origin = {"call_id": 1, "tool_call_id": "first"}
        self.assertEqual(register(UNCERTAIN)["version"], "v001")
        failed = tools.dispatch("check_contract", {})
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["controls"][0]["diagnostic"], "missing rule")
        self.assertIn("error", tools.dispatch("run_family", {"family": "explicit", "inputs": ["z"]}))
        tools.call_origin = {"call_id": 3, "tool_call_id": "repair"}
        self.assertEqual(register(CHECK)["version"], "v002")
        verdict = tools.dispatch("check_contract", {})
        self.assertTrue(verdict["ok"])
        self.assertEqual(verdict["controls"][0]["alternative"]["status"], "match")
        self.assertEqual(tools.stage, "SHARED")
        self.assertIn("error", register(UNCERTAIN))
        root = tools.files.root
        manifest = json.loads((root / "contract/frozen.json").read_bytes())
        self.assertEqual(manifest["origin"]["tool_call_id"], "repair")
        for field, key in (("source", "sha256"), ("controls", "controls_sha256"),
                           ("qualification", "qualification_sha256")):
            self.assertEqual(sha256((root / manifest[field]).read_bytes()).hexdigest(), manifest[key])
        self.assertEqual((root / manifest["source"]).read_bytes(), CHECK.encode())
        first = json.loads((root / "contract/versions/v001/qualification.json").read_bytes())
        self.assertFalse(first["ok"])

    def test_session_registry_and_dispatch(self):
        tools = self.session()
        tools.dispatch("register_contract", {"source": CHECK, "controls": CONTROLS})
        tools.dispatch("check_contract", {})
        create = {"source": GEN, "seed": 0, "count": 1}
        for name, args in (("read_submission", {"target": "x"}), ("generate_family", dict(create, target="x")),
                           ("generate_family", dict(create, count=True)), ("screen_families", {})):
            self.assertIn("error", tools.dispatch(name, args))
        tools.call_origin = {"call_id": 7, "tool_call_id": "family"}
        first = tools.dispatch("generate_family", create)
        family = first["generator_id"]
        self.assertEqual(first["tested"], 1)
        self.assertEqual(tools.stage, "TARGET")
        second = tools.dispatch("run_family", {"family": family, "count": 1, "scale": 3, "target": "x"})
        self.assertEqual(second["example"]["input_preview"], "aaa")
        self.assertEqual(tools.dispatch("screen_families", {"count_per_family": 1})["families"][0]["duplicates"], 1)
        record = json.loads((tools.files.root / "generators" / family / "manifest.json").read_bytes())
        self.assertEqual(record["origin"]["tool_call_id"], "family")
        new = self.session()
        self.assertEqual(new.stage, "PREPARE")
        self.assertFalse(new.dynamic.registered)
        self.assertEqual(new.dynamic.generators, {})
        new.dispatch("register_contract", {"source": CHECK, "controls": CONTROLS})
        new.dispatch("check_contract", {})
        self.assertIn("error", new.dispatch("run_family", {"family": family}))
        self.assertIn("error", new.dispatch("screen_families", {"families": [family]}))

    def test_uncertain_validation_and_malformed_output(self):
        contract = GeneratedContract()
        contract.invoke = lambda *args: False
        with self.assertRaises(ValueError) as caught:
            contract.validate(b"x")
        self.assertNotIsInstance(caught.exception, ValidationInconclusive)
        for value in (None, 1, {"status": "inconclusive", "detail": "outside supported domain"}):
            contract.invoke = lambda *args: value
            with self.assertRaises(ValidationInconclusive):
                contract.validate(b"x")
        def failed(*args):
            raise HelperError("local_limit")
        contract.invoke = failed
        with self.assertRaisesRegex(ValidationInconclusive, "local_limit"):
            contract.validate(b"x")
        self.assertEqual(contract.judge(b"x", b"x", b"y")["status"], "inconclusive")
        contract.invoke = lambda *args: {"status": "wrong_answer", "detail": "uncertain", "ambiguity": True}
        self.assertEqual(contract.judge(b"x", b"x", b"y"),
                         {"status": "inconclusive", "detail": "uncertain", "ambiguity": True})
        contract.invoke = lambda *args: {"status": "wrong_answer", "detail": "ignored"}
        self.assertEqual(contract.judge(b"x", b"\xff", b"y")["status"], "inconclusive")
        tools = self.session(bad_reference=True)
        tools.dispatch("register_contract", {"source": CHECK, "controls": CONTROLS})
        self.assertFalse(tools.dispatch("check_contract", {})["ok"])
        self.assertFalse(tools.frozen)
        self.assertFalse(tools.engine.cases)

    def test_broken_and_empty_generators_leave_shared_stage_open(self):
        tools = self.session()
        tools.dispatch("register_contract", {"source": CHECK, "controls": CONTROLS})
        tools.dispatch("check_contract", {})
        for source in (EMPTY, "def generate(seed, count, scale): raise ValueError()"):
            result = tools.dispatch("generate_family", {"source": source, "seed": 0, "count": 2})
            self.assertTrue("error" in result or result["tested"] == 0)
            self.assertEqual(tools.stage, "SHARED")
            self.assertEqual(tools.engine.solutions["x"]["status"], "open")
            self.assertFalse(tools.engine.cases)


@unittest.skipUnless(os.getenv("V3_DOCKER_TESTS") == "1", "requires rootful Linux Docker/cgroup v2")
class HelperIsolationTest(unittest.TestCase):
    def test_helper_has_no_host_files_network_or_subprocesses(self):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            marker = Path(tmp) / "private-marker"
            marker.write_text("private to host")
            source = """def generate(seed, count, scale):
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
            helper = Helper(stack, config["sandbox"], Artifacts(Path(tmp)), time.monotonic() + 60,
                            source, "generate", Docker)
            self.assertEqual(helper(1, 1, 1), ["isolated"])
