import json
import tempfile
import unittest
from pathlib import Path

try:
    from .qa_sample import evidence_errors, sample
    from .split import SplitIndex, record
except ImportError:
    from qa_sample import evidence_errors, sample
    from split import SplitIndex, record


def historical(case_id="C-synthetic"):
    return {"id": case_id, "problem": {"canonical_id": "codeforces:9999/A", "title": "Synthetic"},
            "submission": {"id": "1", "sha256": None}, "reference": {"sha256": None},
            "pattern_ids": ["P"], "recipe_ids": ["R"], "evidence_status": "source_confirmed",
            "bug": {"root_cause_status": "unknown"}, "counterexamples": [{"evidence_refs": ["local:fixture"]}],
            "provenance": [{"source_id": "test-only", "record_locator": "fixture1"}]}


class SplitTests(unittest.TestCase):
    def setUp(self):
        self.held = record("codeforces:555/D1", ["test:alias"], "D1. SAMPLE TITLE",
                           "synthetic", b"First  statement", [b"int  k;"], ["codeforces:111"])
        self.index = SplitIndex([self.held], ["codeforces:222/C"])

    def test_platform_scoped_ids_and_urls(self):
        for alias in ("codeforces:555D1", "cf:555:d1", "https://codeforces.com/contest/555/problem/D1"):
            self.assertEqual(self.index.match(alias), "excluded_problem_id")
        self.assertEqual(self.index.match("example:12", aliases=["test:alias"]), "excluded_problem_id")
        self.assertIsNone(self.index.match("other:555/D1"))
        self.assertIsNone(self.index.match("codeforces:555/D"))

    def test_title_and_bytes_quarantine(self):
        self.assertEqual(self.index.match("other:9", title=" Sample   Title "), "quarantine_title_match")
        self.assertEqual(self.index.match("other:9", statement=b"First\n statement"), "quarantine_fingerprint_match")
        self.assertEqual(self.index.match("other:9", code=b"int k;"), "quarantine_fingerprint_match")
        self.assertEqual(self.index.match("cf:222c"), "quarantine_title_match")
        self.assertIsNone(self.index.match("other:9", title="Different", statement="Some entirely different text"))

    def test_submission_scope(self):
        self.assertEqual(self.index.match("codeforces:556/D", submission_id=111), "excluded_submission_id")
        self.assertIsNone(self.index.match("other:556/D", submission_id=111))

    def test_additional_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main, supplement = root / "split.json", root / "additional.json"
            main.write_text(json.dumps({"problems": [self.held], "quarantine_ids": ["cf:111/A"]}))
            supplement.write_text(json.dumps(["other:407"]))
            extended = SplitIndex.load(main, supplement)
            self.assertEqual(extended.match("other:407"), "excluded_problem_id")
            self.assertEqual(extended.match("cf:111/A"), "quarantine_title_match")
            self.assertIsNone(SplitIndex.load(main).match("other:407"))


class AuditTests(unittest.TestCase):
    def test_source_confirmation_and_runtime_separate(self):
        case = historical()
        self.assertEqual(evidence_errors(case), [])
        case["evidence_status"] = "locally_reproduced"
        self.assertIn("missing_execution_configuration", evidence_errors(case))
        case["evidence_status"] = "verdict_only"
        self.assertIn("verdict_only_contains_counterexamples", evidence_errors(case))
        case["counterexamples"] = []
        self.assertEqual(evidence_errors(case), [])
        case["bug"]["root_cause_status"] = "demonstrated"
        self.assertIn("unsubstantiated_demonstrated_cause", evidence_errors(case))

    def test_missing_evidence(self):
        case = historical()
        case["counterexamples"] = []
        case["provenance"] = []
        self.assertCountEqual(evidence_errors(case), ["positive_evidence_without_case_example", "missing_provenance"])

    def test_deterministic_sampling_and_broken_backlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [historical(f"C-{i}") for i in range(8)]
            ids = [c["id"] for c in cases]
            (root / "excluded_problems.json").write_text('{"problems":[]}')
            (root / "patterns.jsonl").write_text(json.dumps({"id": "P", "algorithm_tags": ["dp"], "case_ids": ids}))
            (root / "recipes.jsonl").write_text(json.dumps({"id": "R", "case_ids": ids[1:]}))
            case_file = root / "cases.jsonl"
            case_file.write_text("\n".join(json.dumps(c) for c in cases))
            result = sample(root)
            self.assertEqual(result["error_counts"], {"unresolved_recipe_backlink": 1})
            self.assertEqual(result["sample_size"], 2)
            case_file.write_text("\n".join(json.dumps(c) for c in reversed(cases)))
            self.assertEqual(sample(root)["sample_case_ids"], result["sample_case_ids"])


if __name__ == "__main__":
    unittest.main()
