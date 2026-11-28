"""Linux host side of the Docker worker protocol (local rootful Docker, cgroup v2)."""
import json
import signal
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path


class Failure(Exception):
    def __init__(self, status, detail):
        self.status = status
        super().__init__(detail)


class Deadline(Failure):
    def __init__(self):
        super().__init__("wall_budget", "Logic deadline reached")


def remaining(end):
    left = end - time.monotonic()
    if left <= 0:
        raise Deadline()
    return left


@dataclass
class Execution:
    status: str
    stdout: bytes = b""
    stderr: bytes = b""
    metrics: dict = field(default_factory=dict)


def counters(path):
    return {key: int(value) for key, value in (row.split() for row in path.read_text().splitlines())}


class Docker:
    def __init__(self, settings, limits, deadline):
        self.settings = settings
        self.limits = limits
        self.end = deadline
        self.name = "hse-agent-v3-" + uuid.uuid4().hex
        self.index = 0

    def docker(self, *args):
        timeout = min(60, remaining(self.end))
        return subprocess.run(["docker", *args], capture_output=True, text=True, check=True,
                              timeout=timeout).stdout.strip()

    def wait_file(self, file, until):
        while not file.exists():
            done = file.parent / "done"
            if done.exists():
                raise Failure("sandbox_error", json.loads(done.read_bytes()).get("error", "Unexpected worker state"))
            remaining(self.end)
            if time.monotonic() >= until:
                raise Failure("sandbox_error", "Worker handshake timeout: " + file.name)
            time.sleep(.003)

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hse-v3-")
        self.control = Path(self.tmp.name)
        try:
            size = self.settings["disk_bytes"]
            self.id = self.docker("run", "--pull=never", "-d", "--name", self.name, "--network=none",
                                  "--ipc=none", "--read-only", "--cap-drop=ALL", "--cap-add=SETUID",
                                  "--cap-add=SETGID", "--cap-add=SYS_CHROOT", "--cap-add=CHOWN",
                                  "--cap-add=DAC_OVERRIDE", "--security-opt=no-new-privileges",
                                  "--tmpfs", f"/jail/work:rw,exec,nosuid,nodev,size={size}",
                                  "-v", f"{self.control}:/control:rw", self.settings["image"])
            info, = json.loads(self.docker("inspect", self.id))
            self.pid = info["State"]["Pid"]
            group, = [s[3:] for s in Path(f"/proc/{self.pid}/cgroup").read_text().splitlines()
                      if s.startswith("0::/")]
            self.group = Path("/sys/fs/cgroup") / group.lstrip("/")
            if self.group.name not in (self.id, f"docker-{self.id}.scope"):
                raise ValueError("expected a private Docker cgroup")
            # Toolchain probes fork before init announces readiness. Wait until
            # those children are reaped before enabling subtree controllers.
            self.wait_file(self.control / "versions", time.monotonic() + 10)
            if (self.group / "cgroup.procs").read_text().split() != [str(self.pid)]:
                raise ValueError("unexpected processes in the Docker cgroup")
            manager = self.group / "supervisor"
            manager.mkdir()
            (manager / "cgroup.procs").write_text(str(self.pid))
            (self.group / "cgroup.subtree_control").write_text("+cpu +memory +pids")
            self.metadata = {"container_id": self.id, "image_id": info["Image"],
                             "toolchain": json.loads((self.control / "versions").read_text())}
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        try:
            if hasattr(self, "id"):
                subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, check=True, timeout=15)
            elif hasattr(self, "tmp"):
                # docker run may have created the name before the CLI timed out.
                try:
                    result = subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=15)
                    if result.returncode and b"No such container" not in result.stderr:
                        raise Failure("sandbox_error", result.stderr.decode(errors="replace"))
                except FileNotFoundError:
                    pass
        finally:
            self.tmp.cleanup()

    def perform(self, phase, role, language, data):
        s = self.settings
        build = phase == "build"
        memory = s["build_memory_mib"] * 2**20 if build else self.limits["memory"]["effective"]
        wall = s["build_seconds"] if build else s["wall_timeout_seconds"]
        cpu = s["build_seconds"] if build else self.limits["cpu"]["effective"]
        self.index += 1
        folder = self.control / str(self.index)
        folder.mkdir()
        if build:
            (folder / "source").write_bytes(data)
        (folder / "stdin").write_bytes(b"" if build else data)
        req = {"phase": phase, "role": role, "language": language, "stdout_bytes": s["max_stdout_bytes"],
               "stderr_bytes": s["max_stderr_bytes"], "file_bytes": s["disk_bytes"]}
        group = self.group / ("process-" + str(self.index))
        group.mkdir()
        (group / "memory.max").write_text(str(memory))
        (group / "memory.swap.max").write_text("0")
        (group / "memory.oom.group").write_text("1")
        (group / "pids.max").write_text(str(s["pids_limit"]))
        (folder / "pending").write_text(json.dumps(req))
        (folder / "pending").rename(folder / "request")
        try:
            self.wait_file(folder / "ready", time.monotonic() + 10)
            # Only init and this gated child are in the supervisor leaf.
            children = set((self.group / "supervisor/cgroup.procs").read_text().split()) - {str(self.pid)}
            child, = children
            (group / "cgroup.procs").write_text(child)
            start = time.monotonic()
            (folder / "go").touch()
            cause = None
            while not (folder / "exited").exists():
                if time.monotonic() >= self.end:
                    cause = "wall_budget"
                elif counters(group / "cpu.stat")["usage_usec"] > cpu * 1e6:
                    cause = "time_limit"
                elif (folder / "overflow").exists() or time.monotonic() - start >= wall:
                    cause = "local_limit"
                if cause:
                    break
                time.sleep(.003)
            elapsed = time.monotonic() - start
            # Kill and account for every descendant, including detached children.
            (group / "cgroup.kill").write_text("1")
            cleanup_end = time.monotonic() + 5
            while counters(group / "cgroup.events")["populated"]:
                if time.monotonic() > cleanup_end:
                    raise Failure("sandbox_error", "cgroup did not drain")
                time.sleep(.002)
            (folder / "drained").touch()
            while not (folder / "done").exists():
                if time.monotonic() > cleanup_end:
                    raise Failure("sandbox_error", "worker did not return")
                time.sleep(.002)
            metrics = json.loads((folder / "done").read_text())
            if "error" in metrics:
                raise Failure("sandbox_error", metrics["error"])
            used = counters(group / "cpu.stat")["usage_usec"] / 1e6
            memory_events = counters(group / "memory.events")
            oom = memory_events["oom_kill"]
            peak = int((group / "memory.peak").read_text())
            pids = counters(group / "pids.events")["max"]
            metrics.update(cpu_seconds=used, wall_seconds=elapsed, peak_memory_bytes=peak,
                           memory_limit_bytes=memory, cpu_limit_seconds=cpu, wall_limit_seconds=wall,
                           oom_kills=oom, pids_limit_hits=pids, container_id=self.id)
            startup = (folder / "startup").read_bytes()
            if startup:
                metrics.update(diagnostic=startup.decode(errors="replace"), executed=False)
                status = "sandbox_error"
            elif cause == "wall_budget":
                status = "wall_budget"
            elif (cause == "local_limit" or pids or metrics["work_space_exhausted"]
                  or metrics["stdout_truncated"] or metrics["stderr_truncated"]):
                status = "local_limit"
            elif oom and memory_events["oom"] and memory_events["max"]:
                status = "memory_limit"
            elif used > cpu:
                status = "time_limit"
            elif metrics["signal"] and metrics["signal"] not in (
                signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGFPE,
                signal.SIGILL, signal.SIGTRAP, signal.SIGPIPE
            ):
                status = "unknown"
            elif metrics["exit_code"] != 0:
                status = "runtime_error"
            else:
                status = "success"
            return Execution(status, (folder / "stdout").read_bytes(), (folder / "stderr").read_bytes(), metrics)
        except (OSError, ValueError, Failure, KeyboardInterrupt) as exc:
            # Keep everything the worker captured before a failed handshake.
            outputs = {}
            for name in ("stdout", "stderr"):
                path = folder / name
                outputs[name] = path.read_bytes() if path.exists() else b""
            status = "cancelled" if isinstance(exc, KeyboardInterrupt) else getattr(exc, "status", "sandbox_error")
            return Execution(status, **outputs,
                             metrics={"diagnostic": str(exc), "executed": (folder / "go").exists(),
                                      "capture_incomplete": True, "container_id": self.id})
        finally:
            (group / "cgroup.kill").write_text("1")
            if not counters(group / "cgroup.events")["populated"]:
                group.rmdir()
