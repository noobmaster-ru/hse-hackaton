"""Build structural validators, run independent checks and reuse accepted artifacts."""

import base64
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
from . import validator_checks as checks


# The builder can specify this complete structural language by name. Its
# implementation examines syntax only, without converting the token to a value.
SINGLE_INTEGER = f'''import re

def validate(stdin: bytes, stdout: bytes):
    token = stdout.strip()
    if re.fullmatch(rb"{checks.INTEGER_PATTERN}", token) is None:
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


def recorded_stream(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return {"encoding": "base64", "data": base64.b64encode(data).decode("ascii")}


def run_checks(kind, iteration, code, samples, sample_source, scalar, sandbox, trace):
    fixtures, mismatches = [], []
    for category, number, stdin, stdout, expected in checks.execution_cases(kind, samples, scalar):
        fixture = {"category": category, "number": number, "expected": expected,
                   "source": sample_source if category == "official_sample" else checks.CHECKS_VERSION,
                   "stdin": recorded_stream(stdin)}
        started = time.time()
        if stdout is None:
            result = sandbox.validate_input(code, stdin)
        else:
            fixture["stdout"] = recorded_stream(stdout)
            probe = code + checks.OUTPUT_ABI_PROBE if category == "output_abi" else code
            result = sandbox.validate(probe, stdin, stdout)
        status = result["status"]
        agrees = status in ("accept", "reject") if expected is None else status == (
            "accept" if expected else "reject")
        trace.event("validator.fixture", {"kind": kind, "iteration": iteration, "fixture": fixture},
                    {"observed": result, "agrees": agrees}, started=started)
        if status == "infrastructure_error":
            raise StageFailure("infrastructure_error", result.get("rule") or "Validator sandbox unavailable")
        fixtures.append({**fixture, "observed": status})
        if not agrees:
            # Full evidence lives in the trace. Limit the repair prompt to the current failures.
            mismatches.append({"category": category, "number": number, "expected": expected,
                               "observed": status, "stdin_excerpt": stdin[:256].decode("utf-8", errors="backslashreplace"),
                               **({"stdout_excerpt": stdout[:256].decode("utf-8", errors="backslashreplace")} if stdout is not None else {}),
                               "rule": (result.get("rule") or result.get("diagnostics") or "")[:512]})
    return fixtures, mismatches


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


def construct(kind, statement, agents, sandbox, budget, trace, samples, sample_source, *, review_enabled=True):
    spec = agents.extract(kind, statement)
    source, feedback = None, None
    numeric = kind == "input" and checks.integer_input_policy(statement)
    conflicting_input = checks.integer_sample_conflict(samples) if numeric else None
    if conflicting_input is not None:
        numeric = False
    for iteration in range(budget + 1):
        scalar = kind == "output" and spec.get("form") == "single_integer"
        started = time.time()
        if iteration == 0 and scalar:
            source = SINGLE_INTEGER
            construction = "compile_builder_recipe"
        else:
            source = agents.build(kind, statement, spec, source, feedback, iteration)["code"]
            construction = "builder_python"
        suffix = checks.INTEGER_INPUT_GUARD if numeric else ""
        code = source + suffix
        trace.event("validator.construction", {"kind": kind, "iteration": iteration, "spec": spec},
                    {"construction": construction, "code_sha256": hashlib.sha256(code.encode()).hexdigest(),
                     "code": code, "integer_input_guard": numeric}, started=started)
        error = check_syntax(kind, iteration, code, sandbox, trace)
        if error is not None:
            repaired = remove_trailing_brace(source, error)
            if repaired is None:
                feedback = {"syntax_error": error}
                continue
            source = repaired
            code = source + suffix
            error = check_syntax(kind, iteration, code, sandbox, trace, automatic_repair=True)
            if error is not None:
                feedback = {"syntax_error": error}
                continue

        started = time.time()
        fixtures, mismatches = run_checks(kind, iteration, code, samples, sample_source, scalar, sandbox, trace)
        summary = {"policy": checks.CHECKS_VERSION, "official_samples": "executed" if samples else "not_available",
                   "sample_source": sample_source, "official_count": len(samples),
                   "executed": len(fixtures), "failed": len(mismatches), "integer_input_guard": numeric}
        if conflicting_input is not None:
            summary["integer_policy_conflict_sample"] = conflicting_input
        if mismatches:
            feedback = {"mismatches": mismatches}
            # An official answer outside the scalar grammar disproves the extracted form.
            if scalar and any(re.fullmatch(checks.INTEGER_PATTERN.encode(), stdout.strip()) is None
                              for _, stdout in samples):
                spec = {**spec, "form": "custom"}
                feedback["form_correction"] = "An official output is not a single decimal integer."
        elif review_enabled:
            review = agents.review(kind, statement, spec, code, iteration)
            feedback = {"findings": review["findings"]}
            if scalar and review["findings"]:
                clause = checks.alternative_output_clause(statement)
                if clause is not None:
                    spec = {**spec, "form": "custom"}
                    feedback["form_correction"] = {"source": "statement_output", "clause": clause}
        else:
            feedback = {}
        summary["review_enabled"] = review_enabled
        accepted = not mismatches and not feedback.get("findings")
        trace.event("validator.evaluation", {"kind": kind, "iteration": iteration},
                    {"accepted": accepted, "checks": summary, **feedback}, started=started)
        if accepted:
            return {"spec": spec, "code": code, "fixtures": fixtures, "checks": summary, "iteration": iteration}
    if feedback and "syntax_error" in feedback:
        error = feedback["syntax_error"]
        location = f":{error['line']}" if error["line"] is not None else ""
        raise StageFailure("validator_failure", f"{kind} validator exhausted {budget} repairs: "
                           f"validator.py{location}: SyntaxError: {error['message']}")
    raise StageFailure("validator_failure", f"{kind} validator exhausted {budget} repairs; see validator.evaluation")


def implementation_id():
    root = Path(__file__).resolve().parent.parent
    files = [Path(__file__), Path(checks.__file__), root / "v2" / "sandbox.py", *sorted((root / "sandbox").glob("*"))]
    return digest([(path.name, hashlib.sha256(path.read_bytes()).hexdigest())
                   for path in files if path.is_file()])


def accepted_validator(kind, statement, config, agents, sandbox, trace, directory, *, official_samples=(),
                       review_enabled=True):
    """official_samples may contain only published, statement-derived (stdin, stdout) byte pairs."""
    samples = tuple(official_samples)
    sample_source = "structured_statement"
    if not samples:
        samples = checks.fenced_samples(statement)
        sample_source = "fenced_statement" if samples else None
    sample_hashes = [[hashlib.sha256(stream).hexdigest() for stream in
                      ((stdin,) if kind == "input" else (stdin, stdout))] for stdin, stdout in samples]
    budget = config["repairs"]["validator"]
    try:
        runtime_id = sandbox.validator_runtime_id()
    except SandboxUnavailable as error:
        raise StageFailure("infrastructure_error", str(error)) from error
    abi = "validate_input(bytes) -> str|None/v1" if kind == "input" else "validate(bytes, bytes) -> str|None/v1"
    identity = {"kind": kind, "abi": abi, "statement": statement,
                "runtime_image_id": runtime_id,
                "prompts_schemas": VALIDATOR_VERSION, "implementation": implementation_id(),
                "validator_repairs": budget, "response_repairs": config["repairs"]["validator_response"],
                "validator_review": config["validator_review"], "review_enabled": review_enabled,
                "checks_policy": checks.CHECKS_VERSION,
                "official_samples": {"source": sample_source, "sha256": sample_hashes},
                "sandbox": {k: config["sandbox"][k] for k in ("image", "docker_timeout_seconds", "validator_seconds",
                            "validator_memory_mib", "pids", "output_bytes", "executable_bytes")},
                **{k: config[k] for k in ("provider", "api_type", "tool_calling", "agent_mode",
                                          "model", "prompt_version", "model_settings")}}
    key = digest(identity)
    def build():
        return construct(kind, statement, agents, sandbox, budget, trace, samples, sample_source,
                         review_enabled=review_enabled)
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
