"""Shared preparation, capture and comparison for both phases."""
from contextlib import contextmanager
from pathlib import Path
import subprocess

from .observations import compare
from harness.runtime.sandbox import Docker, Execution, Failure
from .task import ROLES


class Session:
    def __init__(self, task, config, files, trace, base, counts, factory=Docker):
        self.task, self.config = task, config
        self.files, self.trace = files, trace
        self.base, self.counts, self.factory = Path(base), counts, factory

    @contextmanager
    def open(self, deadline):
        try:
            with self.factory(self.config["sandbox"], self.task.limits, deadline) as box:
                self.box = box
                self.files.json(self.base / "build/environment.json", box.metadata)
                self.trace.event("sandbox_started", {"phase": str(self.base)}, box.metadata)
                for role in ROLES:
                    result = self.execute("build", role, self.task.sources[role], self.base / "build" / role)
                    if result.status == "cancelled":
                        raise KeyboardInterrupt()
                    if result.status != "success":
                        status = "compilation_error" if result.status == "runtime_error" else result.status
                        raise Failure(status, f"{role} preparation: {result.status}")
                self.trace.event("programs_prepared", {"phase": str(self.base)}, box.metadata)
                yield self
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            # Artifact errors must never be mistaken for contestant failures.
            if isinstance(exc, OSError) and exc.errno in (28, 30, 122):
                raise
            raise Failure("sandbox_error", getattr(exc, "stderr", None) or str(exc)) from exc

    def execute(self, phase, role, data, directory):
        try:
            result = self.box.perform(phase, role, self.task.languages[role], data)
        except (Failure, OSError, ValueError, subprocess.SubprocessError) as exc:
            result = Execution(getattr(exc, "status", "sandbox_error"), metrics={"diagnostic": str(exc),
                                                                                 "executed": False})
        if phase == "run" and result.metrics.get("executed", True):
            self.counts[role + "_executions"] += 1
        for name in ("stdout", "stderr"):
            if result.metrics.get("executed", True):
                self.files.bytes(directory / (name + ".txt"), getattr(result, name))
        self.files.json(directory / "execution.json", {"status": result.status, **result.metrics,
                                                      "execution_id": str(directory), "role": role})
        return result

    def pair(self, data, directory, context, parent_id=None):
        self.files.bytes(directory / "input.txt", data)
        fields = dict(context, execution_id=str(directory))
        event = self.trace.event("attempt_started", fields, {}, parent_id=parent_id)
        history = self.config["history"]
        observation = {"input": self.files.preview(directory / "input.txt", data, history["max_input_preview_bytes"])}
        outputs = []
        for role in ROLES:
            result = self.execute("run", role, data, directory / role)
            outputs.append(result)
            entry = {"status": result.status, **result.metrics}
            for key in ("stdout", "stderr"):
                if result.metrics.get("executed", True):
                    entry[key] = self.files.preview(directory / role / (key + ".txt"), getattr(result, key),
                                                    history[f"max_{key}_preview_bytes"], entry.get(key + "_truncated"))
            observation[role] = entry
            self.trace.event("execution_completed", {**fields, "role": role}, entry, parent_id=event)
            if result.status in ("wall_budget", "cancelled"):
                break
        verdict = compare(*outputs) if len(outputs) == 2 else outputs[-1].status
        observation.update(**fields, comparison=verdict)
        self.files.json(directory / "comparison.json", observation)
        self.trace.event("attempt_completed", fields, {"comparison": verdict}, parent_id=event)
        if verdict == "cancelled":
            raise KeyboardInterrupt()
        return observation
