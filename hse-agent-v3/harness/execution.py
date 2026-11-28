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
    return result


def prepare(box, role, program, files, destination):
    result = perform(box, "build", role, program, program.source, files, destination)
    if result.status == "cancelled":
        raise KeyboardInterrupt
    if result.status != "success":
        status = "compilation_error" if result.status == "runtime_error" else result.status
        raise Failure(status, f"{role} build: {status}; see {destination}/execution.json")


def usable(result):
    return (result.metrics.get("executed", True)
            and not any(result.metrics.get(key) for key in
                        ("capture_incomplete", "stdout_truncated", "stderr_truncated")))


def classify(reference, submission):
    """Only compare complete observations. Record resource failures with kernel evidence."""
    if reference.status != "success" or not usable(reference) or not usable(submission):
        return "inconclusive", None
    metrics = submission.metrics
    if submission.status == "success":
        if reference.stdout == submission.stdout:
            return "observed_match", None
        return "candidate_output_difference", "wrong_answer"
    if submission.status == "time_limit":
        measured = metrics.get("cpu_seconds", 0) > metrics.get("cpu_limit_seconds", float("inf"))
    elif submission.status == "memory_limit":
        measured = metrics.get("oom_kills", 0) > 0
    elif submission.status == "runtime_error":
        # A normal nonzero process exit can be an algorithmic error (e.g. a
        # Python exception). A fatal native signal has no such attribution.
        measured = metrics.get("signal") is None and (metrics.get("exit_code") or 0) > 0
    else:
        measured = False
    if measured:
        return "candidate_runtime_failure", submission.status
    return "inconclusive", None
