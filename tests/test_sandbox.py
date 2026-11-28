"""Live Docker regression tests. Run explicitly with V2_DOCKER_TESTS=1."""

import os
from pathlib import Path
import signal
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

from v2.sandbox import Sandbox, SandboxUnavailable
from v2.validator_checks import INTEGER_INPUT_GUARD


class SandboxIdentityTests(unittest.TestCase):
    def test_resolves_once_and_uses_control_timeout(self):
        runner = Sandbox({"sandbox": {"image": "v2:test", "docker_timeout_seconds": 60}})
        image_id = "sha256:" + "a" * 64
        with patch("v2.sandbox._cli", return_value=CompletedProcess([], 0, image_id.encode(), b"")) as cli:
            self.assertEqual(runner.validator_runtime_id(), image_id)
            self.assertEqual(runner.validator_runtime_id(), image_id)
        cli.assert_called_once_with(["image", "inspect", "--format", "{{.Id}}", "v2:test"], 60)

    def test_missing_image_detected_only_when_needed(self):
        with patch("v2.sandbox._cli", return_value=CompletedProcess([], 1, b"", b"No such image")) as cli:
            runner = Sandbox({"sandbox": {"image": "v2:missing", "docker_timeout_seconds": 60}})
            cli.assert_not_called()
            with self.assertRaisesRegex(SandboxUnavailable, "No such image"):
                runner.validator_runtime_id()


