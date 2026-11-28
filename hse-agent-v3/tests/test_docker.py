"""Explicit integration suite. Requires a local rootful Linux daemon and writable cgroup v2."""
import json
import os
from pathlib import Path
import subprocess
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

    def test_cli_in_fresh_containers(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = ROOT / "tests/fixtures/max-pair"
            cmd = [str(ROOT / "run.sh"), "--statement", str(base / "statement.md"),
                   "--submission", str(base / "submission.cpp"), "--reference", str(base / "reference.py"),
                   "--config", str(ROOT / "tests/fixtures/fast.json"), "--replay", str(ROOT / "tests/fixtures/replies.json"),
                   "--runs-dir", tmp, "--problem-id", "synthetic", "--submission-id", "17"]
            reports = []
            for _ in range(2):
                output = subprocess.check_output(cmd, cwd=tmp, text=True)
                report = Path(json.loads(output)["report"])
                reports.append(report)
                result = json.loads(report.read_bytes())
                self.assertEqual((result["status"], result["llm_calls"], result["attempts"]), ("verified", 4, 4))
                self.assertEqual((report.parent / "final_counterexample.in").read_bytes(), b"1 2\n")
                envs = [json.loads(path.read_bytes())["container_id"] for path in report.parent.rglob("environment.json")]
                self.assertEqual(len(set(envs)), 2)
                self.assertEqual(len(list(report.parent.glob("*/**/build/*/execution.json"))), 4)
            self.assertNotEqual(*reports)
            self.assertTrue(all(p.exists() for p in reports))

    def test_cli_cancellation_during_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "statement.md").write_text("Time limit: 1 s")
            (base / "reference.py").write_text("import time; time.sleep(5)")
            (base / "submission.py").write_text("print(1)")
            runs = base / "runs"
            with subprocess.Popen([str(ROOT / "run.sh"), "--problem", tmp, "--runs-dir", str(runs),
                                   "--replay", str(ROOT / "tests/fixtures/replies.json")],
                                  stdout=subprocess.PIPE, text=True) as proc:
                deadline = time.monotonic() + 20
                while not list(runs.glob("*/generators/logic/attempts/*/input.txt")):
                    if proc.poll() is not None or time.monotonic() > deadline:
                        proc.kill()
                        self.fail("CLI never reached the execution")
                    time.sleep(.01)
                proc.terminate()
                output, _ = proc.communicate(timeout=15)
                self.assertEqual(proc.returncode, 130)
                report = Path(json.loads(output)["report"])
            self.assertEqual(json.loads(report.read_bytes())["status"], "cancelled")
            info = json.loads((report.parent / "generators/logic/build/environment.json").read_bytes())
            self.assertNotEqual(subprocess.run(["docker", "inspect", info["container_id"]], capture_output=True).returncode, 0)
