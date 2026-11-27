"""Offline tests on original, synthetic arithmetic and graph cards."""
import concurrent.futures
import copy
import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from v2.knowledge import KnowledgeError, KnowledgeIndex, load_snapshot
from v2.knowledge.loader import encode, group_digest
from v2.knowledge.retrieval import BM25, tokens


def sha(data):
    return hashlib.sha256(data).hexdigest()


def profile(**values):
    return {**dict.fromkeys(("algorithm_tags", "problem_tags", "data_structure_tags", "input_structure_tags",
                             "search_queries", "code_signals"), []), **values}


def synthetic_group(slug, alg, topic, structure, signal):
    pid, cid, rid = [prefix + "-" + slug for prefix in "PCR"]
    pattern = dict(schema_version=1, id=pid, name=signal, category="algorithmic", algorithm_tags=[alg],
                   problem_tags=[topic], data_structure_tags=[structure], aliases=[], description=signal,
                   wrong_assumption=signal, code_signals=[signal], preconditions=["Independent choices exist"],
                   trigger_conditions=["Distinct legal values"], non_applicable_when=["singularirrelevantword"],
                   failure_modes=["WA"], attack_summary=signal, case_ids=[cid], recipe_ids=[rid],
                   support={"case_count": 1, "verified_case_count": 0}, knowledge_status="hypothesis")
    case = dict(schema_version=1, id=cid, evidence_status="verdict_only", pattern_ids=[pid], recipe_ids=[rid],
                problem=dict(canonical_id="atcoder:" + slug, aliases=["fixture:" + slug], title="Task " + slug,
                             summary=signal, tags=[topic], constraints=[], input_structure=structure,
                             output_semantics=None, statement_artifact="/not/opened", statement_sha256=sha(slug.encode())),
                submission=dict(id=slug, language="cpp", verdict="WA", sha256=sha(("source" + slug).encode()), source_artifact="/not/opened"),
                reference=dict(relation="missing", verdict=None, sha256=None, source_artifact="/not/opened"),
                bug=dict(summary=signal, mechanism=signal, wrong_assumption=signal, wrong_code_excerpt="PRIVATE CODE",
                         correct_code_excerpt=None, root_cause_status="hypothesis", generalization=signal),
                counterexamples=[], provenance=[dict(source_id="trickybugs", record_locator="PRIVATE LOCATOR",
                                                     license_status="metadata_and_derived_only")])
    recipe = dict(schema_version=1, id=rid, name=signal, pattern_ids=[pid], case_ids=[cid],
                  input_structure_tags=[structure], preconditions=["Two values"], parameters=[],
                  construction_steps=[signal], validity_constraints=["Stay in range"], variants=[],
                  non_applicable_when=["One value"], expected_effect=signal, verification_hint="Count by hand",
                  pseudocode="PRIVATE PSEUDOCODE", knowledge_status="hypothesis")
    return pattern, case, recipe


class Corpus:
    def __init__(self, root):
        self.root = root
        rows = [synthetic_group(*args) for args in (
            ("greedy", "greedy", "optimization", "graph", "Irreversible local choices"),
            ("dp", "dynamic_programming", "optimization", "matrix", "Truncated reachable frontier"),
            ("count", "arithmetic", "count", "sequence", "Ordinary division after modular reduction"))]
        self.ps, self.cs, self.rs = ({r[i]["id"]: r[i] for r in rows} for i in range(3))
        self.files = {}
        self.excluded = {"schema_version": 1, "quarantine_ids": [], "problems": []}
        self.sources = {"schema_version": 1, "competition_use": "unconfirmed",
                        "sources": [dict(source_id="trickybugs", license="derived metadata")]}
        self.tax = {"schema_version": 1, "tags": {}, "algorithm_tag_aliases": {"dp": "dynamic_programming"}}

    def write(self):
        rows = {"patterns": self.ps, "cases": self.cs, "recipes": self.rs}
        files = {k + ".jsonl": "".join(encode(r) + "\n" for r in rs.values()).encode() for k, rs in rows.items()}
        files.update({name: encode(v).encode() for name, v in (("taxonomy.json", self.tax),
                     ("sources.json", self.sources), ("excluded_problems.json", self.excluded))})
        files.update(self.files)
        for name, content in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        manifest = dict(schema_version=1, build_id="synthetic-only", status="research_only",
                        counts={k: len(v) for k, v in rows.items()}, split="excluded_problems.json",
                        files={k: {"bytes": len(v), "sha256": sha(v)} for k, v in files.items()})
        (self.root / "manifest.json").write_text(encode(manifest))

    def approved(self):
        return frozenset(group_digest(p, self.cs, self.rs) for p in self.ps.values())


class RetrievalTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.corpus = Corpus(self.root)
        self.corpus.write()
        # Reviewed synthetic fixture only. The public loader has no trust override.
        self.approval = patch("v2.knowledge.loader.REVIEWED_GROUPS", self.corpus.approved())
        self.approval.start()
        self.addCleanup(self.approval.stop)

    def index(self, **settings):
        return KnowledgeIndex({"path": str(self.root), **settings})

    def test_bm25_formula_normalization_and_empty_documents(self):
        self.assertTrue({"priority", "queue", "priority_queue", "long_long", "int64", "9", "no"} <=
                        set(tokens("priorityQueue PRIORITY_queue long-long int64 ９ no")))
        self.assertEqual(tokens("Binary-Search"), tokens("binary_search"))
        search = BM25({"b": "gcd", "a": "gcd gcd", "c": ""})
        scores = search.score(["gcd", "gcd", "absent"])
        idf = math.log1p((3 - 2 + 0.5) / (2 + 0.5))
        self.assertAlmostEqual(scores["a"], idf * 2 * 2.5 / (2 + 1.5 * (.25 + .75 * 2)))
        self.assertAlmostEqual(scores["b"], idf)
        self.assertEqual(BM25({}).score(["x"]), {})
        self.assertEqual(BM25({"b": ""}).score(["x"]), {})
        self.assertEqual(search.score([]), {})

    def test_problem_and_algorithm_are_distinct_and_modes_are_real(self):
        q = profile(algorithm_tags=["GREEDY"], problem_tags=["optimization"], search_queries=["reachable frontier"])
        for mode, first in [("tags_only", "P-greedy"), ("bm25_only", "P-dp")]:
            with self.subTest(mode=mode):
                row = self.index(retrieval_mode=mode).retrieve(q, "", "")["ranking"][0]
                self.assertEqual(row["pattern_id"], first)
        idx = self.index()
        result = idx.retrieve(profile(algorithm_tags=["dP", "worddp", "unknown-tag"]), "", "")
        self.assertEqual(result["normalized_profile"]["algorithm_tags"], ["dynamic_programming"])
        self.assertEqual(result["normalized_profile"]["unknown_tags"], ["unknown_tag", "worddp"])
        self.assertEqual(result["ranking"][0]["pattern_id"], "P-dp")
        q = profile(algorithm_tags=["greedy"], search_queries=["ordinary division after modular reduction"])
        self.assertIn("P-count", [r["pattern_id"] for r in idx.retrieve(q, "", "")["ranking"]])
        self.assertFalse(idx.retrieve(profile(search_queries=["singularirrelevantword"]), "", "")["ranking"])
        self.assertFalse(idx.retrieve(profile(), "unmatchedword", "otherword")["ranking"])
        self.assertEqual(idx.retrieve(profile(), "frontier", "")["ranking"][0]["pattern_id"], "P-dp")

    def test_active_weights_without_penalizing_missing_queries(self):
        idx = self.index()
        q = profile(algorithm_tags=["GREEDY"], problem_tags=["COUNT"], search_queries=["Irreversible"])
        r = idx.retrieve(q, "", "")["ranking"][0]
        self.assertEqual(r["components"]["data_structure"], 0)
        self.assertAlmostEqual(r["score"], (.35 + .35) / (.35 + .15 + .35))
        idx = self.index(retrieval_mode="tags_only")
        self.assertEqual(idx.retrieve(profile(algorithm_tags=["GREEDY"]), "", "")["ranking"][0]["score"], 1.0)
        self.assertFalse(idx.retrieve(profile(search_queries=["Irreversible"]), "", "")["ranking"])

    def test_tie_order_and_concurrent_reuse(self):
        def call(_):
            return self.index(retrieval_mode="tags_only").retrieve(profile(problem_tags=["optimization"]), "", "")["ranking"]
        with concurrent.futures.ThreadPoolExecutor(5) as workers:
            runs = list(workers.map(call, range(12)))
        self.assertTrue(all(run == runs[0] for run in runs))
        self.assertEqual([r["pattern_id"] for r in runs[0]], ["P-dp", "P-greedy"])
        a = load_snapshot(self.root)
        self.assertIs(a, load_snapshot(self.root))
        with self.assertRaises(TypeError):
            a.cases["C-dp"]["bug"]["summary"] = "changed"
        self.corpus.ps = dict(reversed(list(self.corpus.ps.items())))
        self.corpus.write()
        self.assertIsNot(a, load_snapshot(self.root))
        self.assertEqual(call(0), runs[0])
        (self.root / "cases.jsonl").write_bytes(b"changed")
        with self.assertRaisesRegex(KnowledgeError, "checksum"):
            load_snapshot(self.root)
        self.assertEqual(a.cases["C-dp"]["bug"]["summary"], "Truncated reachable frontier")

    def test_excludes_case_alias_title_hash_source_and_aggregate(self):
        idx = self.index()
        q = profile(search_queries=["frontier"])
        for statement, source, target in [
            ("", "", {"canonical_id": "atcoder:dp"}), ("", "", {"aliases": ["fixture:dp"]}),
            ("dp", "", {}), ("", "sourcedp", {}), ("", "", {"title": "A - Task dp"}),
            ("", "", {"normalized_statement_hash": sha(b"dp")}), ("", "", {"source_hash": sha(b"sourcedp")})]:
            with self.subTest(target=target, statement=statement, source=source):
                out = idx.retrieve(q, statement, source, target)
                self.assertEqual(out["ranking"], [])
                self.assertEqual(out["excluded_counts"], {"patterns": 1, "cases": 1, "recipes": 1})
        # Bare task slug on its own has no platform; it cannot identify a problem.
        self.assertTrue(idx.retrieve(q, "", "", {"canonical_id": "dp"})["ranking"])
        self.corpus.excluded["quarantine_ids"] = ["fixture:dp"]
        self.corpus.write()
        self.assertFalse(self.index().retrieve(q, "", "")["ranking"])

    def test_provenance_and_trust_before_indexing(self):
        self.corpus.cs["C-dp"]["provenance"][0]["license_status"] = "unknown"
        self.corpus.rs["R-count"]["construction_steps"] = ["Externally edited text"]
        self.corpus.write()
        # Even a reviewed case is not licensed by a neighboring case.
        with patch("v2.knowledge.loader.REVIEWED_GROUPS", self.corpus.approved()):
            snap = load_snapshot(self.root)
            self.assertNotIn("P-dp", snap.patterns)
        # With initial content attestations, substituting a child invalidates the group.
        self.corpus.write()
        snap = load_snapshot(self.root)
        self.assertNotIn("R-count", snap.recipes)
        self.assertNotIn("P-count", snap.patterns)
        self.assertEqual(set(snap.patterns), {"P-greedy"})
        with self.assertRaisesRegex(KnowledgeError, "usage not authorized"):
            self.index(usage_mode="contest")

    def test_strict_split_requires_verified_build_and_actual_content(self):
        statement = "Distinct  words"
        row = {"problem_id": "atcoder:held", "aliases": ["fixture:other"],
               "statement_normalized_sha256": [sha(b"Distinct words")]}
        self.corpus.excluded["problems"] = [row]
        self.corpus.write()
        target = {"canonical_id": "atcoder:held", "strict_benchmark": True}
        q = profile(algorithm_tags=["greedy"])
        self.assertFalse(self.index().retrieve(q, statement, "", target)["ranking"])
        proof = b"synthetic checked build metadata"
        (self.root / "reports").mkdir()
        (self.root / "reports/BUILD_REPORT.md").write_bytes(proof)
        with patch("v2.knowledge.loader.SPLIT_EVIDENCE", (sha((self.root / "manifest.json").read_bytes()), sha(proof))):
            idx = self.index()
            self.assertEqual(idx.target_status(statement, "", target)["eligible_patterns"], 3)
            for changes in ({}, {"title": statement}, {"normalized_statement_hash": sha(b"Distinct words")}):
                self.assertFalse(idx.retrieve(q, "Other content", "", {**target, **changes})["ranking"])
            self.assertFalse(idx.retrieve(q, statement, "", {**target, "canonical_id": "atcoder:other"})["ranking"])

    def test_child_selection_evidence_and_unrelated_cards(self):
        c = copy.deepcopy(self.corpus.cs["C-dp"])
        c.update(id="C-dp-second", evidence_status="locally_reproduced", recipe_ids=[])
        c["bug"]["root_cause_status"] = "supported"
        c["counterexamples"] = [dict(stdin="PRIVATE INPUT", expected_stdout="PRIVATE ANSWER", actual_stdout="PRIVATE OUTPUT",
                                     failure_mode="WA", verification_status="locally_reproduced",
                                     input_validity_status="validated", comparison_method="exact", evidence_refs=[])]
        self.corpus.cs[c["id"]] = c
        self.corpus.ps["P-dp"]["case_ids"].append(c["id"])
        self.corpus.ps["P-dp"]["support"].update(case_count=2, verified_case_count=1)
        self.corpus.write()
        with patch("v2.knowledge.loader.REVIEWED_GROUPS", self.corpus.approved()):
            idx = self.index()
            r = idx.retrieve(profile(algorithm_tags=["dp"]), "", "")
            b = idx.bundle(r, [], 1)
            self.assertEqual(b["case_ids"], ["C-dp-second"])
            self.assertEqual(b["recipe_patterns"], {"R-dp": ["P-dp"]})
            contents = encode(b["data"])
            self.assertNotIn("PRIVATE", contents)
            case = b["data"]["bundles"][0]["cases"][0]
            self.assertEqual((case["evidence_status"], case["root_cause_status"]), ("locally_reproduced", "supported"))
            self.assertEqual(r["ranking"][0]["cases"][0]["selection"], "linked_evidence_fallback")
            self.assertEqual(set(x["id"] for x in r["ranking"][0]["recipes"]), {"R-dp"})

    def test_context_budget_unicode_fallback_and_rotation(self):
        self.corpus.ps["P-dp"]["preconditions"] = ["число" * 180]
        self.corpus.write()
        with patch("v2.knowledge.loader.REVIEWED_GROUPS", self.corpus.approved()):
            idx = self.index(max_context_bytes=600, patterns_per_round=1)
            r = idx.retrieve(profile(problem_tags=["optimization"]), "", "")
            b = idx.bundle(r, [], 1)
            self.assertEqual(b["pattern_ids"], ["P-greedy"])
            self.assertEqual(b["dropped"][0]["id"], "P-dp")
            self.assertTrue(b["truncated"])
            self.assertLessEqual(b["bytes"], 600)
            self.assertEqual(b["bytes"], len(encode(b["data"]).encode()))
            self.assertEqual(b["recipe_ids"], [])
            self.assertTrue(b["data"]["bundles"][0]["pattern"]["non_applicable_when"])
            self.assertFalse(idx.bundle(r, b["pattern_ids"], 2)["pattern_ids"])
            idx = self.index(patterns_per_round=1, cases_per_pattern=0, recipes_per_pattern=0)
            b1 = idx.bundle(r, [], 1)
            self.assertEqual(b1["pattern_ids"], ["P-dp"])
            b2 = idx.bundle(r, b1["pattern_ids"], 2)
            self.assertEqual(b2["pattern_ids"], ["P-greedy"])
            self.assertFalse(b2["case_ids"] or b2["recipe_ids"])

    def test_no_links_duplicates_malformed_wrong_schema_and_empty(self):
        row = self.corpus.ps["P-dp"]
        for line in [encode(row) + "\n" + encode(row), "{", encode({**row, "schema_version": True}),
                     encode({**row, "case_ids": ["C-missing"]}), encode({**row, "aliases": [3]})]:
            with self.subTest(line=line[:30]):
                self.corpus.files["patterns.jsonl"] = (line + "\n").encode()
                self.corpus.write()
                with self.assertRaises(KnowledgeError):
                    load_snapshot(self.root)
        self.corpus.files.clear()
        self.corpus.ps["P-dp"]["recipe_ids"] = []
        self.corpus.write()
        with self.assertRaisesRegex(KnowledgeError, "inconsistent relation"):
            load_snapshot(self.root)
        for rows in (self.corpus.ps, self.corpus.cs, self.corpus.rs):
            rows.clear()
        self.corpus.write()
        idx = self.index()
        self.assertIn("no_approved_patterns", idx.retrieve(profile(), "", "")["warnings"])

    def test_manifest_path_and_version(self):
        path = self.root / "manifest.json"
        original = json.loads(path.read_text())
        for mutate in (lambda m: m.update(schema_version=2),
                       lambda m: m["files"].update({"../some-file": {}}),
                       lambda m: m["counts"].update(patterns=True)):
            manifest = copy.deepcopy(original)
            mutate(manifest)
            path.write_text(encode(manifest))
            with self.assertRaises(KnowledgeError):
                load_snapshot(self.root)