@unittest.skipUnless(os.environ.get("V2_DOCKER_TESTS") == "1", "requires built v2 sandbox image")
class DockerSandboxTests(unittest.TestCase):
    def setUp(self):
        self.profile = {"sandbox": {
            "image": os.environ.get("V2_TEST_IMAGE", "hackathon-v2-sandbox:2"), "compile_seconds": 30,
            "compile_memory_mib": 768, "time_seconds": 2, "memory_mib": 128,
            "validator_seconds": 3, "validator_memory_mib": 64,
            "docker_timeout_seconds": 60,
            "pids": 32, "output_bytes": 2048, "executable_bytes": 8 * 1024 * 1024,
        }}
        self.runner = Sandbox(self.profile)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run_dir = Path(self.temp.name)

    def submit(self, code, input=b"", limits=None):
        return self.runner.submit(code, input, limits or {}, self.run_dir)

    def test_validator_distinguishes_accept_reject_and_crash(self):
        code = "def validate(input, output):\n return None if output == input else 'mismatch'\n"
        with patch.object(self.runner, "_phase", wraps=self.runner._phase) as phases:
            self.assertEqual(self.runner.validate(code, b"a\n", b"a\n")["status"], "accept")
            refused = self.runner.validate(code, b"a", b"a\n")
            self.assertEqual((refused["status"], refused["rule"]), ("reject", "mismatch"))
            self.assertEqual(self.runner.validate("raise ValueError()", b"", b"")["status"], "crash")
        self.assertEqual([call.args[0] for call in phases.call_args_list], ["validator"] * 3)

    def test_input_validator_gets_one_argument_and_no_output_fixture(self):
        code = ("from pathlib import Path\n"
                "def validate_input(input):\n"
                "    if Path('/job/output').exists():\n"
                "        raise RuntimeError('unexpected output fixture')\n"
                "    return None if input == b'a\\r\\n' else 'mismatch'\n")
        accepted = self.runner.validate_input(code, b"a\r\n")
        refused = self.runner.validate_input(code, b"a")
        old_abi = self.runner.validate_input("def validate(input, output): return None\n", b"a")
        self.assertEqual((accepted["status"], accepted["observation"]["phase"]), ("accept", "validator_input"))
        self.assertEqual((refused["status"], refused["rule"]), ("reject", "mismatch"))
        self.assertEqual(old_abi["status"], "crash")

    def test_ascii_numeric_input_in_the_real_validator_runtime(self):
        fields = ("def validate_input(input):\n"
                  "    fields = input.decode().split()\n"
                  "    return None if len(fields) == 2 and all(int(x) >= 0 for x in fields) else 'two numbers'\n")
        code = fields + INTEGER_INPUT_GUARD
        cases = [(b"0" + sep + b"+12 \r\n", "accept")
                 for sep in (b" ", b"\t", b"\n", b"\r\n", b"\v", b"\f")]
        cases += [(text.encode(), "reject") for text in
                  ("0\u00a012", "0\u202f12", "0\u200312", "٠ 1", "1_0 12", "0", "0 1 2")]
        for data, expected in cases:
            with self.subTest(data=data):
                self.assertEqual(self.runner.validate_input(code, data)["status"], expected)
        payload = "  text\u00a0文字\r\n\tend  ".encode()
        line_sensitive = f"def validate_input(input): return None if input == {payload!r} else 'layout'"
        self.assertEqual(self.runner.validate_input(line_sensitive, payload)["status"], "accept")
        self.assertEqual(self.runner.validate_input(line_sensitive, payload.strip())["status"], "reject")

    def test_validator_syntax_uses_the_runtime_without_executing_code(self):
        accepted = self.runner.check_validator_syntax("raise RuntimeError('must not execute')\n")
        failed = self.runner.check_validator_syntax("x = 1\r\n}\r\n")
        self.assertEqual(accepted["status"], "ok", accepted)
        self.assertEqual(failed["status"], "syntax_error", failed)
        self.assertEqual(failed["error"], {"line": 2, "column": 1, "message": "unmatched '}'", "source": "}"})
        self.assertEqual(failed["observation"]["image_id"], self.runner.validator_runtime_id())

    def test_distinct_exact_streams_and_at_most_once(self):
        source = '#include <cstdio>\nint main(){int c;while((c=getchar())!=EOF)putchar(c);fputs("debug",stderr);}'
        with patch.object(self.runner, "_phase", wraps=self.runner._phase) as phases:
            result = self.submit(source, b"  7\r\n\x00")
            second = self.submit(source)
        self.assertEqual([call.args[0] for call in phases.call_args_list], ["compile", "execute"])
        self.assertEqual(result["status"], "normal", result)
        self.assertEqual(result["execution_count"], 1)
        self.assertEqual(result["compile"]["image_id"], self.runner.validator_runtime_id())
        self.assertEqual(result["execute"]["image_id"], result["compile"]["image_id"])
        self.assertEqual((self.run_dir / "program.output").read_bytes(), b"  7\r\n\x00")
        self.assertEqual((self.run_dir / "program.stderr").read_bytes(), b"debug")
        self.assertEqual((self.run_dir / "compiler.stderr").read_bytes(), b"")
        self.assertEqual(second["status"], "interrupted")
        self.assertIsNone(second["execution_count"])
        self.assertEqual((self.run_dir / "program.output").read_bytes(), b"  7\r\n\x00")

    def test_python_compiles_once_and_runs_with_standard_library(self):
        code = ("import sys\nfrom collections import deque\n"
                "sys.stdout.buffer.write(deque([sys.stdin.buffer.read()]).pop())\n")
        build = self.runner.compile_program(code, self.run_dir, language="py")
        self.assertEqual(build.report["status"], "built", build.report)
        for i, data in enumerate((b"first\r\n", b"second\x00")):
            attempt = self.run_dir / str(i)
            attempt.mkdir()
            result = self.runner.execute_program(build, data, {}, attempt)
            self.assertEqual(result["status"], "normal", result)
            self.assertEqual((attempt / "program.output").read_bytes(), data)
            self.assertEqual(result["execute"]["image_id"], result["compile"]["image_id"])

    def test_python_syntax_error_starts_zero_executions(self):
        result = self.runner.submit("if :", b"", {}, self.run_dir, language="py")
        self.assertEqual((result["status"], result["execution_count"]), ("compile_error", 0))
        self.assertIn(b"SyntaxError", (self.run_dir / "compiler.stderr").read_bytes())

    def test_diagnostic_profiles_on_real_gcc(self):
        from v2.generation import PROFILES, selected_diagnostics
        for source, expected in [("int f(int n){if(n==2)return 1;else if(n==2)return 2;return 3;}", 1),
                                 ("int f(int n){return n;}", 0), ("int f(}", None)]:
            raw = {}
            for profile in PROFILES:
                result = self.runner.diagnostic_build(source, profile, self.run_dir)
                self.assertEqual(result["status"], "compile_error" if expected is None else "ok", result)
                raw[profile] = (self.run_dir / result["artifacts"][profile + ".stderr"]).read_bytes()
            self.assertEqual(len(selected_diagnostics(raw)), expected or 0)
            if expected:
                self.assertEqual(selected_diagnostics(raw)[0]["profiles"], list(PROFILES))

    def test_generator_seed_deadline_and_invalid_stream(self):
        self.runner.settings["validator_seconds"] = 0.3
        seeded = "import random\nrandom.seed(19)\nprint(random.randint(0, 1000000))\n"
        observations = [self.runner.materialize(seeded, self.run_dir) for _ in range(2)]
        self.assertEqual([r["status"] for r, _ in observations], ["ok", "ok"])
        self.assertEqual(observations[0][1], observations[1][1])
        timeout, data = self.runner.materialize("while True: pass", self.run_dir)
        self.assertEqual((timeout["status"], data), ("time_seconds", None))
        obs = observations[0][0]["observation"]
        with patch.object(self.runner, "_phase", return_value=(obs, bytes([255]), b"", b"")):
            failed, data = self.runner.materialize("print(1)", self.run_dir)
        self.assertEqual((failed["status"], data), ("invalid_utf8", None))

    def test_compile_failure(self):
        result = self.submit("int main({}")
        self.assertEqual((result["status"], result["execution_count"]), ("compile_error", 0), result)
        self.assertIn(b"error:", (self.run_dir / "compiler.stderr").read_bytes())
        self.assertFalse((self.run_dir / "program.output").exists())

    def test_exit_status_is_not_a_signal(self):
        result = self.submit("int main(){ return 137; }")
        self.assertEqual(result["status"], "runtime_error", result)
        self.assertEqual(result["execute"]["exit_status"], 137)
        self.assertIsNone(result["execute"]["signal"])

    def test_signal_is_preserved(self):
        result = self.submit("#include <cstdlib>\nint main(){std::abort();}")
        self.assertEqual(result["status"], "runtime_error", result)
        self.assertEqual(result["execute"]["signal"], signal.SIGABRT)
        self.assertIsNone(result["execute"]["exit_status"])

    def test_statement_memory_breach_has_kernel_evidence(self):
        source = (
            "#include <cstdlib>\nint main(){auto data = static_cast<volatile char*>(malloc(64<<20));"
            "if(!data) return 1; for(int i=0;i<(64<<20);i+=4096) data[i]=1;}"
        )
        result = self.submit(source, limits={"memory_mib": 32, "memory_clause": "32 MiB"})
        self.assertEqual(result["status"], "contest_limit", result)
        self.assertEqual(result["breached_limit"], "memory_mib")
        self.assertTrue(result["execute"]["oom_kill"])
        self.assertEqual(result["execute"]["limits"]["memory_mib"]["source"], "statement")

    def test_wall_limit_source_and_local_output_cap(self):
        result = self.submit("int main(){ for(;;){} }", limits={
            "time_seconds": 0.2, "time_clause": "Time limit: 0.2 seconds."
        })
        self.assertEqual(result["status"], "contest_limit", result)
        self.assertEqual(result["breached_limit"], "time_seconds")
        self.assertEqual(result["execute"]["limits"]["time_seconds"]["source"], "statement")
        new_dir = self.run_dir / "larger"
        new_dir.mkdir()
        result = self.runner.submit(
            '#include <cstdio>\nint main(){ for(int i=0;i<20000;i++) putchar(65); }',
            b"", {"time_seconds": 4, "time_clause": "Time limit: 4 seconds."}, new_dir
        )
        self.assertEqual(result["status"], "local_limit", result)
        self.assertEqual(result["breached_limit"], "output_bytes_per_stream")
        self.assertEqual(result["execute"]["limits"]["time_seconds"]["value"], 4)
        self.assertEqual((new_dir / "program.output").stat().st_size, 2048)

    def test_runtime_user_and_secret_boundary(self):
        code = (
            "#include <cstdlib>\n#include <unistd.h>\n#include <cstdio>\n"
            'int main(){printf("%u %u %d %d %d", getuid(),getgid(),'
            'getenv("OPENROUTER_API_KEY")==nullptr, access("/var/run/docker.sock",F_OK),'
            'access("/job/main.cpp",F_OK));}'
        )
        result = self.submit(code)
        self.assertEqual(result["status"], "normal", result)
        self.assertEqual((self.run_dir / "program.output").read_bytes(), b"65534 65534 1 -1 -1")


if __name__ == "__main__":
    unittest.main()
