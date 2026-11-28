"""Isolated Docker execution. Only immutable job data crosses a container mount."""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import selectors
import signal
import subprocess
import tempfile
import time
import uuid

from .language import Language


_MIB = 1024 * 1024
_DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
_CLI_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/nonexistent", "LC_ALL": "C"}


class MonitorError(Exception):
    pass


class SandboxUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ProgramBuild:
    directory: Path
    report: dict
    binary: bytes | None


def _cli(args, timeout):
    return subprocess.run(
        [*_DOCKER, *args], capture_output=True, timeout=timeout, env=_CLI_ENV, check=False
    )


def _attach(container, timeout, maximum):
    """Collect a bounded monitor frame; do not use Docker's unbounded log files."""
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        [*_DOCKER, "start", "--attach", container],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_CLI_ENV,
    ) as proc:
        try:
            captured = {"out": bytearray(), "err": bytearray()}
            with selectors.DefaultSelector() as reads:
                reads.register(proc.stdout, selectors.EVENT_READ, "out")
                reads.register(proc.stderr, selectors.EVENT_READ, "err")
                while reads.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise MonitorError("Docker attach deadline expired")
                    for key, _ in reads.select(remaining):
                        block = os.read(key.fileobj.fileno(), 65536)
                        if not block:
                            reads.unregister(key.fileobj)
                            continue
                        captured[key.data].extend(block)
                        cap = maximum if key.data == "out" else 8192
                        if len(captured[key.data]) > cap:
                            raise MonitorError("Docker monitor stream exceeded its bound")
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            return bytes(captured["out"]), bytes(captured["err"])
        finally:
            if proc.poll() is None:
                proc.kill()


def _parse_frame(frame, phase, stream_cap, executable_cap, output_cap=None):
    header, separator, body = frame.partition(b"\n")
    if len(header) > 4096 or not separator:
        raise MonitorError("Missing monitor result frame")
    metadata = json.loads(header)
    if metadata["phase"] != phase:
        raise MonitorError("Unexpected monitor phase")
    lengths = [metadata[key] for key in ("output_bytes", "stderr_bytes", "binary_bytes")]
    maxima = [output_cap if output_cap is not None else stream_cap, stream_cap, executable_cap if phase == "compile" else 0]
    if any(type(n) is not int or not 0 <= n <= m for n, m in zip(lengths, maxima)):
        raise MonitorError("Invalid monitor stream lengths")
    if sum(lengths) != len(body):
        raise MonitorError("Incomplete monitor result frame")
    out_end, err_end = lengths[0], lengths[0] + lengths[1]
    metadata["exit_status"] = None if metadata["exit_status"] == -1 else metadata["exit_status"]
    metadata["signal"] = metadata["signal"] or None
    return metadata, body[:out_end], body[out_end:err_end], body[err_end:]


def _write(directory, name, content, mode=0o444):
    path = Path(directory) / name
    path.write_bytes(content)
    path.chmod(mode)


@contextmanager
def _job_directory(phase):
    # The daemon can traverse the private parent. The unprivileged container
    # sees only its read-only child mount and can traverse the mount root.
    with tempfile.TemporaryDirectory(prefix=f"v2-{phase}-") as private:
        job = Path(private) / "job"
        job.mkdir()
        job.chmod(0o755)
        yield job


def _limit(value, source="local_profile", clause=None):
    return {"value": value, "source": source, "clause": clause}


def _effective(key, fallback, supplied, clause):
    value = supplied.get(key)
    if isinstance(value, bool) or value is not None and (
        not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0
    ):
        raise ValueError(f"Invalid statement {key}")
    if value is not None:
        applied = _limit(value, "statement", supplied.get(clause))
    else:
        applied = _limit(fallback)
    return dict(applied, statement=value, statement_clause=supplied.get(clause), profile_fallback=fallback)


