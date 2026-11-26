import json
import os
from pathlib import Path
import tempfile
import unittest

from v2.dataset_io import load_manifest, write_jsonl


class DatasetIOTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.manifest = self.root / "manifest.json"
        self.output = self.root / "dataset.jsonl"

    def manifest_with(self, value):
        self.manifest.write_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"))

    def rows(self):
        return list(load_manifest(self.manifest, self.output))

    def test_relative_absolute_missing_and_duplicate_entries(self):
        statement = "\ufeffУсловие\r\n\r\n  "
        (self.root / "task.txt").write_bytes(statement.encode("utf-8"))
        cpp = self.root / "original.cpp"
        cpp.write_bytes(b"// comment\r\n")
        (self.root / "empty.cpp").write_bytes(b"")
        entry = {"statement": "task.txt", "submission": str(cpp), "reference": "empty.cpp",
                 "id": "external metadata"}
        self.manifest_with([entry, {"submission": None, "reference": "missing.cpp"}, entry])
        first, missing, last = self.rows()
        self.assertEqual((first.statement, first.submission, first.reference),
                         (statement, "// comment\r\n", ""))
        self.assertEqual((missing.statement, missing.submission, missing.reference), (None, None, None))
        self.assertEqual(first, last)

    def test_invalid_manifest_and_source(self):
        for value in ({}, [None], [{"statement": 0}], [{"submission": ""}]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.manifest_with(value)
                self.rows()
        (self.root / "bad.txt").write_bytes(b"\xff")
        self.manifest_with([{"statement": "bad.txt"}])
        with self.assertRaisesRegex(ValueError, "manifest entry 1 statement"):
            self.rows()

    def test_protect_direct_names_and_aliases_before_first_entry(self):
        self.manifest_with([{}, {"reference": self.output.name}])
        with self.assertRaisesRegex(ValueError, "aliases"):
            next(load_manifest(self.manifest, self.output))
        with self.assertRaisesRegex(ValueError, "aliases"):
            list(load_manifest(self.manifest, self.manifest))
        source = self.root / "input.cpp"
        source.write_bytes(b"source")
        self.manifest_with([{}, {"reference": source.name}])
        for create_alias in (lambda: self.output.symlink_to(source),
                             lambda: os.link(source, self.output)):
            create_alias()
            with self.assertRaisesRegex(ValueError, "aliases"):
                next(load_manifest(self.manifest, self.output))
            self.output.unlink()
        self.assertEqual(source.read_bytes(), b"source")

    def test_exact_keys_lines_whitespace_empty_missing_binary(self):
        statement = " \r\nстрока\n\t"
        first = dict(statement=statement, candidate_input="\r\n  ", hypothesis=" Keep \t",
                     reference_output="\ufeff\0ответ\r\n".encode(), submission_output=b"\xff\x00\x80")
        second = dict(statement="", candidate_input="", hypothesis="Empty input",
                      reference_output=None, submission_output=b"")
        write_jsonl(self.output, iter((first, second)))
        lines = self.output.read_bytes().split(b"\n")
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[-1], b"")
        a, b = map(json.loads, lines[:2])
        self.assertEqual(list(a), list(first))
        self.assertEqual(a, {**first, "reference_output": "\ufeff\0ответ\r\n",
                             "submission_output": {"encoding": "base64", "data": "/wCA"}})
        self.assertEqual(b, {**second, "submission_output": ""})

    def test_failed_publication_keeps_prior_output(self):
        row = dict(statement=None, candidate_input=None, hypothesis=None,
                   reference_output=None, submission_output=None)
        self.output.write_bytes(b"previous\n")

        def bad_rows():
            yield row
            yield {**row, "extra": "unexpected"}

        with self.assertRaises(ValueError):
            write_jsonl(self.output, bad_rows())
        self.assertEqual(self.output.read_bytes(), b"previous\n")
        self.assertEqual(set(self.root.iterdir()), {self.output})
        self.manifest_with([])
        write_jsonl(self.output, load_manifest(self.manifest, self.output))
        self.assertEqual(self.output.read_bytes(), b"")
