"""Task-local model-written validators, semantic checkers and input generators."""
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import time
import uuid

from .arguments import validate
from .contracts import ValidationInconclusive
from .runtime.sandbox import Docker, Failure
from .runtime.trace import sanitize, environment_secrets
from .tools.experiments import experiment_tools


PROTOCOL_VERSION = 1
SOURCE_BYTES = 24_000
CONTROL_BYTES = 20_000
HELPER_STDOUT_BYTES = 2_100_000
MAX_GENERATORS = 64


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

restrict_process()
scope = {"__name__": "__helper__"}
exec(compile(SOURCE, "<session helper>", "exec"), scope)
result = scope[ENTRY](*json.load(sys.stdin))
print(json.dumps(result, ensure_ascii=False, allow_nan=False))
"""


def checked_source(source):
    if not isinstance(source, str) or not source.strip() or len(source.encode()) > SOURCE_BYTES:
        raise HelperError(f"Expected Python source of at most {SOURCE_BYTES} UTF-8 bytes")
    if sanitize(source, environment_secrets()) != source:
        raise HelperError("Sensitive data in helper")
    return source.encode()


class Helper:
    def __init__(self, stack, settings, files, deadline, source, function, factory):
        checked_source(source)
        code = (f"SOURCE = {source!r}\nENTRY = {function!r}\n" + DRIVER).encode()
        self.directory = Path("helpers") / uuid.uuid4().hex
        self.files = files
        files.bytes(self.directory / "helper.py", code)
        cfg = {**settings, "max_stdout_bytes": HELPER_STDOUT_BYTES, "max_stderr_bytes": 8192,
               "pids_limit": 1}
        limits = {"cpu": {"effective": 2}, "memory": {"effective": 128 * 2**20}}
        self.box = stack.enter_context(factory(cfg, limits, deadline))
        self.serial = 0
        self.perform("build", code)

    def perform(self, phase, data):
        result = self.box.perform(phase, "submission", "py", data)
        label = "build" if phase == "build" else str(self.serial)
        self.files.json(self.directory / (label + ".json"),
                        {"status": result.status, **result.metrics, "stderr_preview": result.stderr[-512:]})
        if result.status == "cancelled":
            raise KeyboardInterrupt
        if result.status == "wall_budget":
            raise Failure("wall_budget", "helper deadline reached")
        if (result.status != "success" or result.metrics.get("capture_incomplete")
                or result.metrics.get("stdout_truncated")):
            tail = result.stderr[-512:].decode("utf-8", "backslashreplace")
            raise HelperError(f"Helper {phase}: {result.status}. {sanitize(tail, environment_secrets())}")
        return result

    def __call__(self, *args):
        self.serial += 1
        out = self.perform("run", json.dumps(args, ensure_ascii=False, allow_nan=False).encode())
        try:
            return json.loads(out.stdout)
        except (ValueError, RecursionError) as exc:
            raise HelperError("Helper returned invalid JSON") from exc


class GeneratedContract:
    def __init__(self):
        self.invoke = None
        self.version = None
        self.examples = ()
        self.generators = {}

    @property
    def registered(self):
        return self.invoke is not None

    def describe(self):
        return {"registered": self.registered, "version": self.version, "protocol_version": PROTOCOL_VERSION,
                "families": {name: {"sha256": row["sha256"]} for name, row in self.generators.items()},
                "helper_json_stdout_bytes": HELPER_STDOUT_BYTES}

    def controls(self):
        if not self.registered:
            raise HelperError("Register a contract before checking controls")
        return self.examples

    def validate(self, data):
        if not self.registered:
            raise ValidationInconclusive("No registered validator")
        try:
            verdict = self.invoke("valid", data.decode(), "", "")
        except (ValueError, RecursionError) as exc:
            raise ValidationInconclusive(str(exc)) from exc
        if verdict is False:
            raise ValueError("Validator rejected this input")
        if verdict is not True:
            detail = verdict.get("detail") if isinstance(verdict, dict) else None
            raise ValidationInconclusive(str(detail or "Validator could not establish validity")[:1024])

    def judge(self, data, reference, actual):
        if not self.registered:
            return {"status": "inconclusive", "detail": "No registered checker"}
        try:
            values = [data.decode(), reference.decode(), actual.decode()]
            result = self.invoke("judge", *values)
        except (ValueError, RecursionError) as exc:
            return {"status": "inconclusive", "detail": str(exc)[:1024]}
        if (not isinstance(result, dict) or result.get("status") not in ("match", "wrong_answer", "inconclusive")
                or not isinstance(result.get("detail"), str)):
            return {"status": "inconclusive", "detail": "Malformed semantic checker result"}
        decision = {"status": result["status"], "detail": result["detail"][:1024]}
        if result.get("ambiguity") is True:
            decision.update(status="inconclusive", ambiguity=True)
        return decision

    def generate(self, family, seed, count, scale=1):
        if family not in self.generators:
            raise HelperError("Unknown session generator")
        values = self.generators[family]["run"](seed, count, scale)
        if not isinstance(values, list) or len(values) > count or not all(isinstance(x, str) for x in values):
            raise HelperError("Expected a list of at most count UTF-8 input strings")
        return [x.encode() for x in values]


class ExperimentTools:
    def __init__(self, engine, config, dynamic, deadline, factory=Docker):
        if dynamic is not engine.contract or not isinstance(dynamic, GeneratedContract):
            raise ValueError("Expected this task's dynamic contract")
        self.engine, self.dynamic = engine, dynamic
        self.settings, self.deadline = config["sandbox"], deadline
        self.factory = factory
        self.files, self.trace = engine.files, engine.trace
        self.helpers = ExitStack()
        self.contract_stack = self.helpers.enter_context(ExitStack())
        self.version_number = 0
        self.manifest = None
        self.call_origin = None

    @property
    def frozen(self):
        return bool(self.engine.checked and self.engine.checked.get("ok"))

    @property
    def complete(self):
        return self.engine.complete

    @property
    def stage(self):
        if self.complete:
            return "FINISH"
        if not self.frozen:
            return "PREPARE"
        return "TARGET" if self.engine.shared_tested else "SHARED"

    @property
    def stop_reason(self):
        rows = self.engine.solutions.values()
        if all(row["status"] == "verified" for row in rows):
            return "all_locally_verified"
        if all(row["status"] != "open" for row in rows):
            return "no_open_submissions"
        return "case_budget"

    @property
    def context(self):
        return {**self.engine.context, "stage": self.stage}

    @property
    def shared_cases_remaining(self):
        return self.engine.max_shared - self.engine.shared

    @property
    def targets_after_screen(self):
        if not self.engine.shared_tested:
            return []
        return [sid for sid, row in self.engine.solutions.items() if row["status"] == "open"
                and self.engine.target_counts[sid] < self.engine.target_limits[sid]]

    @property
    def reducible_cases(self):
        return {sid: row["case_id"] for sid, row in self.engine.solutions.items()
                if row["status"] == "verified" and self.engine.target_counts[sid] < self.engine.target_limits[sid]}

    @property
    def tools(self):
        targets = [sid for sid, row in self.engine.solutions.items() if row["status"] == "open"]
        return experiment_tools(self.dynamic.generators, targets, stage=self.stage, registered=self.dynamic.registered,
                                shared_remaining=self.shared_cases_remaining > 0,
                                directed_targets=self.targets_after_screen, reducible=self.reducible_cases,
                                observations=self.engine.cases, generator_slots=len(self.dynamic.generators) < MAX_GENERATORS)

    def dispatch(self, name, arguments):
        self.engine.call_origin = self.call_origin
        if time.monotonic() >= self.deadline:
            raise Failure("wall_budget", "experiment deadline reached")
        try:
            schemas = {entry["function"]["name"]: entry["function"]["parameters"] for entry in self.tools}
            if name not in schemas:
                raise HelperError(f"{name} unavailable in {self.stage}")
            validate(schemas[name], arguments)
            if name == "register_contract":
                return self.register_contract(**arguments)
            if name == "check_contract":
                return self.check_contract()
            if name == "generate_family":
                return self.generate_family(**arguments)
            return self.engine.dispatch(name, arguments)
        except (ValueError, RecursionError) as exc:
            return {"error": str(exc), "status": "invalid_request"}

    def register_contract(self, source, controls):
        if self.frozen:
            raise HelperError("The qualified contract is frozen")
        raw_source = checked_source(source)
        if len({row["stdin"] for row in controls}) != len(controls):
            raise HelperError("Use distinct input strings for every control")
        if sanitize(controls, environment_secrets()) != controls:
            raise HelperError("Sensitive data in controls")
        examples = []
        for row in controls:
            values = tuple(row[key].encode() for key in ("stdin", "valid", "invalid", "alternative") if key in row)
            if any(len(value) > CONTROL_BYTES for value in values):
                raise HelperError(f"Control strings can contain at most {CONTROL_BYTES} bytes")
            if row.get("alternative") is not None and row["alternative"] == row["valid"]:
                raise HelperError("The alternative output must differ from the positive control")
            examples.append(values)
        raw_controls = (json.dumps(controls, ensure_ascii=False, indent=2) + "\n").encode()
        self.contract_stack.close()
        self.dynamic.invoke = None
        self.dynamic.examples = ()
        self.engine.checked = None
        self.version_number += 1
        self.dynamic.version = f"v{self.version_number:03}"
        directory = Path("contract/versions") / self.dynamic.version
        self.manifest = {"protocol_version": PROTOCOL_VERSION, "version": self.dynamic.version,
                         "source": str(directory / "source.py"), "sha256": sha256(raw_source).hexdigest(),
                         "controls": str(directory / "controls.json"), "controls_sha256": sha256(raw_controls).hexdigest(),
                         "qualification": str(directory / "qualification.json"), "origin": self.call_origin}
        self.files.bytes(self.manifest["source"], raw_source)
        self.files.bytes(self.manifest["controls"], raw_controls)
        self.files.json(directory / "manifest.json", self.manifest)
        try:
            self.dynamic.invoke = Helper(self.contract_stack, self.settings, self.files, self.deadline,
                                         source, "contract", self.factory)
        except HelperError as exc:
            self.contract_stack.close()
            self.save_qualification({"ok": False, "status": "inconclusive", "detail": str(exc)})
            raise
        self.dynamic.examples = tuple(examples)
        return {"registered": True, "version": self.dynamic.version, "sha256": self.manifest["sha256"],
                "next": "check_contract"}

    def save_qualification(self, result):
        path = Path(self.manifest["qualification"])
        self.files.json(path, result)
        self.manifest["qualification_sha256"] = sha256((self.files.root / path).read_bytes()).hexdigest()
        self.manifest["qualification_origin"] = self.call_origin
        self.files.json(path.parent / "manifest.json", self.manifest)
        if result.get("ok"):
            self.files.json("contract/frozen.json", self.manifest)

    def check_contract(self):
        result = self.engine.check_contract()
        self.save_qualification(result)
        return result

    def generate_family(self, source, seed, count, scale=1, target=None):
        digest = sha256(checked_source(source)).hexdigest()
        family = "gen-" + digest[:16]
        if family not in self.dynamic.generators:
            if len(self.dynamic.generators) >= MAX_GENERATORS:
                raise HelperError("Session generator limit reached")
            directory = Path("generators") / family
            self.files.bytes(directory / "source.py", source.encode())
            self.files.json(directory / "manifest.json", {"protocol_version": PROTOCOL_VERSION, "generator_id": family,
                            "sha256": digest, "source": str(directory / "source.py"), "origin": self.call_origin,
                            "initial_parameters": {"seed": seed, "count": count, "scale": scale, "target": target}})

            def run(seed, count, scale):
                with ExitStack() as stack:
                    helper = Helper(stack, self.settings, self.files, self.deadline, source, "generate", self.factory)
                    return helper(seed, count, scale)

            self.dynamic.generators[family] = {"run": run, "sha256": digest}
        elif self.dynamic.generators[family]["sha256"] != digest:
            raise HelperError("Generator identity collision")
        args = {"family": family, "seed": seed, "count": count, "scale": scale}
        if target is not None:
            args["target"] = target
        return {**self.engine.dispatch("run_family", args), "generator_id": family}
