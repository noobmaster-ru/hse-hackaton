"""Optional model-written math families and task contracts. All code runs in Docker."""
from contextlib import ExitStack
from hashlib import sha256
import json
import uuid
from pathlib import Path

from harness.runtime.sandbox import Docker, Failure
from harness.runtime.trace import sanitize, environment_secrets


class HelperError(ValueError):
    pass


DRIVER = """
if __name__ == '__main__':
    import json, sys
    payload = json.load(sys.stdin)
    result = {function}(*payload)
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
"""


class Helper:
    def __init__(self, stack, settings, files, deadline, source, function, factory):
        if not isinstance(source, str) or not source.strip() or len(source.encode()) > 24000:
            raise HelperError("Expected Python helper source of at most 24000 bytes")
        if sanitize(source, environment_secrets()) != source:
            raise HelperError("Sensitive data in helper")
        code = (source + "\n" + DRIVER.format(function=function)).encode()
        self.directory = Path("helpers") / (sha256(code).hexdigest()[:16] + "-" + uuid.uuid4().hex[:12])
        self.files = files
        files.bytes(self.directory / "helper.py", code)
        cfg = {**settings, "max_stdout_bytes": 2_100_000, "max_stderr_bytes": 8192}
        limits = {"cpu": {"effective": 2}, "memory": {"effective": 128 * 2**20}}
        self.box = stack.enter_context(factory(cfg, limits, deadline))
        self.serial = 0
        build = self.box.perform("build", "submission", "py", code)
        self.record("build", build)
        if build.status != "success":
            raise HelperError("Helper preparation: " + build.status + " " + build.stderr[:512].decode(errors="replace"))

    def record(self, name, result):
        self.files.json(self.directory / (str(name) + ".json"),
                        {"status": result.status, **result.metrics, "stderr_preview": result.stderr[:512]})

    def __call__(self, *args):
        self.serial += 1
        payload = json.dumps(args, ensure_ascii=True).encode()
        out = self.box.perform("run", "submission", "py", payload)
        self.record(self.serial, out)
        if out.status != "success":
            tail = out.stderr[-512:].decode("utf-8", "backslashreplace")
            raise HelperError(f"Helper {out.status}: {sanitize(tail, environment_secrets())}")
        try:
            return json.loads(out.stdout)
        except (ValueError, RecursionError) as exc:
            raise HelperError("Helper returned invalid JSON") from exc


class GeneratedContract:
    def __init__(self):
        self.invoke = None
        self.examples = []

    def describe(self):
        return {"name": "task-specific contract", "families": {},
                "output": "Register an input validator and a semantic checker before experiments."}

    def controls(self):
        if self.invoke is None:
            raise HelperError("register_contract required")
        return self.examples

    def validate(self, data):
        if self.invoke is None or self.invoke("valid", data.decode(), "", "") is not True:
            raise HelperError("Validator rejected this input")

    def judge(self, data, reference, actual):
        try:
            result = self.invoke("judge", data.decode(), reference.decode(), actual.decode())
        except UnicodeDecodeError:
            result = {"status": "wrong_answer", "detail": "Expected UTF-8 contest output"}
        except HelperError as exc:
            result = {"status": "inconclusive", "detail": str(exc)}
        if not isinstance(result, dict) or result.get("status") not in ("wrong_answer", "match", "inconclusive"):
            return {"status": "inconclusive", "detail": "Malformed checker observation"}
        return {"status": result["status"], "detail": str(result.get("detail", ""))[:1024]}

    def generate(self, family, seed, count, scale=1):
        raise HelperError("Use generate_family or explicit canonical inputs for this task")


def tool(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required, "additionalProperties": False}}}


GENERATE = tool("generate_family", "Write a small pure Python generate(seed,count) -> list[str] for this math problem. "
                "Each string is one legal canonical stdin. No files, I/O, or system tools. Run on open variants.",
                {"source": {"type": "string"}, "seed": {"type": "integer"}, "count": {"type": "integer"},
                 "target": {"type": "string"}}, ["source", "seed", "count"])
REGISTER = tool("register_contract", "Implement Python contract(mode,stdin,ref,out). For mode 'valid', return a bool. "
                "For 'judge', return {status:'match'|'wrong_answer'|'inconclusive',detail:str}. "
                "Provide 2+ hand-checked controls, including alternative valid outputs for constructive tasks.",
                {"source": {"type": "string"}, "controls": {"type": "array", "items": {"type": "object",
                 "properties": {k: {"type": "string"} for k in ("stdin", "valid", "invalid")},
                 "required": ["stdin", "valid", "invalid"], "additionalProperties": False}}}, ["source", "controls"])


CATALOG_TOOLS = {"check_contract", "screen_families", "inspect_observation"}


