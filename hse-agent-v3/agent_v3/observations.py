import json

from .storage import atomic_bytes

from .trace import sanitize, environment_secrets

FINDINGS = {"runtime_error", "memory_limit", "time_limit", "output_mismatch"}


def parse_input(text, maximum):
    def fields(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("repeated JSON key")
        return obj
    if not isinstance(text, str):
        raise ValueError("missing text")
    # Decode the outermost structured value; never rescan inside a failed one.
    start = next((i for i, char in enumerate(text) if char in "{["), None)
    if start is None:
        raise ValueError("missing JSON object")
    obj, end = json.JSONDecoder(object_pairs_hook=fields).raw_decode(text, start)
    if any(char in "{}[]" for char in text[end:]) or any(char in "}]" for char in text[:start]):
        raise ValueError("ambiguous structured response")
    if not isinstance(obj, dict) or set(obj) != {"input"} or not isinstance(obj["input"], str):
        raise ValueError("expected one string field named input")
    data = obj["input"].encode("utf-8")
    if len(data) > maximum:
        raise ValueError("stdin exceeds byte limit")
    return data


def compare(reference, submission):
    statuses = {reference.status, submission.status}
    for status in ("cancelled", "sandbox_error", "compilation_error", "wall_budget"):
        if status in statuses:
            return status
    if reference.status in ("local_limit", "unknown"):
        return reference.status
    if reference.status != "success":
        return "reference_failure"
    if reference.metrics.get("stdout_truncated") or submission.metrics.get("stdout_truncated"):
        return "local_limit"
    if submission.status != "success":
        return submission.status
    return "match" if reference.stdout == submission.stdout else "output_mismatch"


class Artifacts:
    def __init__(self, root):
        self.root = root

    def bytes(self, path, data):
        atomic_bytes(self.root / path, data)

    def json(self, path, obj):
        self.bytes(path, (json.dumps(sanitize(obj, environment_secrets()), ensure_ascii=True, indent=2,
                                     allow_nan=False) + "\n").encode())

    def preview(self, path, data, cap, truncated=False):
        return {"text": data[:cap].decode("utf-8", "replace"), "captured_bytes": len(data),
                "truncated": truncated or len(data) > cap, "artifact": str(path)}
