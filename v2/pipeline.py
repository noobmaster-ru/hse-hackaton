"""Trusted orchestration. Only the input gate can dispatch a submission."""

from copy import deepcopy
import base64
import hashlib
import json
import math
import shutil
from pathlib import Path
import time
import uuid

from .contracts import statement_limits
from .generation import (PROFILES, STRATEGIES, STREAMS, candidate_card, feedback_snapshot,
                         generation_config, knowledge_config, round_record, source_diagnostics)
from .roles import Agents, ProviderError, ResponseError, VALIDATOR_VERSION
from .sandbox import Sandbox
from .trace import Trace
from .validators import StageFailure, accepted_validator, save_json


def stream_artifact(path):
    data = path.read_bytes()
    try:
        content, encoding = data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        content, encoding = base64.b64encode(data).decode("ascii"), "base64"
    return {"path": path.name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "encoding": encoding, "content": content}


def check_config(config):
    config = deepcopy(config)
    if not isinstance(config, dict):
        raise ValueError("Expected a profile object")
    config["generation"] = generation_config(config.get("generation", {
        "strategies": {"logic": True, "boundary": True}, "max_rounds": 3, "max_unique_inputs": 12}))
    if isinstance(config.get("sandbox"), dict):
        config["sandbox"].setdefault("generated_input_bytes", 1024 * 1024)
        config["sandbox"].setdefault("memory_mib", 2048)
    if isinstance(config.get("repairs"), dict):
        config["repairs"].setdefault("validator_response", 2)
    if "validator_review" not in config and isinstance(config.get("model_settings"), dict):
        initial = config["model_settings"].get("max_tokens")
        if type(initial) is int:
            config["validator_review"] = {"max_tokens": initial, "retry_max_tokens": max(16384, initial)}
    groups = {"modules": {"input_validation", "output_validation", "submission", "validator_cache"},
              "model_settings": {"temperature", "max_tokens", "timeout_seconds"},
              "repairs": {"input", "validator", "validator_response"},
              "validator_review": {"max_tokens", "retry_max_tokens"},
              "sandbox": {"image", "docker_timeout_seconds", "time_seconds", "memory_mib", "compile_seconds", "compile_memory_mib",
                          "validator_seconds", "validator_memory_mib", "pids", "output_bytes", "generated_input_bytes", "executable_bytes"},
              "tracing": {"enabled", "base_url", "timeout_seconds"}}
    required = {"agent_mode": "multi_agent", "provider": "openrouter",
                "api_type": "openai_chat_completions", "tool_calling": False,
                "model": "qwen/qwen3.6-27b"}
    if "knowledge" in config or config["generation"]["strategies"]["knowledge_guided"]:
        config["knowledge"] = knowledge_config(config.get("knowledge", {}))
    if config.keys() - {"knowledge"} != {*required, *groups, "generation", "prompt_version"}:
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
    for name in ("input", "validator", "validator_response"):
        value = config["repairs"][name]
        if type(value) is not int or not 0 <= value <= 8:
            raise ValueError(f"Invalid repair budget: {name}")
    for name in ("docker_timeout_seconds", "time_seconds", "memory_mib", "compile_seconds", "compile_memory_mib",
                 "validator_seconds", "validator_memory_mib", "pids", "output_bytes", "generated_input_bytes", "executable_bytes"):
        value = config["sandbox"][name]
        if type(value) not in (int, float) or not 0 < value <= 2**40:
            raise ValueError(f"Invalid sandbox limit: {name}")
    for key in ("output_bytes", "generated_input_bytes", "pids", "executable_bytes"):
        if type(config["sandbox"][key]) is not int:
            raise ValueError(f"Expected an integer for {key}")
    settings, tracing = config["model_settings"], config["tracing"]
    if type(settings["max_tokens"]) is not int or not 1 <= settings["max_tokens"] <= 131072:
        raise ValueError("Invalid model token limit")
    review = config["validator_review"]
    if any(type(limit) is not int for limit in review.values()) or not (
            1 <= review["max_tokens"] <= review["retry_max_tokens"] <= 131072):
        raise ValueError("Invalid validator review token limits")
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

    return config


