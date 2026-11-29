"""Bounded task-local Python helpers and the native experiment tools."""
import ast
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
import time
import uuid

from .arguments import validate
from .runtime.sandbox import Docker, Failure
from .runtime.trace import environment_secrets, sanitize
from .tools.experiments import TOOLS, MAX_VERIFY_BATCH


SOURCE_BYTES = 24_000
HELPER_STDOUT_BYTES = 2_100_000
GENERATOR_STDOUT_BYTES = 32 * 1024**2
JSON_SPACE = re.compile(r"[ \t\r\n]*")
SIGNATURES = {"generate": ("seed", "count"), "validate_input": ("stdin",),
              "compare_outputs": ("stdin", "reference_stdout", "submission_stdout")}


class HelperError(ValueError):
    pass


# The Docker worker installs its jail, network filter, unprivileged UID and cgroup
# before starting Python. Deny process creation and exec *inside the interpreter*
# before compiling or executing any model code. This filter survives Python calls.
DRIVER = """
import ctypes
import errno
import json
import sys

def restrict_process():
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(lib.seccomp_init(0x7fff0000))
    if not ctx:
        raise RuntimeError("seccomp initialization failed")
    try:
        for name in (b"clone", b"clone3", b"fork", b"vfork", b"execve", b"execveat"):
            nr = lib.seccomp_syscall_resolve_name(name)
            if nr >= 0 and lib.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, nr, 0):
                raise RuntimeError("seccomp process rule failed")
        if lib.seccomp_load(ctx):
            raise RuntimeError("seccomp activation failed")
    finally:
        lib.seccomp_release(ctx)

def write_generator(values):
    # Escaping can expand a single string sixfold. Bound each temporary buffer
    # while preserving the compact JSON representation and its final newline.
    written = 0
    def emit(chunk):
        nonlocal written
        written += len(chunk)
        if written > OUTPUT_BYTES:
            raise ValueError(f"generator output exceeds {OUTPUT_BYTES} JSON bytes; reduce count or input size")
        sys.stdout.buffer.write(chunk)

    emit(b"[")
    for index, value in enumerate(values):
        emit(b',"' if index else b'"')
        for start in range(0, len(value), 65536):
            quoted = json.dumps(value[start:start + 65536], ensure_ascii=False)
            emit(quoted[1:-1].encode("utf-8"))
        emit(b'"')
    emit(b"]\\n")

restrict_process()
scope = {"__name__": "__helper__"}
exec(compile(SOURCE, "<session helper>", "exec"), scope)
entry, *args = json.load(sys.stdin)
result = scope[entry](*args)
if entry == "generate":
    if type(result) is not list or len(result) > args[1] or any(type(s) is not str for s in result):
        raise ValueError("generate must return a list of at most count complete input strings")
    write_generator(result)
else:
    payload = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\\n"
    if len(payload) > OUTPUT_BYTES:
        raise ValueError("helper output exceeds the JSON byte limit; reduce count or input size")
    sys.stdout.buffer.write(payload)
"""


def check_source(source, entries):
    raw = source.encode("utf-8")
    if not raw.strip() or len(raw) > SOURCE_BYTES:
        raise HelperError(f"Supply full Python code of at most {SOURCE_BYTES} UTF-8 bytes")
    if sanitize(source, environment_secrets()) != source:
        raise HelperError("Sensitive data in helper")
    try:
        module = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise HelperError(f"Python syntax error: {exc}") from exc
    for entry in entries:
        names = SIGNATURES[entry]
        expected = f"def {entry}({', '.join(names)})"
        matches = [node for node in module.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and node.name == entry]
        if len(matches) != 1 or not isinstance(matches[0], ast.FunctionDef):
            raise HelperError(f"Expected one ordinary top-level {expected}")
        args = matches[0].args
        if (tuple(arg.arg for arg in [*args.posonlyargs, *args.args]) != names
                or args.vararg or args.kwarg or args.kwonlyargs or args.defaults or matches[0].decorator_list):
            raise HelperError(f"Expected the signature {expected}")
    return raw


