"""Capture sandbox build and run observations with their exact stream bytes."""
from hashlib import sha256
from itertools import zip_longest
import re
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
    streams = {name: {"captured_bytes": len(raw), "sha256": sha256(raw).hexdigest()}
               for name, raw in (("stdout", result.stdout), ("stderr", result.stderr))}
    files.json(base / "execution.json", {"phase": phase, "role": role, "status": result.status,
                                        "container_id": box.metadata["container_id"], "streams": streams, **result.metrics})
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


TOKEN = re.compile(rb"\S+")


def compare_stdout(reference, actual, mode):
    if reference == actual:
        return "observed_match", None
    # Walk tokens without materializing millions of small records on the host.
    # In lines mode, preserve leading/internal LF records (including CRLF).
    # Whitespace after the final token is immaterial in both modes.
    prev_ref = prev_sub = 0
    same_rows = True
    for left, right in zip_longest(TOKEN.finditer(reference), TOKEN.finditer(actual)):
        if left is None or right is None or left.group() != right.group():
            return "candidate_output_difference", "wrong_answer"
        if mode == "lines" and same_rows:
            same_rows = (reference.count(b"\n", prev_ref, left.start())
                         == actual.count(b"\n", prev_sub, right.start()))
            prev_ref, prev_sub = left.end(), right.end()
    if not same_rows:
        return "candidate_layout_difference", "wrong_answer"
    return "observed_match", None


def classify(reference, submission, output_comparison="tokens"):
    """Only compare complete observations. Record resource failures with kernel evidence."""
    if reference.status != "success" or not usable(reference) or not usable(submission):
        return "inconclusive", None
    metrics = submission.metrics
    if submission.status == "success":
        return compare_stdout(reference.stdout, submission.stdout, output_comparison)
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
