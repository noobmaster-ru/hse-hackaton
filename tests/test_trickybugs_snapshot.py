"""Exercise the shipped, source-exclusive snapshot through public retrieval APIs."""
import json
from pathlib import Path
import unittest

from v2.knowledge import KnowledgeIndex, load_snapshot
from v2.knowledge.loader import KnowledgeError
from v2.pipeline import check_config

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "knowledge_trickybugs"


class TrickyBugsSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = check_config(json.loads((ROOT / "profile-trickybugs.json").read_bytes()))
        cls.index = KnowledgeIndex(cfg["knowledge"])
        cls.snapshot = load_snapshot(SNAPSHOT)

    def test_entire_shard_has_reachable_cards(self):
        s = self.snapshot
        self.assertEqual(len(s.cases), 2219)
        self.assertEqual(len({c["problem"]["canonical_id"] for c in s.cases.values()}), 229)
        self.assertEqual({src["source_id"] for c in s.cases.values() for src in c["provenance"]}, {"trickybugs"})
        self.assertEqual(set(s.cases), {cid for p in s.patterns.values() for cid in p["case_ids"]})
        self.assertTrue(all(c["archive_observation"] and c["recipe_ids"] for c in s.cases.values()))
        with self.assertRaises(KnowledgeError):
            load_snapshot(SNAPSHOT, "contest")

    def test_uncurated_case_contributes_searchable_statement_terms(self):
        result = self.index.retrieve({"search_queries": ["dice doubles"]}, "", "")
        bundle = self.index.bundle(result, set(), 1)
        block = bundle["data"]["bundles"][0]
        self.assertEqual(block["pattern"]["knowledge_status"], "hypothesis")
        self.assertEqual(block["cases"][0]["root_cause_status"], "unknown")
        self.assertTrue(block["recipes"][0]["construction_steps"])
        case = self.snapshot.cases[block["cases"][0]["id"]]
        self.assertEqual(case["problem"]["canonical_id"], "atcoder:abc179_b")
        self.assertNotIn("stdin_locator", json.dumps(block))

    def test_matching_problem_excluded_before_scoring_children(self):
        c = next(iter(self.snapshot.cases.values()))
        task = c["problem"]["canonical_id"]
        hits = self.index.retrieve({"search_queries":["equal fields integer boundary"]}, "", "", {"canonical_id":task})
        self.assertGreater(hits["excluded_counts"]["cases"], 0)
        for hit in hits["ranking"]:
            for child in hit["cases"]:
                self.assertNotEqual(self.snapshot.cases[child["id"]]["problem"]["canonical_id"], task)
        self.assertFalse(self.index.retrieve({}, "new unseen task", "", {"strict_benchmark": True})["ranking"])
        held = (ROOT / "acceptance/1423B/statement.txt").read_text()
        self.assertGreater(self.index.target_status(held, "", {"strict_benchmark": True})["eligible_patterns"], 0)

    def test_frozen_profiles_and_actual_archival_context(self):
        probes = [json.loads(l) for l in (ROOT/"experiments/knowledge/queries.jsonl").read_text().splitlines()]
        tested = 0
        for q in probes:
            expected = set(q["relevant"]) & self.snapshot.patterns.keys()
            if expected:
                ranking = self.index.retrieve(q["profile"], "", "")
                bundle = self.index.bundle(ranking, set(), 1)
                self.assertTrue(expected.intersection(bundle["pattern_ids"]), q["id"])
                self.assertTrue(bundle["data"]["bundles"][0]["cases"][0]["archive_observation"])
                tested += 1
        self.assertEqual(tested, 4)
