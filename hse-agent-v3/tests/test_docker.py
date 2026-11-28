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
    assert not any(Path(p).exists() for p in ["/control", "/proc", "/work/job/previous", "main.cpp"])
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

    def test_cleanup_and_compilation(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.box() as box:
                bad = box.perform("build", "submission", "cpp", b"int main( {")
                self.assertEqual(bad.status, "runtime_error")
                self.assertTrue(bad.stderr)
                raise KeyboardInterrupt()
        self.assertNotEqual(subprocess.run(["docker", "inspect", box.id], capture_output=True).returncode, 0)

    def cli(self, base, *, slow=False):
        from tests.fixtures.semantic_cli import statement

        task = base / "1"
        task.mkdir()
        (task / "statement.md").write_bytes(statement)
        delay = "import time\ntime.sleep(5)\n" if slow else ""
        (task / "1-correct.py").write_text(delay + "print(int(input()))")
        (task / "1-1.cpp").write_text('#include <cstdio>\nint main() { puts("0"); }')
        return [sys.executable, "-I", str(ROOT / "tests/fixtures/semantic_cli.py"),
                "--dataset", ".", "--runs-dir", "runs", "--max-calls", "1"]

    def test_cli_in_fresh_containers(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd = self.cli(Path(tmp))
            reports = []
            for _ in range(2):
                output = subprocess.check_output(cmd, cwd=tmp, text=True, timeout=90)
                report = Path(json.loads(output.splitlines()[0])["report"])
                reports.append(report)
                batch = json.loads(report.read_bytes())
                self.assertEqual((batch["status"], batch["llm_calls"]), ("completed", 1))
                task = report.parent / "tasks/1"
                row = batch["tasks"]["1"]["solutions"]["1-1"]
                self.assertEqual((row["status"], row["failure_type"]), ("verified", "wrong_answer"))
                self.assertEqual((task / row["artifact"]).read_bytes(), b"1")
                verification = task / row["verification"]
                self.assertEqual(json.loads(verification.read_bytes())["observed"], ["wrong_answer"])
                builds = list(task.rglob("environment.json"))
                self.assertEqual(len(builds), 3)
                self.assertEqual(len({json.loads(p.read_bytes())["container_id"] for p in builds}), 3)
                self.assertEqual(len(list(task.glob("build/*/execution.json"))), 2)
                self.assertEqual(len(list(verification.parent.glob("build/*/execution.json"))), 2)
            self.assertNotEqual(*reports)
            self.assertTrue(all(p.exists() for p in reports))

    def test_cli_cancellation_during_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cmd = self.cli(base, slow=True)
            with subprocess.Popen(cmd, cwd=tmp, stdout=subprocess.PIPE, text=True) as proc:
                self.addCleanup(proc.kill)
                deadline = time.monotonic() + 30
                while not list(base.glob("runs/*/tasks/1/contract/001/input.txt")):
                    if proc.poll() is not None or time.monotonic() > deadline:
                        proc.kill()
                        self.fail("CLI never reached contract execution")
                    time.sleep(.01)
                proc.terminate()
                output, _ = proc.communicate(timeout=20)
                self.assertEqual(proc.returncode, 130)
                report = Path(json.loads(output.splitlines()[0])["report"])
            self.assertEqual(json.loads(report.read_bytes())["status"], "cancelled")
            info = json.loads((report.parent / "tasks/1/build/reference/environment.json").read_bytes())
            self.assertNotEqual(subprocess.run(["docker", "inspect", info["container_id"]], capture_output=True).returncode, 0)
