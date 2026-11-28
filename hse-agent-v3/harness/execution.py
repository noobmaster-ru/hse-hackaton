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


def reference_issue(contract, data, reference):
    if (reference.status != "success" or not reference.metrics.get("executed", True)
            or reference.metrics.get("capture_incomplete")
            or reference.metrics.get("stdout_truncated")):
        return {"status": "inconclusive", "detail": f"incomplete or failed reference: {reference.status}"}
    check = contract.judge(data, reference.stdout, reference.stdout)
    if check["status"] != "match":
        return {**check, "status": "inconclusive", "detail": f"reference/checker conflict: {check['detail']}"}
    return None


def classify(contract, data, reference, submission, *, reference_checked=False):
    if not reference_checked:
        issue = reference_issue(contract, data, reference)
        if issue:
            return issue
    if not submission.metrics.get("executed", True):
        return {"status": "inconclusive", "detail": f"submission did not execute: {submission.status}"}
    if submission.metrics.get("capture_incomplete") or submission.metrics.get("stdout_truncated"):
        return {"status": "inconclusive", "detail": "incomplete submission capture"}
    if submission.status in ("runtime_error", "memory_limit", "time_limit"):
        return {"status": submission.status, "detail": f"submission: {submission.status}"}
    if submission.status != "success":
        return {"status": "inconclusive", "detail": f"submission: {submission.status}"}
    return contract.judge(data, reference.stdout, submission.stdout)