class Run:
    def __init__(self, statement, source, config, state, agent_factory, sandbox_factory, trace_factory,
                 *, validator_factory=accepted_validator, knowledge_target=None):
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
        self.submission_build = None
        self.validators = {}
        self.validator_factory = validator_factory
        self.knowledge_target = knowledge_target
        self.knowledge = None
        self.report = {"run_id": run_id, "status": "started", "configuration": config,
                       "prompt_schema_sha256": VALIDATOR_VERSION,
                       "created_at": time.time(), "priority": None, "hypothesis": None,
                       "validation": {}, "validators": {}, "drafts": [], "sandbox": None,
                       "submission_jobs": 0, "execution_count": 0, "local_failure": False,
                       "stages": {}, "artifacts": {"log": "events.jsonl", "report": "report.json"},
                       "inputs": {}}
        self.seen = {}
        self.diagnostics = []
        self.call_number = 0
        self.draft_number = 0
        self.report.update(eligible_candidate_ids=[], selected_candidate_id=None, selected_status=None, judge_calls=0,
                           ordinary_builds=0, diagnostic_builds=0, feedback_calls=0, python_jobs=0,
                           materializations=[], rounds=[], strategies={},
                           unique_inputs=0, completed_executions=0)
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
        self.report["model_calls"] = self.agents.call_count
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
            accepted, cache = self.validator_factory(kind, self.statement, self.config, self.agents, self.sandbox,
                                                     self.trace, self.state / "cache")
            self.validators[kind] = accepted
            filename = f"{kind}-validator.json"
            save_json(self.path / filename, accepted)
            self.report["validators"][kind] = {"cache": cache, "artifact": filename}
            self.stage(name, "accepted", artifact=filename)
            self.checkpoint()

    def diagnostic_evidence(self):
        directory = self.path / "diagnostics"
        directory.mkdir()
        raw = {}
        profiles = {}
        self.report["diagnostics"] = {"profiles": profiles}
        for profile in PROFILES:
            started = time.time()
            self.report["diagnostic_builds"] += 1
            self.checkpoint()
            result = self.sandbox.diagnostic_build(self.source, profile, directory)
            profiles[profile] = result
            streams = {k: stream_artifact(directory / v) for k, v in result["artifacts"].items()}
            self.trace.event("gcc.build", {"strategy": "compiler_guided", "profile": profile},
                             {**result, "streams": streams}, started=started)
            if result["status"] == "infrastructure_error":
                raise StageFailure("infrastructure_error", f"{profile} unavailable")
            filename = result["artifacts"].get(profile + ".stderr")
            if filename:
                data = (directory / filename).read_bytes()
                try:
                    json.loads(data)
                except (ValueError, UnicodeError):
                    result["diagnostic_parse"] = "incomplete_or_invalid_json"
                else:
                    raw[profile] = data
        findings = source_diagnostics(raw)
        self.diagnostics = [item for item in findings if item["generation_eligible"]
                            and any(profiles[p]["status"] == "ok" for p in item["profiles"])]
        self.report["diagnostics"]["source_findings"] = findings
        self.report["diagnostics"]["selected"] = self.diagnostics
        if not self.diagnostics:
            reason = next((p["status"] for p in profiles.values() if p["status"] != "ok"),
                          "no_applicable_diagnostics")
            self.report["strategies"]["compiler_guided"].update(status="skipped", reason=reason)
        self.trace.event("gcc.selection", {"profiles": list(profiles)}, self.report["diagnostics"])

    def observe(self, record, data, directory):
        def event(name, inputs, outputs, started):
            self.trace.event(name, {"candidate_id": record["candidate_id"], **inputs}, outputs, started=started)

        if "input" not in self.validators:
            record.update(status="unexecuted", validation={"status": "skipped", "reason": "disabled"},
                          submission={"status": "skipped", "reason": "required input check disabled"})
            return
        started = time.time()
        observed = self.sandbox.validate_input(self.validators["input"]["code"], data)
        record["validation"] = observed
        self.stage("input_check", observed["status"])
        event("input.check", {"input": data, "sha256": record["sha256"]}, observed, started)
        if observed["status"] == "reject":
            record["status"] = "input_rejected"
            record["submission"]["reason"] = "input rejected"
            return
        if observed["status"] != "accept":
            record["status"] = "infrastructure_error" if observed["status"] == "infrastructure_error" else "validator_failure"
            raise StageFailure(record["status"], f"Input check failed for {record['candidate_id']}")
        if not self.config["modules"]["submission"]:
            record.update(status="unexecuted", submission={"status": "skipped", "reason": "disabled"})
            return
        spec = self.validators["input"]["spec"]
        limits = statement_limits(self.statement, spec)
        job = self.report["submission_jobs"] + 1
        self.stage("submission", "dispatching", candidate_id=record["candidate_id"])
        record.update(status="interrupted", submission_jobs=1, execution_count=None, submission={"status": "dispatching"})
        self.report.update(status="interrupted", execution_count=None, submission_jobs=job)
        save_json(directory / "result.json", record)
        self.checkpoint()
        started = time.time()
        event("sandbox.dispatch", {"input": record["path"], "sha256": record["sha256"], "statement_limits": limits},
              {"job": job}, started)
        if self.submission_build is None:
            build_dir = self.path / "builds" / "submission"
            build_dir.mkdir(parents=True)
            self.report["ordinary_builds"] += 1
            self.checkpoint()
            self.submission_build = self.sandbox.compile_program(self.source, build_dir)
            self.trace.event("sandbox.build", {"role": "submission"}, self.submission_build.report)
        result = self.sandbox.execute_program(self.submission_build, data, limits, directory)
        count = result["execution_count"]
        if count is not None:
            self.report["completed_executions"] += count
        self.report.update(status="collecting", execution_count=None if count is None else self.report["completed_executions"])
        record.update(sandbox=result, status=result["status"], execution_count=count, submission={"status": result["status"]})
        self.stage("submission", result["status"])
        streams = {}
        for name in STREAMS:
            path = (directory / result.get("artifacts", {}).get(name, name)).resolve()
            if path.is_file():
                record["artifacts"][name] = path.relative_to(self.path).as_posix()
                streams[name] = stream_artifact(path)
        event("sandbox.result", {"job": job}, {**result, "streams": streams}, started)
        self.checkpoint()
        if result["status"] in ("interrupted", "infrastructure_error"):
            raise StageFailure(result["status"], f"Submission job {job}: {result['status']}")
        if result["status"] != "normal":
            record["output_check"]["reason"] = result["status"]
            return
        if "output" not in self.validators:
            record.update(status="semantic_unknown", output_check={"status": "skipped", "reason": "disabled"})
            return
        started = time.time()
        output = (directory / "program.output").read_bytes()
        result = self.sandbox.validate(self.validators["output"]["code"], data, output)
        record["output_check"] = result
        self.stage("output_check", result["status"])
        event("output.check", {"output": output, "input_sha256": record["sha256"]}, result, started)
        record["status"] = {"accept": "semantic_unknown", "reject": "structural_failure",
                            "infrastructure_error": "infrastructure_error", "crash": "validator_failure"}[result["status"]]
        if record["status"] in ("infrastructure_error", "validator_failure"):
            raise StageFailure(record["status"], f"Output check failed for {record['candidate_id']}")

    def register(self, proposal, context):
        self.draft_number += 1
        origin = {**context, "draft_id": f"p{self.draft_number:04}", "hypothesis": proposal["hypothesis"]}
        for field in ("diagnostic_id", "pattern_id", "recipe_id"):
            if field in proposal:
                origin[field] = proposal[field]
        if "generator_code" in proposal:
            directory = self.path / "generation" / origin["draft_id"]
            directory.mkdir(parents=True)
            started = time.time()
            self.report["python_jobs"] += 1
            self.checkpoint()
            result, data = self.sandbox.materialize(proposal["generator_code"], directory)
            origin.update(target=proposal["target"], generator=(directory / "generator.py").relative_to(self.path).as_posix())
            result_path = directory / "result.json"
            save_json(result_path, result)
            self.report["materializations"].append({**origin, "status": result["status"],
                                                   "result_path": result_path.relative_to(self.path).as_posix()})
            streams = {k: stream_artifact(directory / v) for k, v in result["artifacts"].items()}
            self.trace.event("stress.materialize", {**origin, "code": proposal["generator_code"]},
                             {**result, "streams": streams}, started=started)
            if result["status"] == "infrastructure_error":
                raise StageFailure("infrastructure_error", "Stress materialization unavailable")
            if data is None:
                return None
        else:
            data = proposal["input"].encode()
        origin.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        if data in self.seen:
            if context["strategy"] == "knowledge_guided":
                self.knowledge.record(origin, "duplicate", first_candidate_id=self.seen[data])
            self.trace.event("candidate.duplicate", origin, {"first_candidate_id": self.seen[data]})
            return None
        cid = f"c{len(self.seen) + 1:04}"
        self.seen[data] = cid
        self.report["unique_inputs"] = len(self.seen)
        directory = self.path / "attempts" / cid
        directory.mkdir(parents=True)
        (directory / "input").write_bytes(data)
        record = {**origin, "candidate_id": cid, "path": f"attempts/{cid}/input",
                  "result_path": f"attempts/{cid}/result.json", "execution_count": 0, "submission_jobs": 0,
                  "submission": {"status": "skipped", "reason": "not dispatched"},
                  "output_check": {"status": "skipped", "reason": "submission did not run"}, "artifacts": {}}
        self.report["drafts"].append(record)
        self.trace.event("candidate.register", origin, {"candidate_id": cid, "path": record["path"]})
        try:
            self.observe(record, data, directory)
        finally:
            if context["strategy"] == "knowledge_guided":
                self.knowledge.record(origin, record.get("status", "interrupted"), candidate_id=cid,
                                      repaired="parent_id" in context)
            save_json(directory / "result.json", record)
            self.checkpoint()
        return record

    def proposals(self, strategy, number, snapshot, quota, parent=None):
        self.call_number += 1
        context = {"round": number, "strategy": strategy, "call_id": f"g{self.call_number:04}"}
        evidence = {"Prior round feedback": snapshot}
        ids = None
        if strategy == "compiler_guided":
            diagnostics = self.diagnostics if parent is None else [
                d for d in self.diagnostics if d["diagnostic_id"] == parent["diagnostic_id"]]
            evidence["Applicable GCC diagnostics"] = diagnostics
            ids = [d["diagnostic_id"] for d in diagnostics]
        if strategy == "stress":
            evidence["Maximum output bytes"] = self.config["sandbox"]["generated_input_bytes"]
        if parent:
            context["parent_id"] = parent["draft_id"]
            evidence["Rejected input rule"] = parent["validation"]["rule"]
            key = "Rejected generator code" if strategy == "stress" else "Rejected input"
            evidence[key] = (self.path / parent.get("generator", parent["path"])).read_bytes().decode()
            evidence["Original hypothesis"] = parent["hypothesis"]
        if strategy == "knowledge_guided":
            prepared = self.knowledge.prepare(self, context, quota, parent)
            if prepared is None:
                self.trace.event("generator.proposal", {**context, "quota": quota},
                                 {"count": 0, "status": "skipped",
                                  "reason": self.knowledge.report.get("reason", "no_applicable_bundle")})
                return []
            knowledge_evidence, bindings = prepared
            # Current observations already carry their actual submission stdout and provenance.
            evidence.pop("Prior round feedback")
            evidence.update(knowledge_evidence)
        self.report["strategies"][strategy]["calls"] += 1
        try:
            if strategy == "knowledge_guided":
                drafts, disposition = self.knowledge.generate(self, context, evidence, quota, bindings)
            else:
                drafts = self.agents.propose(STRATEGIES[strategy], self.statement, self.source, context,
                                             evidence, quota, ids)
                disposition = "proposed" if drafts else "abstained"
        except ResponseError as error:
            if strategy == "knowledge_guided":
                self.knowledge.record(context, "malformed_response")
            self.trace.event("generator.proposal", {**context, "quota": quota},
                             {"count": 0, "status": "malformed_response", "reason": str(error)})
            return []
        self.trace.event("generator.proposal", {**context, "quota": quota},
                         {"count": len(drafts), "status": disposition})
        return [record for draft in drafts if (record := self.register(draft, context)) is not None]

    def collect(self, active):
        cfg = self.config["generation"]
        cursor = 0
        records, comments = [], []
        for number in range(1, cfg["max_rounds"] + 1):
            remaining = cfg["max_unique_inputs"] - len(self.seen)
            rounds_left = cfg["max_rounds"] - number + 1
            quota = (remaining + rounds_left - 1) // rounds_left
            ceiling = len(self.seen) + quota
            snapshot = feedback_snapshot(records, comments)
            first = len(self.report["drafts"])
            order = active[cursor:] + active[:cursor]
            info = {"round": number, "quota": quota, "remaining_before": remaining, "calls": []}
            self.report["rounds"].append(info)
            self.trace.event("round.start", info, {"order": order, "snapshot": snapshot})
            rejects = []
            for index, strategy in enumerate(order):
                free = ceiling - len(self.seen)
                if not free:
                    break
                capacity = max(1, free - len(order[index + 1:]))
                slots = min(3, capacity) if strategy == "boundary" else 1
                if strategy == "knowledge_guided":
                    slots = min(self.config["knowledge"]["max_candidates_per_call"], capacity)
                info["calls"].append(strategy)
                originals = self.proposals(strategy, number, snapshot, slots)
                rejects.extend(d for d in originals if d["status"] == "input_rejected")
            if quota < len(active):
                cursor = (cursor + len(info["calls"])) % len(active)
            for original in rejects:
                parent = original
                for _ in range(self.config["repairs"]["input"]):
                    if len(self.seen) >= ceiling:
                        break
                    repaired = self.proposals(parent["strategy"], number, snapshot, 1, parent)
                    if not repaired or repaired[0]["status"] != "input_rejected":
                        break
                    parent = repaired[0]
            info["remaining_after"] = cfg["max_unique_inputs"] - len(self.seen)
            current = [round_record(self.path, d) for d in self.report["drafts"][first:]]
            records.extend(current)
            observations = feedback_snapshot(current, [])
            self.report["feedback_calls"] += 1
            self.checkpoint()
            try:
                comment = self.agents.round_feedback(self.statement, self.source, number, observations)
                info["feedback"] = {"status": "ok", "comment": comment}
                comments.append({"round": number, "comment": comment})
            except (ProviderError, ResponseError) as exc:
                info["feedback"] = {"status": "unavailable", "reason": str(exc)[:256]}
            self.trace.event("round.feedback", {"round": number, "observations": observations}, info["feedback"])
            self.trace.event("round.end", {"round": number}, info)
            self.checkpoint()
            if not info["remaining_after"]:
                return "unique_input_budget"
        return "max_rounds"

    def process(self):
        flags = self.config["generation"]["strategies"]
        self.report["strategies"] = {k: {"status": "enabled", "calls": 0} if v else
                                     {"status": "skipped", "reason": "disabled", "calls": 0} for k, v in flags.items()}
        self.trace.event("strategies.configured", flags, self.report["strategies"])
        if not any(flags.values()):
            self.report["stop_reason"] = "all_strategies_disabled"
            self.stage("generation", "skipped", reason="all_strategies_disabled")
            self.stage("selection", "skipped", reason="empty pool")
            return "no_candidate"
        self.prepare()
        if flags["compiler_guided"]:
            self.diagnostic_evidence()
        if flags["knowledge_guided"]:
            from .knowledge.strategy import KnowledgeStrategy
            self.report["knowledge"] = {}
            self.knowledge = KnowledgeStrategy(self.config["knowledge"], self.knowledge_target, self.report["knowledge"],
                                               self.statement, self.source)
            if self.knowledge.report["status"] == "skipped":
                self.report["strategies"]["knowledge_guided"].update(status="skipped", reason=self.knowledge.report["reason"])
            self.trace.event("knowledge.snapshot", {"usage_mode": self.config["knowledge"]["usage_mode"]},
                             self.report["knowledge"].copy())
        active = [k for k, s in self.report["strategies"].items() if s["status"] == "enabled"]
        self.stage("generation", "started")
        self.report["stop_reason"] = self.collect(active) if active else next(
            info["reason"] for name, info in self.report["strategies"].items() if flags[name])
        self.stage("generation", "completed", reason=self.report["stop_reason"])
        pool = {d["candidate_id"]: d for d in self.report["drafts"] if d["status"] != "input_rejected"}
        self.report["eligible_candidate_ids"] = list(pool)
        if not pool:
            self.stage("selection", "skipped", reason="empty pool")
            return "input_rejected" if self.seen else "no_candidate"
        self.stage("selection", "started")
        cards = [candidate_card(self.path, d) for d in pool.values()]
        self.report["judge_calls"] = 1
        self.checkpoint()
        selected = self.agents.select(self.statement, self.source, cards)
        if selected not in pool:
            raise ResponseError("Judge selected an unknown candidate")
        record = pool[selected]
        self.trace.event("judge.selection", {"eligible_candidate_ids": list(pool)}, {"selected_candidate_id": selected})
        self.stage("selection", "completed", selected_candidate_id=selected)
        selected_sandbox = record.get("sandbox")
        if selected_sandbox is not None:
            selected_sandbox = {**selected_sandbox, "artifacts": dict(record["artifacts"])}
        self.report.update(selected_candidate_id=selected, selected_status=record["status"], priority=1,
                           hypothesis=record["hypothesis"], sandbox=selected_sandbox,
                           validation={"input": record["validation"], "output": record["output_check"]})
        for stage, observation in (("input_check", record["validation"]), ("submission", record["submission"]),
                                   ("output_check", record["output_check"])):
            self.stage(stage, observation["status"], candidate_id=selected,
                       **{k: observation[k] for k in ("reason", "rule") if k in observation})
        for name, path in record["artifacts"].items():
            shutil.copyfile(self.path / path, self.path / name)
            self.report["artifacts"][name] = name
        pending = self.path / "candidate.input.tmp"
        shutil.copyfile(self.path / record["path"], pending)
        pending.replace(self.path / "candidate.input")
        self.report["artifacts"]["candidate"] = "candidate.input"
        self.trace.event("candidate.export", {"candidate_id": selected, "from": record["path"]},
                         {"path": "candidate.input", "sha256": record["sha256"], "bytes": record["bytes"]})
        return record["status"]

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
            self.report["stop_reason"] = status
            self.report["error"] = {"type": type(error).__name__, "detail": detail}
            for stage, info in self.report["stages"].items():
                if info["status"] in ("started", "dispatching"):
                    self.stage(stage, status, detail=detail)
        self.report.update(status=status, finished_at=time.time(),
                           local_failure=status in ("runtime_error", "contest_limit", "structural_failure"))
        self.trace.event("run.disposition", {"stages": self.report["stages"], "artifacts": self.report["artifacts"]},
                         {"status": status, "local_failure": self.report["local_failure"],
                          **{key: self.report[key] for key in ("execution_count", "submission_jobs", "python_jobs",
                              "ordinary_builds", "diagnostic_builds", "feedback_calls", "judge_calls",
                              "unique_inputs", "selected_candidate_id", "stop_reason")}})
        self.checkpoint()
        self.report["trace"] = self.trace.finish(status)
        self.checkpoint()
        return self.report


def run(statement, source, config, state, *, agent_factory=Agents, sandbox_factory=Sandbox, trace_factory=Trace,
        validator_factory=accepted_validator, knowledge_target=None):
    config = check_config(config)
    return Run(statement, source, config, state, agent_factory, sandbox_factory, trace_factory,
               validator_factory=validator_factory, knowledge_target=knowledge_target).finish()
