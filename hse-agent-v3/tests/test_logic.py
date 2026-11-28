import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_v3.logic import Example
from agent_v3.observations import Artifacts, compare, parse_input
from harness.runtime.openrouter import ProviderError, Reply
from agent_v3.pipeline import run, verify
from harness.runtime.sandbox import Execution
from agent_v3.task import ROOT, Task, configuration, limit
from harness.runtime.trace import Trace


class Parsing(unittest.TestCase):
    def test_exact(self):
        for raw in ('', '\r\n', 'é', '雪', '{x}["]\\', ' 1 \n'):
            text = 'answer\n```json\n' + json.dumps({"input": raw}) + '\n```\nend.'
            self.assertEqual(parse_input(text, len(raw.encode())), raw.encode())
        with self.assertRaises(ValueError):
            parse_input('{"input":"é"}', 1)

    def test_reject(self):
        valid = '{"input":""}'
        for text in ('[]', '[' + valid + ']', '{"a":' + valid, valid + valid,
                     '{"input":"1","input":"2"}', '{"input":"x","reason":1}', '{"input":false}',
                     '{"input":"\\ud800"}', '"{}"', '{}', '{"input":"'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_input(text, 100)

    def test_limits(self):
        for text in ('Лимиты первого этапа: 0,5 секунды CPU, 256 МиБ памяти.',
                     '**Ограничение времени:** 0,5 с\n**Ограничение памяти:** 256 МБ',
                     'Time limit: 500 ms\nTime limit: 0.5 seconds\nMemory limit: 256 MB'):
            self.assertEqual(limit(text, 'cpu', 1)['effective'], .5)
            self.assertEqual(limit(text, 'memory', 512)['effective'], 268435456)
        for text in ('Time limit: 1 s\nTime limit: 500 ms', 'За 2 минуты'):
            self.assertEqual(limit(text, 'cpu', 2)['source'], 'default')
        self.assertEqual(limit('Размер входа 1 Мб', 'memory', 9)['source'], 'default')

    def test_classification(self):
        ref = Execution("success", b"\xff", b"1")
        for sub, verdict in ((Execution("success", b"\xff", b"2"), "match"),
                             (Execution("success", b"\xff\n"), "output_mismatch"),
                             (Execution("success", metrics={"stdout_truncated": True}), "local_limit")):
            self.assertEqual(compare(ref, sub), verdict)
        for status in ("time_limit", "memory_limit", "runtime_error", "unknown", "local_limit", "sandbox_error"):
            self.assertEqual(compare(ref, Execution(status)), status)
        self.assertEqual(compare(Execution("runtime_error"), ref), "reference_failure")


class Provider:
    name = "offline-test"

    def __init__(self, rows):
        self.rows = iter(rows)
        self.requests = []

    def complete(self, request):
        self.requests.append(request["messages"][1]["content"])
        value = next(self.rows)
        if isinstance(value, Exception):
            raise value
        text = value if isinstance(value, str) else json.dumps({"input": value.decode()})
        return Reply(text, {}, envelope={"text": text})


class Harness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = configuration(ROOT / "tests/fixtures/fast.json")
        self.files = Artifacts(self.root)
        self.trace = Trace("test", self.root, self.cfg)
        self.task = Task("p", "s", b"task\r\n", {"reference": b"a\r\n", "submission": b"b\n"},
                         {"reference": "cpp", "submission": "py"}, {})
        self.boxes = []
        self.behavior = lambda idx, role, data: Execution("success", data)
        self.factory = self.box

    def box(self, *_):
        calls = []
        idx = len(self.boxes)
        self.boxes.append(calls)
        harness = self

        class Box:
            metadata = {"container_id": str(idx)}

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def perform(self, phase, role, lang, data):
                calls.append((phase, role, data))
                if phase == "build":
                    return Execution("success")
                return harness.behavior(idx, role, data)
        return Box()

    def pipeline(self, rows):
        self.provider = Provider(rows)
        return run(self.task, self.cfg, self.files, self.trace, self.provider, self.factory)

    def test_six_calls(self):
        def behavior(idx, role, data):
            if role == 'reference' and data == b'fail':
                return Execution('runtime_error', stderr=b'diagnostic', metrics={"exit_code": 1})
            return Execution("success", data if role == "reference" or data == b"one" else b"other")
        self.behavior = behavior
        result = self.pipeline([b'one', b'one', '{}', ProviderError('busy', http_status=429, retry_after='0'), b'fail', b''])
        self.assertEqual((result['llm_calls'], result['attempts'], result['status']), (6, 3, "verified"))
        self.assertEqual(result['token_usage']['total_tokens']['unknown_calls'], 6)
        self.assertEqual((self.root / "final_counterexample.in").read_bytes(), b'')
        prompt = self.provider.requests[-1]
        self.assertIn("task\r\n", prompt)
        self.assertIn("a\r\n", prompt)
        history = json.loads(prompt.split("Previous observations (JSON)\n")[1])
        self.assertEqual(history[-1]["reference"]["stderr"]["text"], "diagnostic")
        self.assertEqual([len(box) for box in self.boxes], [8, 4])
        self.assertEqual(json.loads((self.root / 'generators/logic/llm_calls/005/metadata.json').read_bytes())["retry_of"], 4)

    def test_infrastructure_retry_same_bytes(self):
        executions = []
        def behavior(idx, role, data):
            executions.append(data)
            return Execution("sandbox_error" if len(executions) == 1 else "success",
                             b"" if role == "reference" else data)
        self.behavior = behavior
        result = self.pipeline([b'x', b'x'])
        self.assertEqual((result["llm_calls"], result["attempts"], result["status"]), (2, 1, "verified"))

    def test_fourth(self):
        self.behavior = lambda i, r, d: Execution("success", b'X' if r == 'submission' and d == b'4\n' else d)
        result = self.pipeline([b'1', b'2', b'3', b'4\n'])
        self.assertEqual([len(b) for b in self.boxes], [10, 4])
        self.assertEqual(result["verification_executions"]["submission_executions"], 1)
        self.assertEqual((self.root / "final_counterexample.in").read_bytes(), b'4\n')
        for box in self.boxes:
            self.assertEqual([d for phase,r,d in box if phase == "run" and r == "reference"],
                             [d for phase,r,d in box if phase == "run" and r == "submission"])

    def test_attempt_budget(self):
        self.assertEqual(self.pipeline([b'1', b'2', b'3', b' 3', b'3 '])['stop_reason'], 'attempt_budget')
        self.assertEqual(len(self.boxes), 1)

    def test_duplicate_ceiling(self):
        result = self.pipeline([b'x'] * 15)
        self.assertEqual((result['stop_reason'], result['duplicate_inputs']), ('llm_call_budget', 14))
        self.assertEqual(len(self.boxes[0]), 4)

    def test_provider_unavailable(self):
        result = self.pipeline([ProviderError("offline")] * 3)
        self.assertEqual((result["status"], result["stop_reason"], result["llm_calls"]), ("error", "provider_error", 3))

    def test_deadline_retry_after(self):
        now = [0.]
        def advance(delay):
            now[0] += delay
        with patch("time.monotonic", side_effect=lambda: now[0]), patch("time.sleep", side_effect=advance):
            result = self.pipeline([ProviderError("busy", http_status=429, retry_after="1000")])
        self.assertEqual((result["stop_reason"], result["llm_calls"], now[0]), ("wall_budget", 1, 600))

    def test_recheck_changes(self):
        self.cfg["verification"]["repetitions"] = 2
        repeats = iter(["runtime_error", "success"])
        def behavior(idx, role, data):
            return Execution("success" if role == "reference" else "runtime_error" if not idx else next(repeats))
        self.behavior = behavior
        result = self.pipeline([b'x'])
        self.assertEqual((result["status"], result["verified_examples"]), ("unverified", []))
        self.assertFalse((self.root / "final_counterexample.in").exists())

    def test_class_change(self):
        self.behavior = lambda i,r,d: Execution("success" if r == "reference" else "runtime_error" if i else "time_limit")
        self.assertEqual(self.pipeline([b'x'])["verified_examples"], [])

    def test_verification_disabled(self):
        self.cfg["verification"]["enabled"] = False
        self.behavior = lambda i,r,d: Execution("success", r.encode())
        self.assertEqual(self.pipeline([b'x'])["status"], "unverified")
        self.assertEqual(len(self.boxes), 1)

    def test_order(self):
        self.behavior = lambda i,r,d: Execution("success", r.encode())
        items = [Example("first", 1, "output_mismatch", b"x"), Example("second", 2, "output_mismatch", b"y")]
        verified, counts = verify(self.task, items, self.cfg, self.files, self.trace, self.factory)
        self.assertEqual(verified, items)
        self.assertEqual((self.root / "final_counterexample.in").read_bytes(), b"x")

class Preparation(unittest.TestCase):
    def test_directory_and_explicit_ids(self):
        from argparse import Namespace
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            stmt = folder / "statement.md"
            stmt.write_bytes(b"Memory limit: 128 MiB\r\n")
            sub, ref = folder / "submission.py", folder / "reference.cpp"
            sub.write_bytes(b"print(1)\r\n")
            ref.write_bytes(b"int main(){}")
            cfg = configuration(ROOT / "config.json")["sandbox"]
            args = Namespace(problem=folder, statement=None, submission=None, reference=None,
                             problem_id=None, submission_id=None)
            task = Task.load(args, cfg)
            self.assertEqual((task.statement, task.sources["submission"]), (stmt.read_bytes(), sub.read_bytes()))
            self.assertEqual((task.problem_id, task.submission_id), (folder.name, "submission"))
            self.assertEqual(task.limits["cpu"]["source"], "default")
            self.assertEqual(task.limits["memory"]["effective"], 128*2**20)
            args.statement = stmt
            with self.assertRaises(ValueError):
                Task.load(args, cfg)
            args.problem, args.submission, args.reference = None, sub, ref
            self.assertEqual(Task.load(args, cfg).languages, {"reference": "cpp", "submission": "py"})
            args.problem, args.submission, args.statement, args.reference = folder, None, None, None
            (folder / "submission.cpp").touch()
            with self.assertRaises(ValueError):
                Task.load(args, cfg)
            (folder / "submission.cpp").unlink()
            sub.rename(folder / "submission.rs")
            with self.assertRaises(ValueError):
                Task.load(args, cfg)