def decode_generator(output, count):
    """Decode only the permitted JSON array of strings before allocating its elements."""
    text = output.decode("utf-8")
    decoder = json.JSONDecoder()
    error = HelperError("Generator returned invalid JSON; expected a list of at most count complete input strings")
    pos = JSON_SPACE.match(text).end()
    if text[pos:pos + 1] != "[":
        raise error
    pos = JSON_SPACE.match(text, pos + 1).end()
    values = []
    if text[pos:pos + 1] != "]":
        while True:
            if len(values) == count or text[pos:pos + 1] != '"':
                raise error
            value, pos = decoder.raw_decode(text, pos)
            values.append(value)
            pos = JSON_SPACE.match(text, pos).end()
            if text[pos:pos + 1] != ",":
                break
            pos = JSON_SPACE.match(text, pos + 1).end()
    if text[pos:pos + 1] != "]" or JSON_SPACE.match(text, pos + 1).end() != len(text):
        raise error
    return values


class Helper:
    """One Python build and a clean jailed process per invocation."""
    def __init__(self, stack, source, entries, *, settings, files, deadline, factory=Docker,
                 origin=None, counts=None, parameters=None):
        raw = check_source(source, entries)
        self.settings, self.files, self.deadline = settings, files, deadline
        self.stack, self.factory, self.counts = stack, factory, counts
        self.output_bytes = GENERATOR_STDOUT_BYTES if entries == ["generate"] else HELPER_STDOUT_BYTES
        self.code = (f"SOURCE = {source!r}\nOUTPUT_BYTES = {self.output_bytes}\n" + DRIVER).encode()
        self.directory = Path("helpers") / uuid.uuid4().hex
        self.entries = entries
        files.bytes(self.directory / "source.py", raw)
        files.json(self.directory / "manifest.json", {"sha256": sha256(raw).hexdigest(), "entries": entries,
                   "origin": origin, "parameters": parameters, "json_stdout_bytes": self.output_bytes})
        self.box = None
        self.serial = 0
        self.successful_calls = 0

    def perform(self, phase, data):
        label = "build" if phase == "build" else str(self.serial)
        path = self.directory / label
        result = self.box.perform(phase, "submission", "py", data)
        if self.counts is not None and result.metrics.get("executed", True):
            if phase == "run":
                self.counts["helper_executions"] += 1
            elif "validate_input" in self.entries:
                self.counts["checker_builds"] += 1
        self.files.bytes(path / "stdout", result.stdout)
        self.files.bytes(path / "stderr", result.stderr)
        self.files.json(path / "execution.json", {"status": result.status, **result.metrics})
        if result.status == "cancelled":
            raise KeyboardInterrupt
        if result.status in ("wall_budget", "sandbox_error"):
            raise Failure(result.status, result.metrics.get("diagnostic", "helper sandbox unavailable"))
        if result.metrics.get("stdout_truncated") or len(result.stdout) > self.output_bytes:
            raise HelperError(f"Helper output exceeds {self.output_bytes} JSON bytes; reduce count or size")
        if result.status != "success" or result.metrics.get("capture_incomplete") or result.metrics.get("stderr_truncated"):
            tail = result.stderr[-512:].decode("utf-8", "backslashreplace")
            raise HelperError(f"Helper {phase}: {result.status}. {sanitize(tail, environment_secrets())}")
        return result.stdout

    def __call__(self, entry, *args):
        if entry not in self.entries:
            raise HelperError("Unknown helper entry point")
        if self.box is None:
            cfg = {**self.settings, "max_stdout_bytes": self.output_bytes, "max_stderr_bytes": 8192,
                   "pids_limit": 1}
            limits = {"cpu": {"effective": 2}, "memory": {"effective": 128 * 2**20}}
            self.box = self.stack.enter_context(self.factory(cfg, limits, self.deadline))
            self.files.json(self.directory / "environment.json", self.box.metadata)
            self.perform("build", self.code)
        self.serial += 1
        payload = json.dumps([entry, *args], ensure_ascii=False, allow_nan=False).encode()
        output = self.perform("run", payload)
        try:
            value = decode_generator(output, args[1]) if entry == "generate" else json.loads(output)
        except HelperError:
            raise
        except (ValueError, RecursionError) as exc:
            raise HelperError("Helper returned invalid JSON; return a value without printing") from exc
        if entry == "validate_input" and value is not None and type(value) is not bool:
            raise HelperError("validate_input must return True, False or None")
        if entry == "compare_outputs" and value not in ("match", "wrong_answer", "inconclusive"):
            raise HelperError("compare_outputs must return match, wrong_answer or inconclusive")
        self.successful_calls += 1
        return value


