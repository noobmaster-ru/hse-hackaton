"""Trusted orchestration for a single target and its contest reference."""

import base64
import hashlib
import json
import shutil
from pathlib import Path
import time
import uuid

from .config import check_config
from .contracts import statement_limits
from .generation import PROFILES, STRATEGIES, candidate_card, source_diagnostics
from .roles import Agents, ProviderError, ResponseError, VALIDATOR_VERSION
from .language import Language
from .search import COMPARISONS, observation, search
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


class Run:
    def __init__(self, statement, source, config, state, agent_factory, sandbox_factory, trace_factory,
                 *, validator_factory=accepted_validator, knowledge_target=None, language=Language.CPP,
                 reference=None, reference_language=Language.CPP, target_id="target", problem_id=None,
                 peers=None, comparison="unknown"):
        self.state = Path(state).resolve()
        run_id = uuid.uuid4().hex
        self.path = self.state / "runs" / run_id
        self.path.mkdir(parents=True, mode=0o700)
        self.config = config
        self.statement = statement
        self.source = source
        self.reference = reference
        self.reference_language = Language(reference_language)
        self.target_id, self.peers, self.comparison = target_id, peers or {}, comparison
        if target_id in self.peers or comparison not in COMPARISONS:
            raise ValueError("Invalid target or comparison rule")
        self.sandbox_factory = sandbox_factory
        self.language = Language(language)
        self.trace = trace_factory(run_id, self.path, config)
        self.agents = agent_factory(config, self.trace)
        self.sandbox = sandbox_factory(config)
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
        self.diagnostics = []
        self.report.update(eligible_candidate_ids=[], selected_candidate_id=None, selected_status=None, judge_calls=0,
                           ordinary_builds=0, diagnostic_builds=0, feedback_calls=0, python_jobs=0,
                           materializations=[], rounds=[], strategies={},
                           unique_inputs=0, completed_executions=0)
        self.report.update(target_id=target_id, problem_id=problem_id, comparison_rule=comparison, peer_ids=list(self.peers))
        for name, value, filename in (("statement", statement, "statement.txt"), ("submission", source, f"submission.{self.language.value}"),
                                      ("reference", reference, f"reference.{self.reference_language.value}")):
            if value is None:
                continue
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
        self.report["provider_retries"] = getattr(self.agents, "retry_count", 0)
        self.report["model_calls"] = self.agents.call_count
        save_json(self.path / "report.json", self.report)

    def stage(self, name, status, **details):
        self.report["stages"][name] = {"status": status, **details}

    def prepare(self):
        for kind in ("input", "output"):
            if not self.config["modules"][kind + "_validation"]:
                continue
            name = kind + "_validator"
            if kind == "output" and not self.config["modules"]["submission"]:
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

    def ask(self, strategy, context, evidence, quota, parent=None):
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
                return [], "no_applicable_bundle"
            knowledge_evidence, bindings = prepared
            # Keep the addressed reply alongside the retrieved examples.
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
            return [], "malformed_response"
        self.trace.event("generator.proposal", {**context, "quota": quota},
                         {"count": len(drafts), "status": disposition})
        return drafts, disposition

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
        self.limits = statement_limits(self.statement, self.validators.get("input", {}).get("spec"))
        if flags["differential"] and (not self.peers or self.reference is None):
            self.report["strategies"]["differential"].update(status="skipped", reason=(
                "no_peer_submissions" if not self.peers else "missing_reference"))
        if flags["compiler_guided"]:
            if self.language == Language.CPP:
                self.diagnostic_evidence()
            else:
                self.report["strategies"]["compiler_guided"].update(status="skipped", reason="requires_cpp")
        if flags["knowledge_guided"]:
            from .knowledge.strategy import KnowledgeStrategy
            self.report["knowledge"] = {}
            self.knowledge = KnowledgeStrategy(self.config["knowledge"], self.knowledge_target, self.report["knowledge"],
                                               self.statement, self.source)
            self.knowledge.prepare_bundle(self)
            if self.knowledge.report["status"] == "skipped":
                self.report["strategies"]["knowledge_guided"].update(status="skipped", reason=self.knowledge.report["reason"])
            self.trace.event("knowledge.snapshot", {"usage_mode": self.config["knowledge"]["usage_mode"]},
                             self.report["knowledge"].copy())
        active = [k for k, s in self.report["strategies"].items() if s["status"] == "enabled"]
        self.stage("generation", "started")
        self.report["stop_reason"] = search(self, active) if active else next(
            info["reason"] for name, info in self.report["strategies"].items() if flags[name])
        self.stage("generation", "completed", reason=self.report["stop_reason"])
        pool = {d["candidate_id"]: d for d in self.report["drafts"] if d["status"] not in ("input_rejected", "validator_failure")}
        self.report["eligible_candidate_ids"] = list(pool)
        if not pool:
            self.stage("selection", "skipped", reason="empty pool")
            return self.report["drafts"][-1]["status"] if self.report["drafts"] else "no_candidate"
        self.stage("selection", "started")
        confirmed = {cid: d for cid, d in pool.items() if d["comparison"]["verdict"] == "confirmed"}
        selection = confirmed or pool
        cards = [dict(candidate_card(self.path, d), comparison=d["comparison"],
                      reference_result=observation(self.path, d["reference"]) if d["reference"] else None)
                 for d in selection.values()]
        self.report["judge_calls"] = 1
        self.checkpoint()
        selected = self.agents.select(self.statement, self.source, cards)
        if selected not in selection:
            raise ResponseError("Judge selected an unknown candidate")
        record = pool[selected]
        self.trace.event("judge.selection", {"eligible_candidate_ids": list(pool)}, {"selected_candidate_id": selected})
        self.stage("selection", "completed", selected_candidate_id=selected)
        selected_sandbox = record.get("sandbox")
        if selected_sandbox is not None:
            selected_sandbox = {**selected_sandbox, "artifacts": dict(record["artifacts"])}
        self.report.update(error_confirmation=record["error_confirmation"], selected_comparison=record["comparison"], selected_candidate_id=selected, selected_status=record["status"], priority=1,
                           hypothesis=record["hypothesis"], sandbox=selected_sandbox,
                           validation={"input": record["validation"], "output": record["output_check"]})
        for stage, outcome in (("input_check", record["validation"]), ("submission", record["submission"]),
                                   ("output_check", record["output_check"])):
            self.stage(stage, outcome["status"], candidate_id=selected,
                       **{k: outcome[k] for k in ("reason", "rule") if k in outcome})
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
                           local_failure=status in ("output_mismatch", "runtime_error", "contest_limit", "structural_failure"))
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
        validator_factory=accepted_validator, knowledge_target=None, language=Language.CPP,
        reference=None, reference_language=Language.CPP, target_id="target", problem_id=None,
        peers=None, comparison="unknown"):
    config = check_config(config)
    return Run(statement, source, config, state, agent_factory, sandbox_factory, trace_factory,
               validator_factory=validator_factory, knowledge_target=knowledge_target, language=language,
               reference=reference, reference_language=reference_language, target_id=target_id, problem_id=problem_id,
               peers=peers, comparison=comparison).finish()