class ExperimentTools:
    def __init__(self, engine, config, dynamic, deadline, factory=Docker):
        self.engine, self.dynamic = engine, dynamic
        self.settings, self.deadline = config["sandbox"], deadline
        self.factory = factory
        self.helpers = ExitStack()
        self.previous_coverage = []
        self.catalog_only = False
        self.files, self.trace = engine.files, engine.trace

    @property
    def frozen(self):
        return bool(self.engine.checked and self.engine.checked.get("ok") or self.engine.cases)

    def untested_catalog_families(self):
        if not self.catalog_only or not self.previous_coverage or self.engine.shared:
            return []
        tested = {name for stage in self.previous_coverage
                  for name, facts in stage.get("families", {}).items()
                  if facts.get("executed_inputs", 0) > 0}
        return [name for name in self.engine.contract.describe()["families"] if name not in tested]

    @property
    def context(self):
        result = self.engine.context
        if self.previous_coverage:
            result["previous_coverage"] = self.previous_coverage
        if self.catalog_only:
            result["experiment"] = "Black-box mathematical coverage: use screen_families to test named families, scales and seeds."
            untested = self.untested_catalog_families()
            if untested:
                result["default_first_screen_families"] = untested
        return result

    @property
    def complete(self):
        return self.engine.complete or (self.catalog_only and self.engine.shared >= self.engine.max_shared)

    @property
    def shared_cases_remaining(self):
        return self.engine.max_shared - self.engine.shared

    @property
    def targets_after_screen(self):
        if self.catalog_only or self.engine.shared == 0:
            return []
        return [sid for sid, row in self.engine.solutions.items() if row["status"] == "open"
                and self.engine.target_counts[sid] < self.engine.target_limits[sid]]

    @property
    def reducible_cases(self):
        return {sid: row["case_id"] for sid, row in self.engine.solutions.items()
                if row["status"] == "verified" and self.engine.target_counts[sid] < self.engine.target_limits[sid]}

    @property
    def tools(self):
        if self.catalog_only:
            return [t for t in self.engine.tools if t["function"]["name"] in CATALOG_TOOLS]
        additional = [REGISTER] if self.dynamic is not None and not self.frozen else []
        return [*self.engine.tools, GENERATE, *additional]

    def dispatch(self, name, arguments):
        if self.catalog_only and name not in CATALOG_TOOLS:
            return {"error": "Select a registered mathematical family with screen_families"}
        if name == "screen_families" and "families" not in arguments:
            untested = self.untested_catalog_families()
            if untested:
                arguments = {**arguments, "families": untested}
        if name not in ("generate_family", "register_contract"):
            return self.engine.dispatch(name, arguments)
        try:
            if name == "register_contract":
                if self.dynamic is None or self.frozen:
                    raise HelperError("Contract is frozen")
                controls = arguments["controls"]
                if not isinstance(controls, list) or not 2 <= len(controls) <= 10:
                    raise HelperError("Provide 2 to 10 controls")
                keys = ("stdin", "valid", "invalid")
                if any(not isinstance(row, dict) or set(row) != set(keys)
                       or not all(isinstance(row[key], str) for key in keys) for row in controls):
                    raise HelperError("Control needs stdin, valid and invalid strings")
                examples = [tuple(row[key].encode() for key in keys) for row in controls]
                if len({example[0] for example in examples}) < 2:
                    raise HelperError("Controls must cover at least two distinct inputs")
                if any(len(x) > 20000 for example in examples for x in example):
                    raise HelperError("Control too large")
                self.dynamic.invoke = Helper(self.helpers, self.settings, self.files, self.deadline,
                                             arguments["source"], "contract", self.factory)
                self.dynamic.examples = examples
                self.engine.checked = None
                return {"registered": True, "next": "check_contract"}
            count, seed = arguments["count"], arguments["seed"]
            if type(count) != int or not 1 <= count <= 50 or type(seed) != int:
                raise HelperError("Expected an integer seed and 1..50 inputs")
            source = arguments["source"]
            if isinstance(source, str) and len(source) <= 80:
                source_name = source.strip()
                if source_name in self.engine.contract.describe()["families"]:
                    params = {"family": source_name, "seed": seed, "count": count}
                    if "target" in arguments:
                        params["target"] = arguments["target"]
                    result = self.engine.dispatch("run_family", params)
                    return {**result, "resolved_family": source_name}
                if source_name.startswith("case-") and source_name[5:].isdigit():
                    return {"error": "source refers to an observation. To inspect it, use inspect_observation. "
                                     "For a new input, use run_family or supply Python defining generate(seed, count)."}
            with ExitStack() as stack:
                helper = Helper(stack, self.settings, self.files, self.deadline,
                                source, "generate", self.factory)
                values = helper(seed, count)
            if not isinstance(values, list) or not 1 <= len(values) <= count or not all(isinstance(x, str) for x in values):
                raise HelperError("Expected a bounded list of input strings")
            args = {"family": "explicit", "inputs": values}
            if "target" in arguments:
                args["target"] = arguments["target"]
            return self.engine.dispatch("run_family", args)
        except (ValueError, TypeError, KeyError, Failure) as exc:
            return {"error": str(exc)}
