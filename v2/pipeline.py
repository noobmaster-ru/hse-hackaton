"""Trusted orchestration. Only the input gate can dispatch a submission."""

import base64
import hashlib
import math
from pathlib import Path
import time
import uuid

from .roles import Agents, ProviderError, ResponseError, VALIDATOR_VERSION
from .sandbox import Sandbox
from .trace import Trace
from .validators import StageFailure, accepted_validator, save_json


def select(candidates):
    if len(candidates) > 1:
        raise ValueError("Generator exceeded the single candidate slot")
    return min(candidates, key=lambda item: item["priority"], default=None)


def stream_artifact(path):
    data = path.read_bytes()
    try:
        content, encoding = data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        content, encoding = base64.b64encode(data).decode("ascii"), "base64"
    return {"path": path.name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "encoding": encoding, "content": content}


def check_config(config):
    groups = {"modules": {"input_validation", "output_validation", "submission", "validator_cache"},
              "model_settings": {"temperature", "max_tokens", "timeout_seconds"},
              "repairs": {"input", "validator"},
              "sandbox": {"image", "docker_timeout_seconds", "time_seconds", "memory_mib", "compile_seconds", "compile_memory_mib",
                          "validator_seconds", "validator_memory_mib", "pids", "output_bytes", "executable_bytes"},
              "tracing": {"enabled", "base_url", "timeout_seconds"}}
    required = {"agent_mode": "multi_agent", "provider": "openrouter",
                "api_type": "openai_chat_completions", "tool_calling": False,
                "model": "qwen/qwen3.6-27b"}
    if set(config) != {*required, *groups, "prompt_version"}:
        raise ValueError("Expected the top-level fields in profile.json")
    for group, fields in groups.items():
        if not isinstance(config[group], dict) or set(config[group]) != fields:
            raise ValueError(f"Unexpected or missing fields in {group}")
    for name, value in required.items():
        if type(config.get(name)) != type(value) or config[name] != value:
            raise ValueError(f"Unsupported {name}")
    for name in ("input_validation", "output_validation", "submission", "validator_cache"):
        if type(config["modules"][name]) is not bool:
            raise ValueError(f"Invalid module switch {name}")
    for name in ("input", "validator"):
        value = config["repairs"][name]
        if type(value) is not int or not 0 <= value <= 8:
            raise ValueError(f"Invalid repair budget: {name}")
    for name in ("docker_timeout_seconds", "time_seconds", "memory_mib", "compile_seconds", "compile_memory_mib",
                 "validator_seconds", "validator_memory_mib", "pids", "output_bytes", "executable_bytes"):
        value = config["sandbox"][name]
        if type(value) not in (int, float) or not 0 < value <= 2**40:
            raise ValueError(f"Invalid sandbox limit: {name}")
    for key in ("output_bytes", "pids", "executable_bytes"):
        if type(config["sandbox"][key]) is not int:
            raise ValueError(f"Expected an integer for {key}")
    settings, tracing = config["model_settings"], config["tracing"]
    if type(settings["max_tokens"]) is not int or not 1 <= settings["max_tokens"] <= 131072:
        raise ValueError("Invalid model token limit")
    if type(settings["temperature"]) not in (int, float) or not 0 <= settings["temperature"] <= 2:
        raise ValueError("Invalid model temperature")
    for timeout in (settings["timeout_seconds"], tracing["timeout_seconds"]):
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout must be a finite positive number")
    if type(tracing["enabled"]) is not bool or not isinstance(tracing["base_url"], str):
        raise ValueError("Invalid tracing configuration")
    for string in (config["prompt_version"], config["sandbox"]["image"]):
        if not isinstance(string, str) or not string.strip():
            raise ValueError("Prompt version and sandbox image must be nonempty strings")


