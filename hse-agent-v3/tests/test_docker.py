"""Explicit integration suite. Requires a local rootful Linux daemon and writable cgroup v2."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from harness.runtime.sandbox import Docker
from harness.runtime.config import ROOT, configuration


@unittest.skipUnless(os.getenv("V3_DOCKER_TESTS") == "1", "enable Linux integration with V3_DOCKER_TESTS=1")
class Linux(unittest.TestCase):
    def box(self):
        settings = configuration(ROOT / "tests/fixtures/fast.json")["sandbox"]
        settings.update(max_stdout_bytes=1024, wall_timeout_seconds=1)
        return Docker(settings, {"cpu": {"effective": .18}, "memory": {"effective": 48 * 2**20}},
                      time.monotonic() + 40)

    def test_resources_and_isolation(self):
        probe = b'''import os, socket, sys, time
from pathlib import Path
cmd = input()
if cmd == "cpu":
    pid = os.fork()
    if pid == 0:
        while True: pass
    os.waitpid(pid, 0)
elif cmd == "wall": time.sleep(2)
elif cmd == "memory": blob = bytearray(96 * 1024**2)
elif cmd == "signal": os.kill(os.getpid(), 9)
elif cmd == "overflow": print("x"*2048)
else:
    assert not any(Path(p).exists() for p in ["/control", "/proc", "/work/job/previous", "solution.cpp"])
    assert not any("KEY" in k for k in os.environ)
    Path("previous").touch()
    try: socket.socket()
    except PermissionError: pass
    else: raise AssertionError("socket was permitted")
    sys.stdout.buffer.write(b"\\xff\\r\\n")
'''
        with self.box() as box:
            self.assertEqual(box.perform("build", "reference", "cpp", b"int main(){}").status, "success")
            self.assertEqual(box.perform("build", "submission", "py", probe).status, "success")
            for cmd, status in (("cpu", "time_limit"), ("wall", "local_limit"), ("memory", "memory_limit"),
                                ("signal", "unknown"), ("overflow", "local_limit"), ("clean", "success"),
                                ("clean", "success")):
                with self.subTest(cmd=cmd):
                    result = box.perform("run", "submission", "py", cmd.encode() + b"\n")
                    self.assertEqual(result.status, status, (result.stderr, result.metrics))
                    if cmd == "memory":
                        self.assertGreater(result.metrics["oom_kills"], 0)
                    if cmd == "cpu":
                        self.assertGreater(result.metrics["cpu_seconds"], .18)
                    if cmd == "clean":
                        self.assertEqual(result.stdout, b"\xff\r\n")
                    if cmd == "overflow":
                        self.assertEqual(len(result.stdout), 1024)
                        self.assertTrue(result.metrics["stdout_truncated"])

    def test_organizer_command_lines_and_python_script(self):
        probe = b'''import os, sys
from pathlib import Path
assert sys.version_info[:3] == (3, 12, 3)
assert os.environ["LANG"] == "C.UTF-8" and os.environ["PYTHONINTMAXSTRDIGITS"] == "0"
assert not sys.flags.isolated and sys.dont_write_bytecode and sys.get_int_max_str_digits() == 0
assert __name__ == "__main__" and __spec__ is None
assert sys.argv == ["solution.py"] and Path(__file__).name == "solution.py"
assert Path(__file__).read_bytes().startswith(b"import os")
if input() == "exception":
    raise ValueError("contestant exception")
print(len(str(int(input()))))
'''
        cpp = b'''#ifdef ONLINE_JUDGE
#error unexpected contest macro
#endif
#if __cplusplus != 201703L || !defined(__STRICT_ANSI__)
#error wrong standard
#endif
int main() {}
'''
        with self.box() as box:
            self.assertEqual(box.metadata["toolchain"]["python3"], "Python 3.12.3")
            for role in ("reference", "submission"):
                with self.subTest(role=role):
                    build = box.perform("build", role, "py", probe)
                    self.assertEqual(build.status, "success", build.stderr)
                    result = box.perform("run", role, "py", b"digits\n" + b"1" * 5000 + b"\n")
                    self.assertEqual((result.status, result.stdout), ("success", b"5000\n"), result.stderr)
                    self.assertEqual(result.metrics["args"], ["/usr/bin/python3", "-B", "solution.py"])
                    self.assertGreater(result.metrics["cpu_seconds"], 0)
                    self.assertGreater(result.metrics["peak_memory_bytes"], 0)
                    error = box.perform("run", role, "py", b"exception\n")
                    self.assertEqual(error.status, "runtime_error")
                    self.assertIn(b"ValueError: contestant exception", error.stderr)
                    build = box.perform("build", role, "cpp", cpp)
                    self.assertEqual(build.status, "success", build.stderr)
                    self.assertEqual(build.metrics["args"], ["/usr/bin/g++", "-std=c++17", "-O2",
                                     "-pipe", "-fmax-errors=3", "solution.cpp", "-o", "program"])
                    self.assertEqual(box.perform("run", role, "cpp", b"").status, "success")

    def test_cleanup_and_compilation(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.box() as box:
                bad = box.perform("build", "submission", "cpp", b"int main( {")
                self.assertEqual(bad.status, "runtime_error")
                self.assertTrue(bad.stderr)
                raise KeyboardInterrupt()
        self.assertNotEqual(subprocess.run(["docker", "inspect", box.id], capture_output=True).returncode, 0)

    def cli(self, base, *, slow=False):
        from tests.fixtures.semantic_cli import STATEMENT

        task = base / "dataset" / "letters"
        task.mkdir(parents=True)
        (task / "statement.md").write_bytes(STATEMENT)
        delay = "import time\ntime.sleep(5)\n" if slow else ""
        (task / "letters-correct.py").write_text(delay + "print(input().count('x'))\n")
        (task / "letters-consistent.py").write_text("print(format(sum(c == 'x' for c in input()), '+d'))\n")
        (task / "letters-variant.cpp").write_text(
            '#include <iostream>\n#include <string>\nint main() { std::string s; std::cin >> s; '
            "std::cout << (s.find('x') != std::string::npos) << std::endl; }\n")
        return [sys.executable, "-I", str(ROOT / "tests/fixtures/semantic_cli.py"),
                "--dataset", "dataset", "--runs-dir", "runs", "--llm", "hse-coder-next",
                "--max-calls", "5", "--config", str(ROOT / "tests/fixtures/fast.json")]

    def test_cli_in_fresh_containers_and_independent_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cmd = self.cli(base)
            reports = []
            for _ in range(2):
                output = subprocess.check_output(cmd, cwd=tmp, text=True, timeout=180)
                report = Path(json.loads(output.splitlines()[0])["report"])
                reports.append(report)
                batch = json.loads(report.read_bytes())
                self.assertEqual((batch["status"], batch["planned_pairs"], batch["llm_calls"]),
                                 ("inconclusive", 2, 5))
                item = batch["tasks"]["letters"]
                self.assertEqual((item["unique_inputs"], item["reference_executions"], item["submission_executions"]), (2, 2, 4))
                self.assertEqual((item["raw_candidate_pairs"], item["locally_verified_pairs"]), (2, 1))
                self.assertEqual(item["solutions"]["letters-consistent"]["status"], "inconclusive")
                row = item["solutions"]["letters-variant"]
                self.assertEqual((row["evidence_status"], row["failure_type"]),
                                 ("locally_verified_under_generated_check", "wrong_answer"))
                task = report.parent / "tasks/letters"
                self.assertEqual((task / row["artifact"]).read_bytes(), b"xx\n")
                verification = task / row["verification"]
                self.assertEqual(json.loads(verification.read_bytes())["observed"], ["wrong_answer"])
                builds = list(task.glob("build/*/environment.json")) + [verification.parent / "build/environment.json"]
                self.assertEqual(len({json.loads(p.read_bytes())["container_id"] for p in builds}), 4)
                self.assertEqual(len(list(verification.parent.glob("build/*/execution.json"))), 2)
                first = json.loads((task / "agent/calls/001/request.json").read_bytes())
                self.assertEqual({tool["function"]["name"] for tool in first["tools"]}, {"test_input", "run_generator", "verify_candidates"})
            self.assertNotEqual(*reports)
            self.assertTrue(all(p.exists() for p in reports))

            audit = [sys.executable, "-I", str(ROOT / "acceptance/recheck_harness.py"), "--run", str(reports[0].parent),
                     "--dataset", "dataset", "--out", "audit"]
            subprocess.run(audit, check=True, cwd=base, timeout=150)
            result = json.loads((base / "audit/result.json").read_bytes())
            self.assertEqual((result["status"], result["model_calls"]), ("reproduced", 0))
            self.assertEqual(result["tasks"]["letters"]["letters-variant"]["observed"], ["wrong_answer"])

    def test_cli_cancellation_during_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cmd = self.cli(base, slow=True)
            with subprocess.Popen(cmd, cwd=tmp, stdout=subprocess.PIPE, text=True) as proc:
                self.addCleanup(proc.kill)
                deadline = time.monotonic() + 30
                while not list(base.glob("runs/*/tasks/letters/build/reference/execution.json")):
                    if proc.poll() is not None or time.monotonic() > deadline:
                        proc.kill()
                        self.fail("CLI never reached reference execution")
                    time.sleep(.01)
                proc.terminate()
                output, _ = proc.communicate(timeout=20)
                self.assertEqual(proc.returncode, 130)
                report = Path(json.loads(output.splitlines()[0])["report"])
            self.assertEqual(json.loads(report.read_bytes())["status"], "cancelled")
            info = json.loads((report.parent / "tasks/letters/build/reference/environment.json").read_bytes())
            self.assertNotEqual(subprocess.run(["docker", "inspect", info["container_id"]], capture_output=True).returncode, 0)
