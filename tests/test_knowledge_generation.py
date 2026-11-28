"""Exercise Knowledge through the same model, validation, execution and export boundaries."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_generation import Box, Model, config
from test_pipeline import SOURCE, STATEMENT
from v2.contracts import PROFILE_LIMITS, parse
from v2.pipeline import check_config, run
from v2.provider import ProviderError, ResponseError
from v2.roles import Agents


PROFILE = {key: [] for key in PROFILE_LIMITS} | {"algorithm_tags": ["counting"]}


class PatternIndex:
    """Synthetic retrieval fixture; deliberately omits all target or historical solutions."""
    metadata = {"snapshot_id": "synthetic-test"}
    taxonomy = {"algorithms": ["counting"]}
    pattern_ids = ("P-count", "P-order")

    def __init__(self, settings):
        self.settings = settings
        self.queries = []

    def target_status(self, statement, source, target):
        return {"eligible_patterns": len(self.pattern_ids), "warnings": []}

    def retrieve(self, profile, statement, source, target):
        self.queries.append((profile, statement, source, target))
        return {"ranking": [{"pattern_id": p, "score": 1., "components": {"text": 1.}}
                            for p in self.pattern_ids], "normalized_profile": profile,
                "warnings": [], "excluded_counts": {}}

    def bundle(self, ranking, presented, number):
        ids = [p for p in self.pattern_ids if p not in presented]
        recipes = [p.replace("P-", "R-") for p in ids]
        data = {"bundles": [{"pattern": {"id": p, "name": "Synthetic mathematical pattern"},
                             "recipes": [{"id": r}], "cases": []} for p, r in zip(ids, recipes)]}
        return {"pattern_ids": ids, "case_ids": [], "recipe_ids": recipes, "truncated": False,
                "recipe_patterns": {r: [p] for p, r in zip(ids, recipes)}, "data": data,
                "bytes": len(json.dumps(data, separators=(",", ":")).encode()), "dropped": []}


def candidate(input_text, pattern="P-count", recipe=None):
    return {"input": input_text, "hypothesis": "Equal values may be counted twice.",
            "pattern_id": pattern, "recipe_id": recipe}


def batch(*items):
    return {"candidates": list(items)}


class KnowledgeGenerationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.problem_number = 0

    def execute(self, cfg, overrides=None, target=None, parser=None):
        self.model = Model({"knowledge_profile": lambda _: PROFILE,
                            "knowledge_guided": lambda _: batch(), **(overrides or {})})
        self.box = Box()
        self.problem_number += 1
        result = run(STATEMENT, SOURCE, cfg, self.state, problem_id=str(self.problem_number),
                     agent_factory=lambda c, t: Agents(c, t, self.model, parser),
                     sandbox_factory=lambda _: self.box, knowledge_target=target)
        self.directory = self.state / "runs" / result["run_id"]
        return result

    def requests(self, name):
        return [r for op, r in self.model.requests if op == name]

    def test_disabled_preserves_requests_and_does_not_load_index(self):
        cfg = config(["logic"], 1, 1)
        cfg["modules"]["validator_cache"] = False
        old = {**cfg, "generation": {**cfg["generation"], "strategies": {"logic": True, "boundary": False}}}
        with patch("v2.knowledge.strategy.KnowledgeIndex", side_effect=AssertionError("unwanted read")):
            old_result = self.execute(old)
            old_requests = list(self.model.requests)
            current = self.execute({**cfg, "knowledge": {"path": "does-not-exist"}})
            self.assertEqual(old_requests, self.model.requests)
            self.assertEqual(current["selected_status"], old_result["selected_status"])
            self.assertNotIn("knowledge", current)

    def test_config_validation_and_no_reserved_slot(self):
        cfg = config(["logic", "knowledge_guided"], 1, 1)
        for key, invalid in (("top_k_patterns", True), ("usage_mode", "any"), ("retrieval_mode", "vector"),
                             ("patterns_per_round", 16), ("max_candidates_per_call", 4),
                             ("max_context_bytes", 0), ("weights", {"text": 1}), ("path", []),
                             ("weights", dict.fromkeys(("algorithm", "problem", "data_structure", "text"), float("nan")))):
            with self.subTest(key=key, value=invalid), self.assertRaises(ValueError):
                check_config({**cfg, "knowledge": {key: invalid}})
        with patch("v2.knowledge.strategy.KnowledgeIndex", PatternIndex):
            result = self.execute(cfg)
        self.assertEqual(result["knowledge"]["profiler_calls"], 1)
        self.assertEqual(result["execution_count"], 2)
        self.assertEqual(len(self.requests("knowledge_guided")), 1)

    def test_missing_snapshot_skips_only_enabled_knowledge(self):
        for names in (["knowledge_guided"], ["knowledge_guided", "logic"]):
            cfg = config(names, 1, 2)
            cfg["knowledge"] = {"path": str(self.state / "absent")}
            result = self.execute(cfg)
            self.assertEqual(result["strategies"]["knowledge_guided"]["status"], "skipped")
            self.assertTrue(result["strategies"]["knowledge_guided"]["reason"])
            self.assertEqual(result["status"], "no_candidate" if len(names) == 1 else "semantic_unknown")
            self.assertEqual(self.requests("knowledge_profile"), [])

    def test_unverified_split_skips_both_model_calls_and_strips_offline_fields(self):
        target = {"strict_benchmark": True, "title": "Public task title", "reference": "private"}
        with patch("v2.knowledge.strategy.KnowledgeIndex", PatternIndex), patch.object(
                PatternIndex, "target_status",
                return_value={"eligible_patterns": 0, "warnings": ["pre_extraction_target_holdout_unverified"]}) as status:
            result = self.execute(config(["knowledge_guided"]), target=target)
        self.assertEqual(status.call_args.args[-1], {"strict_benchmark": True, "title": "Public task title"})
        self.assertEqual(result["stop_reason"], "pre_extraction_target_holdout_unverified")
        self.assertEqual(result["knowledge"]["profiler_calls"], 0)
        self.assertFalse(self.requests("knowledge_guided"))

    def test_stateless_rounds_quota_export_and_measured_stdout(self):
        cfg = config(["knowledge_guided"], 3, 6)
        answers = iter([batch(candidate("7\r\n", recipe="R-count")),
                        batch(candidate("9\n", "P-order", "R-order")), batch()])
        target = {"canonical_id": "synthetic:counting", "strict_benchmark": True,
                  "reference": "TARGET_REFERENCE_MUST_STAY_OFFLINE"}
        with patch("v2.knowledge.strategy.KnowledgeIndex", PatternIndex):
            result = self.execute(cfg, {"knowledge_guided": lambda _: next(answers)}, target)
        self.assertEqual(result["status"], "semantic_unknown", result.get("error"))
        self.assertEqual(result["knowledge"]["profiler_calls"], 1)
        self.assertEqual(result["knowledge"]["generator_calls"], 3)
        self.assertEqual([d["pattern_id"] for d in result["drafts"]], ["P-count", "P-order"])
        self.assertEqual([d["recipe_id"] for d in result["drafts"]], ["R-count", "R-order"])
        self.assertEqual(result["knowledge"]["used_patterns"], ["P-count", "P-order"])
        self.assertEqual(result["unique_inputs"], 2)
        self.assertEqual((self.directory / "candidate.input").read_bytes(), b"9\n")
        calls = self.requests("knowledge_guided")
        self.assertEqual([len(c["messages"]) for c in calls], [2, 2, 2])
        self.assertEqual(calls[0]["response_format"]["json_schema"]["schema"]["properties"]["candidates"]["maxItems"], 1)
        second = calls[1]["messages"][-1]["content"]
        for key in ("c0001", '"stdout"', "semantic_unknown", r"7\r\n", "P-order"):
            self.assertIn(key, second)
        for c in calls:
            self.assertEqual(c["messages"][1]["content"].count(SOURCE), 1)
        for op, request in self.model.requests:
            self.assertNotIn("TARGET_REFERENCE_MUST_STAY_OFFLINE", str(request))
            if op == "judge":
                self.assertNotIn("P-count", str(request))
            if op == "knowledge_profile":
                self.assertNotIn("P-count", str(request))

    def test_real_top_ten_are_in_every_request_and_last_card_can_be_selected(self):
        cfg = config(["knowledge_guided"], 2, 2)
        cfg["knowledge"] = {"path": "knowledge_trickybugs"}
        expected = None

        def choose_tenth(request):
            nonlocal expected
            prompt = request["messages"][-1]["content"]
            start = prompt.index("Retrieved Knowledge bundles (")
            data, _ = json.JSONDecoder().raw_decode(prompt[prompt.index("{", start):])
            cards = data["bundles"]
            ids = [card["pattern"]["id"] for card in cards]
            self.assertEqual(len(set(ids)), 10)
            self.assertTrue(all(card["cases"] and card["recipes"] for card in cards))
            fields = request["response_format"]["json_schema"]["schema"]["properties"]["candidates"]["items"]["properties"]
            self.assertEqual(fields["pattern_id"]["enum"], ids)
            if expected is not None:
                self.assertEqual(expected, ids)
                return batch()
            expected = ids
            return batch(candidate("7", ids[-1], cards[-1]["recipes"][0]["id"]))

        profile = {**PROFILE, "search_queries": ["integer division with remainder and a boundary comparison"]}
        result = self.execute(cfg, {"knowledge_profile": lambda _: profile, "knowledge_guided": choose_tenth})
        self.assertEqual(result["status"], "semantic_unknown", result.get("error"))
        knowledge = result["knowledge"]
        self.assertEqual(expected, [r["pattern_id"] for r in knowledge["ranking"][:10]])
        self.assertEqual(knowledge["generator_calls"], 2)
        self.assertEqual(knowledge["used_patterns"], [expected[-1]])
        self.assertEqual(len({r["bundle_id"] for r in knowledge["rounds"]}), 1)

    def test_repair_binds_exact_parent_and_deduplicates(self):
        cfg = config(["knowledge_guided"], 1, 3)
        cfg["repairs"]["input"] = 1
        for recipe, expected_jobs in (("R-count", 1), (None, 0)):
            answers = iter([batch(candidate("12", recipe="R-count")), batch(candidate("7", recipe=recipe))])
            with patch("v2.knowledge.strategy.KnowledgeIndex", PatternIndex):
                result = self.execute(cfg, {"knowledge_guided": lambda _: next(answers)})
            self.assertEqual(result["submission_jobs"], 2 * expected_jobs)
            repair = self.requests("knowledge_guided")[1]
            self.assertIn("Rejected input rule", repair["messages"][1]["content"])
            self.assertIn("Original hypothesis", repair["messages"][1]["content"])
            self.assertEqual(repair["response_format"]["json_schema"]["schema"]["properties"]["candidates"]["maxItems"], 1)
            self.assertEqual(result["drafts"][0]["status"], "input_rejected")
            if expected_jobs:
                self.assertEqual(result["drafts"][0]["bundle_id"], result["drafts"][1]["bundle_id"])
                self.assertEqual(result["drafts"][1]["parent_id"], result["drafts"][0]["draft_id"])
            else:
                self.assertIn("malformed_response", [o["status"] for o in result["knowledge"]["outcomes"]])
        cfg = config(["knowledge_guided", "logic"], 1, 2)
        with patch("v2.knowledge.strategy.KnowledgeIndex", PatternIndex):
            result = self.execute(cfg, {"knowledge_guided": lambda _: batch(candidate("02\r\n"))})
        self.assertEqual(result["submission_jobs"], 2)
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["unique_inputs"], 1)

    def test_profile_fallback_malformed_batch_and_exhaustion(self):
        cfg = config(["knowledge_guided"], 3, 3)
        cases = [batch(*(candidate(str(n)) for n in range(4))),
                 batch(candidate("2", "P-absent")), batch(candidate("2", recipe="R-order")),
                 batch({**candidate("2"), "script": "unused"})]
        for malformed in cases:
            with self.subTest(malformed=malformed), patch("v2.knowledge.strategy.KnowledgeIndex", PatternIndex):
                result = self.execute(cfg, {"knowledge_profile": lambda _: {"wrong_fields": []},
                                            "knowledge_guided": lambda _: malformed}, parser=parse)
                self.assertEqual(result["status"], "no_candidate", result.get("error"))
                self.assertEqual(result["knowledge"]["profile_status"], "raw_fallback")
                self.assertEqual(result["knowledge"]["profiler_calls"], 1)
                self.assertEqual(result["knowledge"]["generator_calls"], 3)
                self.assertEqual(result["submission_jobs"], 0)

    def test_recoverable_errors_are_local_and_global_auth_is_fatal(self):
        def failure(message):
            def respond(_):
                raise ProviderError(message)
            return respond

        cfg = config(["logic", "knowledge_guided"], 1, 2)
        with patch("v2.knowledge.strategy.KnowledgeIndex", PatternIndex):
            rate_limited = failure("OpenRouter returned HTTP 429, request_bytes=10, max_tokens=20")
            result = self.execute(cfg, {"knowledge_profile": rate_limited, "knowledge_guided": rate_limited})
            self.assertEqual(result["status"], "semantic_unknown")
            self.assertEqual(result["knowledge"]["profile_status"], "raw_fallback")
            self.assertEqual(result["knowledge"]["outcomes"][-1]["status"], "provider_error")
            self.assertEqual(result["knowledge"]["generator_calls"], 1)
            fatal = self.execute(cfg, {"knowledge_profile": failure("OpenRouter returned HTTP 401, invalid key")})
            self.assertEqual(fatal["status"], "provider_error")

    def test_strict_text_contracts(self):
        for bad in ({**PROFILE, "extra": []}, {**PROFILE, "code_signals": ["x"] * 9},
                    {**PROFILE, "problem_tags": ["one\ntwo"]}, {**PROFILE, "search_queries": ["x" * 201]}):
            with self.assertRaises(ResponseError):
                parse(json.dumps(bad), "knowledge_profile", STATEMENT)
        for entries in ([candidate("7"), candidate("7")], [candidate(123)],
                        [{**candidate("7"), "hypothesis": "Many\nlines."}],
                        [candidate("é" * 32769)], [candidate("7")] * 4):
            with self.assertRaises(ResponseError):
                parse(json.dumps(batch(*entries)), "knowledge_guided", STATEMENT)
