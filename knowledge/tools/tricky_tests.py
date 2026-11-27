"""Regression fixtures for TrickyBugs ingestion and the four independent replay oracles."""

import json
import tempfile
import unittest
from pathlib import Path

from split import SplitIndex, digest
from tricky_import import scan
from tricky_replay import oracle


class ImportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"
        self.task = self.root / "problems" / "synthetic"
        for name in ("additional_test_cases", "buggy_programs/python", "reference_programs"):
            (self.task / name).mkdir(parents=True)
        (self.task / "problem_description.txt").write_bytes(b"synthetic fixture")
        (self.task / "buggy_programs/python/example.py").write_bytes(b"fixture program")
        (self.task / "reference_programs/example.cpp").write_bytes(b"reference fixture")
        (self.task / "additional_test_cases/test0.in").write_bytes(b"1\n")
        (self.task / "additional_test_cases/test0.out").write_bytes(b"0\n")

    def build(self, name, rows=()):
        (self.task / "metainfo.json").write_text(json.dumps({
            "pid": self.task.name, "URL": "https://atcoder.jp/contests/synthetic/tasks/synthetic",
            "test_program_mapping": {name:["example.py"]}}))
        scan(self.root, SplitIndex(rows), self.out)
        return [json.loads(row) for row in (self.out/"cases.jsonl").read_text().splitlines()]

    def test_missing_mapping_is_not_guessed_from_numbered_file(self):
        self.assertEqual(self.build("test.in"), [])
        error = json.loads((self.out/"errors.jsonl").read_bytes())
        self.assertEqual(error["reason"], "missing_mapped_test_file")

    def test_fingerprint_of_reference_excludes_whole_problem(self):
        rows = [{"problem_id":"local:holdout","code_sha256":[digest(b"reference fixture")]}]
        self.assertEqual(self.build("test0.in", rows), [])
        self.assertEqual(json.loads((self.out/"stats.json").read_bytes())["counts"]["excluded_submissions"], 1)

    def test_mapping_does_not_prove_input_validity_or_failure_mode(self):
        case, = self.build("test0.in")
        test, = case["counterexamples"]
        self.assertEqual(case["evidence_status"], "source_confirmed")
        self.assertEqual(test["input_validity_status"], "unverified")
        self.assertIsNone(test["actual_stdout"])
        self.assertEqual(test["failure_mode"], "unspecified")

    def test_parent_mapping_rejected(self):
        with self.assertRaises(ValueError):
            self.build("../test0.in")


class ReplayTest(unittest.TestCase):
    def test_valid_shapes_and_boundary_values(self):
        self.assertEqual(oracle("atcoder:abc100_d", b"2 1\n-10000000000 +0 0\n0 0 6\n"), "10000000000")
        self.assertEqual(oracle("atcoder:abc097_b", b"1\n"), "1")
        self.assertEqual(oracle("atcoder:abc044_b", b"aabb\n"), "Yes")
        self.assertEqual(oracle("atcoder:abc042_a", b"7 5 5\n"), "YES")

    def test_invalid_shape_domain_or_alphabet(self):
        for task, data in [
            ("abc100_d", b"1 1\n0 0\n1\n"), ("abc100_d", b"1 1\n10000000001 0 0\n"),
            ("abc097_b", b"1_0\n"), ("abc044_b", b"aa\nbb\n"), ("abc042_a", b"0 5 7\n")
        ]:
            with self.subTest(task=task, data=data), self.assertRaises(ValueError):
                oracle("atcoder:" + task, data)


if __name__ == "__main__":
    unittest.main()
