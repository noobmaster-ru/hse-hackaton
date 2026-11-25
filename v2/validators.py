"""Build statement-only validators, exercise labeled fixtures and reuse accepted artifacts."""

from collections import defaultdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from .roles import VALIDATOR_VERSION
from .sandbox import SandboxUnavailable


# The builder can specify this complete structural language by name. Its
# implementation examines syntax only, without converting the token to a value.
INTEGER_PATTERN = "[+-]?[0-9]+"
SINGLE_INTEGER = f'''import re

def validate(stdin: bytes, stdout: bytes):
    token = stdout.strip()
    if re.fullmatch(rb"{INTEGER_PATTERN}", token) is None:
        return "Output must contain exactly one decimal integer."
    return None
'''


class StageFailure(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def save_json(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        try:
            json.dump(value, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            os.unlink(file.name)
            raise
    os.replace(file.name, path)


def fixture_review(kind, iteration, code, fixtures, sandbox, trace):
    observed = []
    for fixture in fixtures:
        started = time.time()
        stdin = fixture["stdin"].encode()
        if kind == "input":
            result = sandbox.validate_input(code, stdin)
        else:
            result = sandbox.validate(code, stdin, fixture["stdout"].encode())
        status = result["status"]
        agrees = status == ("accept" if fixture["expected"] else "reject")
        evidence = {"fixture": fixture, "observed": result, "agrees": agrees}
        trace.event("validator.fixture", {"kind": kind, "iteration": iteration, "fixture": fixture},
                    {"observed": result, "agrees": agrees}, started=started)
        if status == "infrastructure_error":
            raise StageFailure("infrastructure_error", result.get("rule") or "Fixture sandbox unavailable")
        if not agrees:
            observed.append(evidence)
    return observed


def retain_fixtures(kind, iteration, fixtures, retained, conflicts, trace):
    proposed = defaultdict(list)
    for fixture in fixtures:
        key = (fixture["stdin"], fixture.get("stdout"))
        proposed[key].append(fixture)

    for key, labels in proposed.items():
        if len({fixture["expected"] for fixture in labels}) > 1:
            conflicts[key] = labels
            retained.pop(key, None)
            continue
        fixture = labels[0]
        previous = retained.get(key)
        if previous is not None and previous["expected"] != fixture["expected"]:
            trace.event("validator.fixture_relabel", {"kind": kind, "iteration": iteration, "previous": previous},
                        {"replacement": fixture})
        retained[key] = fixture
        conflicts.pop(key, None)


def check_syntax(kind, iteration, code, sandbox, trace, *, automatic_repair=False):
    started = time.time()
    result = sandbox.check_validator_syntax(code)
    trace.event("validator.syntax", {"kind": kind, "iteration": iteration,
                                     "automatic_repair": automatic_repair, "code_sha256": hashlib.sha256(
                                         code.encode("utf-8")).hexdigest()}, result, started=started)
    if result["status"] == "infrastructure_error":
        raise StageFailure("infrastructure_error", "Validator syntax check unavailable; see validator.syntax")
    if result["status"] == "compiler_failure":
        raise StageFailure("validator_failure", "Validator syntax check did not complete; see validator.syntax")
    return result.get("error")


def remove_trailing_brace(code, error):
    if error["message"] != "unmatched '}'" or not error["line"]:
        return None
    lines = re.split(r"(?<=\n)|(?<=\r)(?!\n)", code)
    index = error["line"] - 1
    if 0 <= index < len(lines) and lines[index].strip() == "}" and not "".join(lines[index + 1:]).strip():
        return "".join(lines[:index] + lines[index + 1:])
    return None


def construct(kind, statement, agents, sandbox, budget, trace):
    spec = agents.extract(kind, statement)
    retained, code, feedback = {}, None, None
    conflicts = {}
    reviewer_feedback = None
    scalar = kind == "output" and spec.get("form") == "single_integer"
    for iteration in range(budget + 1):
        started = time.time()
        if reviewer_feedback is None:
            if iteration == 0 and scalar:
                code = SINGLE_INTEGER
                construction = "compile_builder_recipe"
            else:
                code = agents.build(kind, statement, spec, code, feedback, iteration)["code"]
                construction = "builder_python"
            trace.event("validator.construction", {"kind": kind, "iteration": iteration, "spec": spec},
                        {"construction": construction, "code_sha256": hashlib.sha256(code.encode()).hexdigest(),
                         "code": code}, started=started)
            error = check_syntax(kind, iteration, code, sandbox, trace)
            if error is not None:
                repaired = remove_trailing_brace(code, error)
                if repaired is not None and check_syntax(kind, iteration, repaired, sandbox, trace,
                                                         automatic_repair=True) is None:
                    code = repaired
                else:
                    feedback = {"syntax_error": error}
                    continue
        started = time.time()
        review = agents.review(kind, statement, spec, code, iteration, reviewer_feedback)
        label_errors = []
        labeled = []
        for item in review["fixtures"]:
            if scalar:
                token = item["stdout"].encode("utf-8").strip()
                lexical_label = re.fullmatch(INTEGER_PATTERN.encode("ascii"), token) is not None
                if item["expected"] != lexical_label:
                    observation = sandbox.validate(code, item["stdin"].encode(), item["stdout"].encode())
                    error = {"fixture": item, "structural_label": lexical_label, "observed": observation,
                             "rule": "Exactly one optionally signed decimal integer"}
                    trace.event("validator.fixture_label", {"kind": kind, "iteration": iteration}, error)
                    if observation["status"] == "infrastructure_error":
                        raise StageFailure("infrastructure_error", "Fixture sandbox unavailable")
                    label_errors.append(error)
                    continue
            labeled.append(item)
        retain_fixtures(kind, iteration, labeled, retained, conflicts, trace)
        label_feedback = {}
        if label_errors:
            label_feedback["incorrect_fixture_labels"] = label_errors
        if conflicts:
            label_feedback["conflicting_fixture_labels"] = list(conflicts.values())
        reviewer_feedback = label_feedback or None
        mismatches = fixture_review(kind, iteration, code, retained.values(), sandbox, trace)
        feedback = {"findings": review["findings"], "mismatches": mismatches}
        accepted = review["accepted"] and not mismatches and reviewer_feedback is None
        trace.event("validator.evaluation", {"kind": kind, "iteration": iteration},
                    {"accepted": accepted, "retained": len(retained), "label_errors": label_errors,
                     "fixture_conflicts": list(conflicts.values()),
                     **feedback}, started=started)
        if accepted:
            return {"spec": spec, "code": code, "fixtures": list(retained.values()), "iteration": iteration}
    if feedback and "syntax_error" in feedback:
        error = feedback["syntax_error"]
        location = f":{error['line']}" if error["line"] is not None else ""
        raise StageFailure("validator_failure", f"{kind} validator exhausted {budget} repairs: "
                           f"validator.py{location}: SyntaxError: {error['message']}")
    raise StageFailure("validator_failure", f"{kind} validator exhausted {budget} repairs; see validator.evaluation")


def implementation_id():
    root = Path(__file__).resolve().parent.parent
    files = [Path(__file__), root / "v2" / "sandbox.py", *sorted((root / "sandbox").glob("*"))]
    return digest([(path.name, hashlib.sha256(path.read_bytes()).hexdigest())
                   for path in files if path.is_file()])


def accepted_validator(kind, statement, config, agents, sandbox, trace, directory):
    budget = config["repairs"]["validator"]
    try:
        runtime_id = sandbox.validator_runtime_id()
    except SandboxUnavailable as error:
        raise StageFailure("infrastructure_error", str(error)) from error
    abi = "validate_input(bytes) -> str|None/v1" if kind == "input" else "validate(bytes, bytes) -> str|None/v1"
    identity = {"kind": kind, "abi": abi, "statement": statement,
                "runtime_image_id": runtime_id,
                "prompts_schemas": VALIDATOR_VERSION, "implementation": implementation_id(),
                "validator_repairs": budget,
                **{k: config[k] for k in ("provider", "api_type", "tool_calling", "agent_mode",
                                          "model", "prompt_version", "model_settings", "sandbox")}}
    key = digest(identity)
    def build():
        return construct(kind, statement, agents, sandbox, budget, trace)
    if not config["modules"]["validator_cache"]:
        trace.event("validator.cache", {"kind": kind, "lookup_key": key}, {"status": "skipped"})
        return build(), {"status": "skipped", "lookup_key": key}
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / (key + ".json")
    with (directory / (key + ".lock")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reason = "missing"
        if path.is_file():
            try:
                entry = json.loads(path.read_bytes())
                content = entry["accepted"]
                cid = digest([key, content])
                if entry["id"] == cid and entry["lookup_key"] == key:
                    info = {"status": "hit", "lookup_key": key, "artifact_id": cid}
                    trace.event("validator.cache", {"kind": kind}, info)
                    return content, info
                reason = "integrity_mismatch"
            except (ValueError, KeyError, TypeError):
                reason = "unreadable_entry"
        trace.event("validator.cache", {"kind": kind, "lookup_key": key}, {"status": "miss", "reason": reason})
        accepted = build()
        cid = digest([key, accepted])
        save_json(path, {"lookup_key": key, "id": cid, "accepted": accepted})
        info = {"status": "built", "lookup_key": key, "artifact_id": cid, "reason": reason}
        trace.event("validator.cache_store", {"kind": kind}, info)
        return accepted, info
