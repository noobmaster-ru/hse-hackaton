"""Run-local state for adapting retrieved mathematical patterns to a contest task."""
import hashlib
import json
import re
import time

from ..contracts import PROFILE_LIMITS
from ..generation import feedback_snapshot, round_record
from ..provider import ProviderError, ResponseError
from . import KnowledgeError, KnowledgeIndex


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def recoverable_provider_error(error):
    # OpenRouter exposes safe, bounded status messages; other failures follow normal fatal policy.
    message = str(error)
    return (message.startswith("OpenRouter connection failed (")
            or message == "OpenRouter stopped with content_filter"
            or re.search(r"^OpenRouter returned HTTP (?:408|413|429|5[0-9]{2})\b", message) is not None)


class KnowledgeStrategy:
    def __init__(self, settings, target, report, statement, source):
        self.settings = settings
        self.target = {k: v for k, v in (target or {}).items() if k in (
            "canonical_id", "aliases", "title", "normalized_statement_hash", "source_hash", "strict_benchmark")}
        self.report = report
        self.ranking = None
        self.presented = set()
        self.bundles = {}
        self.index = None
        report.update(profile_status="not_requested", profiler_calls=0, generator_calls=0,
                      rounds=[], presented_patterns=[], used_patterns=[], outcomes=[])
        try:
            self.index = KnowledgeIndex(settings)
            availability = self.index.target_status(statement, source, self.target)
            report.update(snapshot=self.index.metadata, target_availability=availability, status="ready")
            if not availability["eligible_patterns"]:
                reason = ("pre_extraction_target_holdout_unverified" if self.target.get("strict_benchmark")
                          and "pre_extraction_target_holdout_unverified" in availability["warnings"]
                          else "no_eligible_patterns")
                report.update(status="skipped", reason=reason)
        except KnowledgeError as exc:
            report.update(status="skipped", reason=str(exc)[:512])

    def rank(self, run):
        if self.ranking is not None:
            return
        started = time.monotonic()
        self.report["profiler_calls"] += 1
        profile = {key: [] for key in PROFILE_LIMITS}
        try:
            answer = run.agents.knowledge_profile(run.statement, run.source, compact(self.index.taxonomy))
        except (ProviderError, ResponseError) as exc:
            if isinstance(exc, ProviderError) and not recoverable_provider_error(exc):
                raise
            self.report.update(profile_status="raw_fallback", profile_reason=str(exc)[:256])
        else:
            profile = answer
            self.report["profile_status"] = "ok" if any(answer.values()) else "raw_fallback"
            if not any(answer.values()):
                self.report["profile_reason"] = "empty_profile"
        self.report["profiler_seconds"] = time.monotonic() - started
        started = time.monotonic()
        self.ranking = self.index.retrieve(profile, run.statement, run.source, self.target)
        rows = [{key: row[key] for key in ("pattern_id", "score", "components", "bm25_raw") if key in row}
                for row in self.ranking["ranking"]]
        self.report.update(profile=self.ranking["normalized_profile"], ranking=rows,
                           ranking_id=hashlib.sha256(compact(rows).encode()).hexdigest(),
                           retrieval_seconds=time.monotonic() - started,
                           excluded_counts=self.ranking["excluded_counts"], warnings=self.ranking["warnings"])
        run.trace.event("knowledge.retrieval", {"profile_status": self.report["profile_status"]},
                        {k: self.report[k] for k in ("ranking_id", "ranking", "excluded_counts", "warnings",
                                                     "retrieval_seconds")})

    def prepare(self, run, context, quota, parent):
        """Build one bounded, stateless model request or record why this slot was skipped."""
        if self.report["status"] == "skipped":
            return None
        try:
            self.rank(run)
            if parent:
                bundle = self.bundles[parent["bundle_id"]]
            else:
                bundle = self.index.bundle(self.ranking, self.presented, context["round"])
        except KnowledgeError as exc:
            self.report.update(status="skipped", reason=str(exc)[:512])
            return None
        self.report["rounds"].append({**context, "quota": quota, **{k: bundle[k] for k in (
            "pattern_ids", "case_ids", "recipe_ids", "bytes", "truncated", "dropped")}})
        if "provenance" in bundle:
            self.report["rounds"][-1]["provenance"] = bundle["provenance"]
        if not bundle["pattern_ids"]:
            self.report["rounds"][-1]["status"] = "no_applicable_bundle"
            return None
        data = compact(bundle["data"])
        if len(data.encode()) > self.settings["max_context_bytes"]:
            self.report.update(status="skipped", reason="Serialized bundle exceeds context cap")
            self.report["rounds"][-1]["status"] = "oversized_bundle"
            return None
        bundle_id = hashlib.sha256(data.encode()).hexdigest()
        context.update(bundle_id=bundle_id, ranking_id=self.report["ranking_id"])
        self.bundles[bundle_id] = bundle
        self.presented.update(bundle["pattern_ids"])
        self.report["presented_patterns"] = sorted(self.presented)
        self.report["rounds"][-1].update(status="presented", bundle_id=bundle_id, bytes=len(data.encode()))
        bindings = {p: [None, *(r for r in bundle["recipe_ids"] if p in bundle["recipe_patterns"][r])]
                    for p in bundle["pattern_ids"]}
        evidence = {"Retrieved Knowledge bundles": data, "Retrieval profile": self.report["profile"]}
        if parent:
            bindings = {parent["pattern_id"]: [parent["recipe_id"]]}
            evidence["Original pattern/recipe"] = {"pattern_id": parent["pattern_id"],
                                                   "recipe_id": parent["recipe_id"]}
        recent = [d for d in run.report["drafts"] if d["strategy"] == "knowledge_guided"][-6:]
        observations = [{**round_record(run.path, d), "pattern_id": d["pattern_id"], "recipe_id": d["recipe_id"]}
                        for d in recent]
        evidence["Observed Knowledge attempts"] = feedback_snapshot(observations, [], budget=8192)
        return evidence, bindings

    def generate(self, run, context, evidence, quota, bindings):
        self.report["generator_calls"] += 1
        try:
            drafts = run.agents.knowledge_candidates(run.statement, run.source, context, evidence, quota, bindings)
        except ProviderError as exc:
            if not recoverable_provider_error(exc):
                raise
            self.record(context, "provider_error", reason=str(exc)[:256])
            return [], "provider_error"
        if not drafts:
            self.record(context, "abstained")
        return drafts, "proposed" if drafts else "abstained"

    def record(self, origin, status, **fields):
        item = {key: origin[key] for key in ("draft_id", "pattern_id", "recipe_id", "bundle_id", "call_id")
                if key in origin}
        self.report["outcomes"].append({**item, "status": status, **fields})
        pattern = origin.get("pattern_id")
        used = self.report["used_patterns"]
        if pattern is not None and pattern not in used:
            used.append(pattern)