class Sandbox:
    def __init__(self, config):
        self.settings = config["sandbox"]
        self.image = self.settings["image"]
        self.control_timeout = self.settings["docker_timeout_seconds"]
        self._image_id = None
        self.session = None

    def _remove(self, container):
        result = _cli(["rm", "--force", container], self.control_timeout)
        if result.returncode and b"No such container" not in result.stderr:
            raise SandboxUnavailable(f"Could not remove container {container}: {result.stderr[:512]!r}")

    @contextmanager
    def role_session(self, supplied):
        """Restart one owned container with fresh PID namespace and tmpfs on each dispatch."""
        with _job_directory("role") as mount:
            self.session = {"name": "hackathon-v2-" + uuid.uuid4().hex, "mount": mount,
                            "created": False, "limits": self._limits("execute", supplied)}
            try:
                yield self
            finally:
                session, self.session = self.session, None
                if session["created"]:
                    self._remove(session["name"])

    def validator_runtime_id(self):
        """Resolve once, after the caller has opened its run report."""
        if self._image_id is None:
            try:
                inspected = _cli(["image", "inspect", "--format", "{{.Id}}", self.image],
                                 self.control_timeout)
            except (OSError, subprocess.SubprocessError) as exc:
                raise SandboxUnavailable(f"Cannot inspect sandbox image {self.image}: {exc}") from exc
            if inspected.returncode:
                detail = inspected.stderr.decode(errors="replace")[:1024].strip()
                raise SandboxUnavailable(f"Sandbox image {self.image} unavailable: {detail}")
            image_id = inspected.stdout.decode("ascii", errors="replace").strip()
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
                raise SandboxUnavailable(f"Invalid Docker image ID for {self.image}")
            self._image_id = image_id
        return self._image_id

    def _limits(self, phase, supplied=None):
        cfg = self.settings
        if phase == "execute":
            wall = _effective("time_seconds", cfg["time_seconds"], supplied, "time_clause")
            memory = _effective("memory_mib", cfg["memory_mib"], supplied, "memory_clause")
        else:
            wall = _limit(cfg[phase + "_seconds"])
            memory = _limit(cfg[phase + "_memory_mib"])
        return {
            "time_seconds": wall,
            "memory_mib": memory,
            "time_metric": "wall time of monitored child",
            "memory_metric": "Docker cgroup v2, swap disabled, includes monitor",
            "pids": _limit(cfg["pids"]),
            "output_bytes_per_stream": _limit(cfg["output_bytes"]),
            "file_bytes": _limit(cfg["executable_bytes"]),
            "executable_bytes": _limit(cfg["executable_bytes"]),
            "tmpfs_bytes": _limit(math.ceil(memory["value"] * _MIB), "effective_memory_limit"),
            "cpus": _limit(1, "runner"),
            "open_files": _limit(128, "runner"),
            "core_file_bytes": _limit(0, "runner"),
            "docker_timeout_seconds": _limit(self.control_timeout),
        }

    def _phase(self, phase, job, limits, *, language=Language.CPP):
        container = "hackathon-v2-" + uuid.uuid4().hex
        session = self.session if phase in ("execute", "materialize") else None
        if session and session.get("unavailable"):
            return {"phase": phase, "failure": "infrastructure_error", "detail": session["unavailable"]}, None, None, None
        if session:
            container = session["name"]
            if phase == "materialize":
                for key in ("memory_mib", "tmpfs_bytes"):
                    limits[key] = session["limits"][key]
            mount = session["mount"]
            for old in mount.iterdir():
                old.unlink()
            for item in job.iterdir():
                shutil.copy2(item, mount / item.name)
            job = mount
        seconds = limits["time_seconds"]["value"]
        memory = math.ceil(limits["memory_mib"]["value"] * _MIB)
        cap = limits["output_bytes_per_stream"]["value"]
        binary_cap = limits["executable_bytes"]["value"]
        output_cap = self.settings.get("generated_input_bytes", _MIB) if phase == "materialize" else cap
        if phase == "materialize":
            limits.setdefault("generated_input_bytes", _limit(output_cap))
            output_cap = limits["generated_input_bytes"]["value"]
        metadata = {"phase": phase, "container": container, "image": self.image, "limits": limits}
        try:
            image_id = self.validator_runtime_id()
        except SandboxUnavailable as exc:
            metadata.update(failure="infrastructure_error", detail=str(exc))
            return metadata, None, None, None
        metadata["image_id"] = image_id
        command = [
            "create", "--name", container, "--pull=never", "--restart=no", "--network=none",
            "--read-only", "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--ipc=none", "--cgroupns=private", "--log-driver=none", "--cpus=1",
            "--memory", str(memory), "--memory-swap", str(memory),
            "--pids-limit", str(limits["pids"]["value"]), "--ulimit", "core=0:0",
            "--ulimit", "nofile=128:128", "--ulimit", f"fsize={binary_cap}:{binary_cap}",
            "--tmpfs", f"/tmp:rw,nosuid,nodev,noexec,size={memory},mode=1777",
            "--mount", f"type=bind,src={job},dst=/job,readonly,bind-recursive=disabled",
        ]
        monitor_args = [phase, str(seconds), str(cap), str(binary_cap), str(output_cap)]
        if language == Language.PYTHON:
            monitor_args.append(language.value)
        if session:
            _write(job, "args.json", json.dumps(monitor_args).encode())
            command.extend(["--entrypoint", "/usr/bin/python3", image_id, "-IB", "-c",
                            "import json,os; p='/usr/local/bin/monitor'; "
                            "os.execv(p,[p,*json.load(open('/job/args.json'))])"])
        else:
            command.extend([image_id, *monitor_args])
        started = False
        try:
            if not session or not session["created"]:
                if session:
                    session["created"] = True
                created = _cli(command, self.control_timeout)
                if created.returncode:
                    raise MonitorError(created.stderr.decode(errors="replace")[:2048])
            # No retry after this transition, even if the client loses the response.
            started = True
            frame, diagnostics = _attach(container, seconds + self.control_timeout, output_cap + cap + (binary_cap if phase == "compile" else 0) + 4096)
            state_result = _cli(["inspect", "--format", "{{json .State}} {{.HostConfig.Memory}}", container],
                                self.control_timeout)
            if state_result.returncode:
                raise MonitorError("Docker state inspection failed")
            state_json, applied = state_result.stdout.rstrip().rsplit(b" ", 1)
            state = json.loads(state_json)
            metadata["docker_memory_bytes"] = int(applied)
            if metadata["docker_memory_bytes"] != memory:
                raise MonitorError("Docker memory setting differs from the effective limit")
            metadata["docker_state"] = {
                key: state.get(key) for key in (
                    "Status", "ExitCode", "OOMKilled", "Error", "StartedAt", "FinishedAt"
                )
            }
            if state["Status"] == "created":
                started = False
            if not frame:
                message = diagnostics.decode(errors="replace")[:2048] or "Docker monitor returned no frame"
                raise MonitorError(message)
            observed, out, err, binary = _parse_frame(frame, phase, cap, binary_cap, output_cap)
            metadata.update(observed)
            if state["Status"] != "exited" or state["ExitCode"] != 0:
                raise MonitorError("Docker monitor did not exit normally")
            if observed["exec_errno"]:
                metadata["failure"] = "infrastructure_error"
                metadata["detail"] = os.strerror(observed["exec_errno"])
            return metadata, out, err, binary
        except (MonitorError, OSError, ValueError, KeyError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            metadata["failure"] = "interrupted" if started and phase == "execute" else "infrastructure_error"
            metadata["detail"] = str(exc) or type(exc).__name__
            return metadata, None, None, None
        finally:
            try:
                if not session or "failure" in metadata:
                    self._remove(container)
                    if session:
                        session["created"] = False
            except (SandboxUnavailable, OSError, subprocess.SubprocessError) as exc:
                metadata["cleanup_error"] = str(exc)
                if session:
                    session["unavailable"] = str(exc)

    @staticmethod
    def _breach(observed):
        if observed["wall_timeout"]:
            return "time_seconds"
        if observed["oom_kill"]:
            return "memory_mib"
        if observed["output_truncated"] or observed["stderr_truncated"]:
            return "output_bytes_per_stream"
        if observed["pids_exhausted"]:
            return "pids"
        if observed["oversized_binary"]:
            return "executable_bytes"
        if observed["signal"] == signal.SIGXFSZ:
            return "file_bytes"
        return None

    def diagnostic_build(self, source, profile, workdir):
        if profile not in ("gcc_warnings", "gcc_analyzer"):
            raise ValueError("Unknown diagnostic profile")
        with _job_directory(profile) as job:
            _write(job, "main.cpp", source.encode())
            obs, out, err, _ = self._phase(profile, job, self._limits("compile"))
        result = {"status": "ok", "observation": obs, "artifacts": {}}
        self._streams(result, workdir, profile, out, err)
        if "failure" in obs:
            result["status"] = "infrastructure_error"
        elif self._breach(obs):
            result.update(status="diagnostic_limit", breached_limit=self._breach(obs))
        elif obs["exit_status"] != 0:
            result["status"] = "compile_error"
        return result

    def materialize(self, code, workdir, *, remaining_seconds=None, remaining_bytes=None):
        limits = self._limits("validator")
        if remaining_seconds is not None and remaining_seconds < limits["time_seconds"]["value"]:
            limits["time_seconds"] = _limit(remaining_seconds, "batch_budget")
        if remaining_bytes is not None and remaining_bytes < self.settings.get("generated_input_bytes", _MIB):
            limits["generated_input_bytes"] = _limit(remaining_bytes, "batch_budget")
        (workdir / "generator.py").write_bytes(code.encode())
        with _job_directory("materialize") as job:
            _write(job, "generator.py", code.encode())
            observed, out, err, _ = self._phase("materialize", job, limits)
        result = {"status": "ok", "observation": observed, "artifacts": {}}
        self._streams(result, workdir, "generator", out, err)
        if "failure" in observed:
            result["status"] = "infrastructure_error"
        elif self._breach(observed):
            result["status"] = self._breach(observed)
        elif observed["exit_status"] != 0:
            result["status"] = "script_error"
        else:
            try:
                out.decode("utf-8")
            except UnicodeDecodeError:
                result["status"] = "invalid_utf8"
        return result, out if result["status"] == "ok" else None

    def check_validator_syntax(self, code):
        with _job_directory("validator_syntax") as job:
            _write(job, "validator.py", code.encode("utf-8"))
            observed, answer, diagnostics, _ = self._phase("validator_syntax", job, self._limits("validator"))
        result = {"status": "infrastructure_error", "observation": observed}
        if "failure" in observed:
            return result
        if observed["exit_status"] != 0 or self._breach(observed):
            return dict(result, status="compiler_failure", diagnostics=diagnostics.decode("utf-8", errors="replace"))
        try:
            error = json.loads(answer)["syntax_error"]
        except (ValueError, KeyError, TypeError):
            return result
        return dict(result, status="ok" if error is None else "syntax_error", error=error)

    def validate(self, code, input, output):
        return self._validate(code, input, output)

    def validate_input(self, code, input):
        return self._validate(code, input, None)

    def _validate(self, code, input, output):
        phase = "validator_input" if output is None else "validator"
        with _job_directory(phase) as job:
            _write(job, "validator.py", code.encode("utf-8"))
            _write(job, "input", input)
            if output is not None:
                _write(job, "output", output)
            observed, answer, diagnostics, _ = self._phase(phase, job, self._limits("validator"))
        result = {"status": "crash", "rule": None, "observation": observed}
        if "failure" in observed:
            result["status"] = "infrastructure_error"
            return result
        result["diagnostics"] = diagnostics.decode("utf-8", errors="replace")
        if observed["exit_status"] != 0 or self._breach(observed):
            return result
        try:
            value = json.loads(answer)
            if not isinstance(value, dict) or set(value) != {"rule"}:
                return result
            rule = value["rule"]
            if rule is not None and (not isinstance(rule, str) or not rule.strip()):
                return result
            result.update(status="accept" if rule is None else "reject", rule=rule)
        except (ValueError, UnicodeError):
            pass
        return result

    def compile_program(self, source, workdir, *, language=Language.CPP):
        language = Language(language)
        result = {"status": "infrastructure_error", "artifacts": {}, "build_id": uuid.uuid4().hex,
                  "language": language.value, "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                  "binary_sha256": None}
        with _job_directory("compile") as job:
            _write(job, f"main.{language.value}", source.encode("utf-8"))
            compile_obs, out, err, binary = self._phase("compile", job, self._limits("compile"), language=language)
        result["compile"] = compile_obs
        self._streams(result, workdir, "compiler", out, err)
        if "failure" not in compile_obs:
            breach = self._breach(compile_obs)
            if compile_obs["exit_status"] != 0 or breach:
                result.update(status="compile_error", breached_limit=breach)
            elif binary:
                result.update(status="built", binary_sha256=hashlib.sha256(binary).hexdigest())
        pending = workdir / "build.json.tmp"
        pending.write_text(json.dumps(result), encoding="utf-8")
        pending.replace(workdir / "build.json")
        return ProgramBuild(workdir, result, binary if result["status"] == "built" else None)

    @staticmethod
    def _reserve(workdir):
        try:
            with (workdir / "sandbox-dispatched").open("x") as marker:
                marker.write("One job reserved.\n")
                marker.flush()
                os.fsync(marker.fileno())
        except FileExistsError:
            return False
        return True

    def submit(self, source, input, limits, workdir, *, language=Language.CPP):
        """One-shot adapter for independent reference and baseline jobs."""
        workdir = Path(workdir)
        if not self._reserve(workdir):
            return {"status": "interrupted", "execution_count": None, "ordinary_builds": 0,
                    "reason": "job already dispatched"}
        build = self.compile_program(source, workdir, language=language)
        return dict(self._execute(build, input, limits, workdir), ordinary_builds=1)

    def execute_program(self, build, input, limits, workdir):
        if not self._reserve(workdir):
            return {"status": "interrupted", "execution_count": None, "reason": "job already dispatched"}
        return self._execute(build, input, limits, workdir)

    def _execute(self, build, input, limits, workdir):
        result = {**build.report, "execution_count": 0,
                  "artifacts": {name: os.path.relpath(build.directory / path, workdir)
                                for name, path in build.report["artifacts"].items()}}
        if build.binary is None:
            return result
        with _job_directory("execute") as job:
            language = Language(build.report["language"])
            if language == Language.PYTHON:
                _write(job, "program.pyc", build.binary)
            else:
                _write(job, "program", build.binary, 0o555)
            _write(job, "input", input)
            exec_obs, out, err, _ = self._phase("execute", job, self._limits("execute", limits), language=language)
        result["execute"] = exec_obs
        self._streams(result, workdir, "program", out, err)
        if "failure" in exec_obs:
            result.update(status=exec_obs["failure"],
                          execution_count=None if exec_obs["failure"] == "interrupted" else 0)
            return result
        result["execution_count"] = 1
        breach = self._breach(exec_obs)
        if breach:
            origin = exec_obs["limits"][breach]["source"]
            result.update(status="contest_limit" if origin == "statement" else "local_limit",
                          breached_limit=breach)
        else:
            result["status"] = "normal" if exec_obs["exit_status"] == 0 else "runtime_error"
        return result

    @staticmethod
    def _streams(result, workdir, phase, out, err):
        for suffix, data in (("output", out), ("stderr", err)):
            if data is not None:
                name = f"{phase}.{suffix}"
                (workdir / name).write_bytes(data)
                result["artifacts"][name] = name
