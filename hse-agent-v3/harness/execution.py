"""Capture sandbox build and run observations with their exact stream bytes."""
import subprocess
from pathlib import Path

from harness.runtime.sandbox import Execution, Failure


def perform(box, phase, role, program, data, files, destination):
    try:
        result = box.perform(phase, role, program.language, data)
    except (OSError, ValueError, Failure, subprocess.SubprocessError) as exc:
        result = Execution(getattr(exc, "status", "sandbox_error"),
                           metrics={"executed": False, "diagnostic": str(exc)})
    base = Path(destination)
    if result.metrics.get("executed", True):
        files.bytes(base / "stdout.txt", result.stdout)
        files.bytes(base / "stderr.txt", result.stderr)
    files.json(base / "execution.json", {"phase": phase, "role": role, "status": result.status,
                                        "container_id": box.metadata["container_id"], **result.metrics})
    if result.status == "cancelled":
        raise KeyboardInterrupt
    return result


def prepare(box, role, program, files, destination):
    result = perform(box, "build", role, program, program.source, files, destination)
    if result.status != "success":
        status = "compilation_error" if result.status == "runtime_error" else result.status
        raise Failure(status, f"{role} build: {status}; see {destination}/execution.json")


def classify(contract, data, reference, submission):
    for role, result in (("reference", reference), ("submission", submission)):
        if result.metrics.get("capture_incomplete") or result.metrics.get("stdout_truncated"):
            return {"status": "inconclusive", "detail": f"incomplete {role} capture"}
        if role == "reference" and result.status != "success":
            return {"status": "inconclusive", "detail": f"reference: {result.status}"}
        if result.status in ("runtime_error", "memory_limit", "time_limit"):
            return {"status": result.status, "detail": f"{role}: {result.status}"}
        if result.status != "success":
            return {"status": "inconclusive", "detail": f"{role}: {result.status}"}
    return contract.judge(data, reference.stdout, submission.stdout)