def make_checker(stack, source, **kwargs):
    return Helper(stack, source, ["validate_input", "compare_outputs"], **kwargs)


class ExperimentTools:
    tools = TOOLS

    def __init__(self, engine, config, deadline, factory=Docker):
        self.engine = engine
        self.settings, self.deadline = config["sandbox"], deadline
        self.factory = factory
        self.files, self.trace = engine.files, engine.trace
        self.helpers = ExitStack()
        self.checker_stack = self.helpers.enter_context(ExitStack())
        self.checker = None
        self.completed_generators = {}
        self.call_origin = None

    @property
    def complete(self):
        return self.engine.complete

    @property
    def stop_reason(self):
        return self.engine.stop_reason

    @property
    def context(self):
        return self.engine.context

    def feedback(self):
        return {"state": self.engine.state()}

    def set_search_limits(self, max_cases, deadline):
        """Activate the extra task allowance, including already-open sandboxes."""
        self.engine.max_cases = max_cases
        self.deadline = self.engine.deadline = deadline
        for box in self.engine.boxes.values():
            box.end = deadline
        if self.checker is not None:
            self.checker.deadline = deadline
            if self.checker.box is not None:
                self.checker.box.end = deadline

    def helper_settings(self):
        settings = self.settings
        if self.engine.image_id:
            settings = {**settings, "image": self.engine.image_id}
        return dict(settings=settings, files=self.files, deadline=self.deadline, factory=self.factory,
                    origin=self.call_origin, counts=self.engine.counts)

    def select_checker(self, source, digest):
        if self.checker is not None and digest == self.engine.checker_sha256:
            self.engine.counts["checker_reuses"] += 1
            return self.checker
        if source is None:
            raise HelperError("Supply python_code for both task checker functions on the first verification")
        if any(row["status"] == "verified" for row in self.engine.solutions.values()):
            raise HelperError("The task checker is fixed after confirmation. Omit python_code to reuse it.")
        # Validate the replacement interface before releasing the current checker.
        helper = make_checker(self.checker_stack, source, **self.helper_settings())
        self.checker_stack.close()
        directory = Path("checker") / digest
        if not (self.files.root / directory / "manifest.json").exists():
            self.files.bytes(directory / "source.py", source.encode())
            self.files.json(directory / "manifest.json", {"sha256": digest, "origin": self.call_origin,
                            "first_helper": str(helper.directory)})
        self.checker = helper
        self.engine.checker_sha256, self.engine.checker_ready = digest, False
        self.engine.counts["checker_creations"] += 1
        return helper

    def verify_candidates(self, arguments):
        engine = self.engine
        engine.counts["verification_groups"] += 1
        source = arguments.get("python_code")
        digest = engine.checker_sha256
        if source is not None:
            engine.counts["checker_source_submissions"] += 1
            digest = sha256(source.encode("utf-8")).hexdigest()
        ids = arguments.get("candidate_ids")
        if ids is None:
            ids = engine.recommended_ids(MAX_VERIFY_BATCH, digest)
        group = f"verification/groups/group-{engine.counts['verification_groups']:04}.json"
        record = {"origin": self.call_origin, "candidate_ids": ids, "checker_sha256": digest,
                  "active_checker_before": engine.checker_sha256, "status": "started"}
        self.files.json(group, record)
        results = []

        def finish(status, **extra):
            record.update(status=status, active_checker_after=engine.checker_sha256,
                          checker_ready=engine.checker_ready, results=results)
            self.files.json(group, record)
            self.files.json("progress.json", engine.report())
            return engine.summary(status, results=results, **extra)

        checker = None
        for cid in ids:
            if time.monotonic() >= self.deadline:
                raise Failure("wall_budget", "verification deadline reached")
            item = engine.candidates.get(cid)
            if item is None:
                results.append({"candidate_id": cid, "status": "unknown_candidate"})
                continue
            target = item["target"]
            label = {"candidate_id": cid, "target": engine.aliases[target]}
            if engine.solutions[target]["status"] == "verified":
                engine.counts["already_verified_skips"] += 1
                results.append({**label, "status": "already_verified"})
                continue
            if (cid, digest) in engine.checked:
                engine.counts["already_checked_skips"] += 1
                results.append({**label, "status": "already_checked"})
                continue
            if checker is None:
                try:
                    checker = self.select_checker(source, digest)
                except ValueError as exc:
                    engine.counts["argument_errors"] += 1
                    return finish("invalid_request", error=str(exc))
            row = engine.verify_one(cid, checker, digest, f"checker/{digest}/source.py", group=group)
            results.append(row)
            engine.checker_ready = checker.successful_calls > 0
        broken = any("checker_error" in row for row in results)
        confirmed = any(row["status"] == "verified" for row in engine.solutions.values())
        if checker is not None and not confirmed and (broken or not engine.checker_ready):
            # Reopen pending evidence for a corrected checker, even on the last input.
            # The failed hash remains in engine.checked for every completed attempt.
            self.checker_stack.close()
            self.checker = None
            engine.checker_sha256, engine.checker_ready = None, False
        return finish("ok" if results else "no_pending_candidates")

    def dispatch(self, name, arguments):
        self.engine.call_origin = self.call_origin
        if time.monotonic() >= self.deadline:
            raise Failure("wall_budget", "experiment deadline reached")
        try:
            for tool in TOOLS:
                if tool["function"]["name"] == name:
                    validate(tool["function"]["parameters"], arguments)
                    break
            else:
                raise HelperError(f"Unknown tool {name}")
            if name == "verify_candidates":
                return self.verify_candidates(arguments)
            if name == "test_input":
                return self.engine.test_inputs([arguments["stdin"]], detailed=True)
            return self.run_generator(arguments["python_code"], arguments["seed"], arguments["count"])
        except (ValueError, RecursionError) as exc:
            self.engine.counts["argument_errors"] += 1
            return self.engine.summary(status="invalid_request", error=str(exc))

    def run_generator(self, source, seed, count):
        # Only the identity and size of a fully processed deterministic series are task-local.
        key = (sha256(source.encode("utf-8")).digest(), seed, count)
        if key in self.completed_generators:
            call, previous_returned = self.completed_generators[key]
            self.engine.counts["suppressed_generator_calls"] += 1
            self.engine.counts["known_inputs_skipped"] += previous_returned
            self.files.json("progress.json", self.engine.report())
            return self.engine.summary("duplicate_generator", repeat_of_call=call, requested=count, returned=0,
                                       previous_returned=previous_returned, known_inputs_skipped=previous_returned)
        if self.engine.remaining_cases <= 0:
            return self.engine.summary("case_budget_exhausted")
        if self.engine.complete:
            return self.engine.summary(status=self.engine.stop_reason)
        with ExitStack() as stack:
            helper = Helper(stack, source, ["generate"], **self.helper_settings(), parameters={"seed": seed, "count": count})
            values = helper("generate", seed, count)
        if type(values) is not list or len(values) > count or any(type(s) is not str for s in values):
            raise HelperError("Expected a list of at most count complete input strings")
        self.engine.call_origin = {**(self.call_origin or {}), "generator_manifest": str(helper.directory / "manifest.json")}
        result = self.engine.test_inputs(values)
        returned = len(values)
        if result["status"] == "ok" and result["tested"] + result.get("duplicates", 0) == returned:
            self.completed_generators[key] = ((self.call_origin or {}).get("call_id"), returned)
            if result["tested"] == 0:
                result.update(status="no_new_inputs", detail="No new input was executed.")
        return {**result, "requested": count, "returned": returned}