class Run:
    def __init__(self, statement, source, config, state, agent_factory, sandbox_factory, trace_factory):
        self.state = Path(state).resolve()
        run_id = uuid.uuid4().hex
        self.path = self.state / "runs" / run_id
        self.path.mkdir(parents=True, mode=0o700)
        self.config = config
        self.statement = statement
        self.source = source
        self.trace = trace_factory(run_id, self.path, config)
        self.agents = agent_factory(config, self.trace)
        self.sandbox = sandbox_factory(config)
        self.validators = {}
        self.report = {"run_id": run_id, "status": "started", "configuration": config,
                       "prompt_schema_sha256": VALIDATOR_VERSION,
                       "created_at": time.time(), "priority": None, "hypothesis": None,
                       "validation": {}, "validators": {}, "drafts": [], "sandbox": None,
                       "submission_jobs": 0, "execution_count": 0, "local_failure": False,
                       "stages": {}, "artifacts": {"log": "events.jsonl", "report": "report.json"},
                       "inputs": {}}
        for name, value, filename in (("statement", statement, "statement.txt"), ("submission", source, "submission.cpp")):
            data = value.encode("utf-8")
            (self.path / filename).write_bytes(data)
            self.report["inputs"][name] = {"path": filename, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for stage, switch in (("input_validator", "input_validation"), ("output_validator", "output_validation"),
                              ("input_check", "input_validation"), ("submission", "submission"),
                              ("output_check", "output_validation"), ("generation", None), ("selection", None)):
            reason = "disabled" if switch and not config["modules"][switch] else "stage not reached"
            self.report["stages"][stage] = {"status": "skipped", "reason": reason}
        self.trace.event("run.start", {"config": config, "inputs": self.report["inputs"],
                                     "prompt_schema_sha256": VALIDATOR_VERSION}, {"run_id": run_id})
        self.checkpoint()

    def checkpoint(self):
        save_json(self.path / "report.json", self.report)

    def stage(self, name, status, **details):
        self.report["stages"][name] = {"status": status, **details}

    def prepare(self):
        for kind in ("input", "output"):
            if not self.config["modules"][kind + "_validation"]:
                continue
            name = kind + "_validator"
            if kind == "output" and (not self.config["modules"]["submission"] or "input" not in self.validators):
                self.stage(name, "skipped", reason="submission cannot run with these module switches")
                self.stage("output_check", "skipped", reason="submission cannot run with these module switches")
                continue
            self.stage(name, "started")
            accepted, cache = accepted_validator(kind, self.statement, self.config, self.agents, self.sandbox,
                                                 self.trace, self.state / "cache")
            self.validators[kind] = accepted
            filename = f"{kind}-validator.json"
            save_json(self.path / filename, accepted)
            self.report["validators"][kind] = {"cache": cache, "artifact": filename}
            self.stage(name, "accepted", artifact=filename)
            self.checkpoint()

    def candidate(self):
        previous = rule = None
        for iteration in range(self.config["repairs"]["input"] + 1):
            self.stage("generation", "started", iteration=iteration)
            started = time.time()
            draft = self.agents.generate(self.statement, self.source, previous, rule, iteration)
            self.stage("generation", "completed", iteration=iteration)
            slot = [] if draft["stdin"] is None else [{**draft, "priority": 1}]
            selected = select(slot)
            self.trace.event("generator.proposal", {"iteration": iteration, "previous_rule": rule},
                             {"count": len(slot), **draft}, started=started)
            self.stage("selection", "completed", count=len(slot))
            self.trace.event("judge.selection", {"iteration": iteration, "priorities": [d["priority"] for d in slot]},
                             {"selected_priority": 1 if selected else None})
            if selected is None:
                self.report.update(priority=None, hypothesis=None)
                return None, "no_candidate"
            self.report.update(priority=selected["priority"], hypothesis=selected["hypothesis"])
            data = selected["stdin"].encode("utf-8")
            filename = f"draft-{iteration}.stdin"
            (self.path / filename).write_bytes(data)
            record = {"iteration": iteration, "path": filename, "priority": 1, "hypothesis": selected["hypothesis"]}
            self.report["drafts"].append(record)
            if "input" not in self.validators:
                record["validation"] = {"status": "skipped", "reason": "disabled"}
                self.report["validation"]["input"] = record["validation"]
                if self.config["modules"]["submission"]:
                    self.stage("submission", "skipped", reason="required input check disabled")
                return data, "unexecuted"
            self.stage("input_check", "started")
            started = time.time()
            result = self.sandbox.validate_input(self.validators["input"]["code"], data)
            record["validation"] = result
            self.report["validation"]["input"] = result
            self.stage("input_check", result["status"], iteration=iteration)
            self.trace.event("input.check", {"draft": filename, "stdin": selected["stdin"]}, result, started=started)
            self.checkpoint()
            if result["status"] == "accept":
                return data, None
            if result["status"] != "reject":
                return None, "infrastructure_error" if result["status"] == "infrastructure_error" else "validator_failure"
            previous, rule = selected["stdin"], result["rule"]
        return None, "input_rejected"

    def process(self):
        self.prepare()
        data, status = self.candidate()
        if data is None:
            return status
        (self.path / "candidate.stdin").write_bytes(data)
        self.report["artifacts"]["candidate"] = "candidate.stdin"
        if status or not self.config["modules"]["submission"]:
            return "unexecuted"
        spec = self.validators["input"]["spec"]
        limits = {key: spec[key] for key in ("time_seconds", "memory_mib", "time_clause", "memory_clause")}
        self.stage("submission", "dispatching")
        # Commit the pending state before crossing the one-shot boundary. A hard stop
        # leaves an inspectable interruption; the CLI has no resume/replay path.
        self.report.update(status="interrupted", execution_count=None, submission_jobs=1)
        self.checkpoint()
        started = time.time()
        self.trace.event("sandbox.dispatch", {"stdin": "candidate.stdin", "source": "submission.cpp",
                                              "statement_limits": limits}, {"job": 1})
        result = self.sandbox.submit(self.source, data, limits, self.path)
        self.report.update(sandbox=result, execution_count=result["execution_count"])
        self.stage("submission", result["status"])
        streams = {}
        for file in ("compiler.stdout", "compiler.stderr", "program.stdout", "program.stderr"):
            if (self.path / file).is_file():
                self.report["artifacts"][file] = file
                streams[file] = stream_artifact(self.path / file)
        self.trace.event("sandbox.result", {"job": 1}, {**result, "streams": streams}, started=started)
        self.checkpoint()
        if result["status"] != "normal":
            return result["status"]
        if "output" not in self.validators:
            self.report["validation"]["output"] = {"status": "skipped", "reason": "disabled"}
            return "semantic_unknown"
        self.stage("output_check", "started")
        output = (self.path / "program.stdout").read_bytes()
        started = time.time()
        observed = self.sandbox.validate(self.validators["output"]["code"], data, output)
        self.report["validation"]["output"] = observed
        self.stage("output_check", observed["status"])
        self.trace.event("output.check", {"actual_stdout": "program.stdout", "candidate": "candidate.stdin",
                                         "stdout_sha256": hashlib.sha256(output).hexdigest()}, observed, started=started)
        return {"accept": "semantic_unknown", "reject": "structural_failure", "crash": "validator_failure",
                "infrastructure_error": "infrastructure_error"}[observed["status"]]

    def finish(self):
        try:
            status = self.process()
        except (Exception, KeyboardInterrupt) as error:
            if isinstance(error, ProviderError):
                status = "provider_error"
            elif isinstance(error, ResponseError):
                status = "malformed_response"
            elif isinstance(error, StageFailure):
                status = error.status
            elif isinstance(error, KeyboardInterrupt) or self.report["stages"]["submission"]["status"] == "dispatching":
                status = "interrupted"
            else:
                status = "infrastructure_error"
            detail = str(error) if isinstance(error, (ProviderError, ResponseError, StageFailure)) else type(error).__name__
            self.report["error"] = {"type": type(error).__name__, "detail": detail}
            for stage, info in self.report["stages"].items():
                if info["status"] in ("started", "dispatching"):
                    self.stage(stage, status, detail=detail)
        self.report.update(status=status, finished_at=time.time(),
                           local_failure=status in ("runtime_error", "contest_limit", "structural_failure"))
        self.trace.event("run.disposition", {"stages": self.report["stages"], "artifacts": self.report["artifacts"]},
                         {"status": status, "local_failure": self.report["local_failure"],
                          "execution_count": self.report["execution_count"]})
        self.checkpoint()
        self.report["trace"] = self.trace.finish(status)
        self.checkpoint()
        return self.report


def run(statement, source, config, state, *, agent_factory=Agents, sandbox_factory=Sandbox, trace_factory=Trace):
    check_config(config)
    return Run(statement, source, config, state, agent_factory, sandbox_factory, trace_factory).finish()
