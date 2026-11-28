import json
from hashlib import sha256
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.runtime.config import ROOT, configuration
from harness.dataset import KNOWN_STATEMENTS, TaskSet


class StatementRevisions(unittest.TestCase):
    def test_both_reviewed_euclid_statements_choose_same_semantics(self):
        original = "0b6786afc24eba52caaf4cb1970e7133ef9731e1a25ed6a134c376ea7669a72a"
        updated = "6f6b2f52695c2370d57d246b758b021dba0c8c84470162d82405b9933c5401f8"
        self.assertEqual((KNOWN_STATEMENTS[original], KNOWN_STATEMENTS[updated]), ("2", "2"))

    def test_load_uses_supplied_statement_for_limits_and_identity(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / "2"
            directory.mkdir()
            (directory / "2-1.py").write_text("print(2)")
            (directory / "2-correct.py").write_text("print(1)")
            config = configuration(ROOT / "config.json")
            for raw, expected in (("2", 2.0), ("1,5", 1.5)):
                statement = f"Лимиты первого этапа: {raw} секунды CPU, 256 МиБ памяти.\nSynthetic task."
                (directory / "statement.md").write_text(statement)
                task = TaskSet.load(directory, config)
                self.assertEqual(task.statement.decode(), statement)
                self.assertEqual(task.limits["cpu"]["effective"], expected)
                self.assertEqual(task.limits["cpu"]["source"], "statement")
                self.assertEqual(task.limits["memory"]["effective"], 256 * 2**20)
                self.assertIsNone(task.contract_id)

    def test_other_reviewed_revision_excludes_its_observations(self):
        from harness.prior import prior_coverage
        from harness.runtime.artifacts import Artifacts
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "2"
            directory.mkdir()
            (directory / "2-correct.py").write_text("print(1)")
            (directory / "2-1.py").write_text("print(0)")
            old, new = b"Time limit: 2 s", b"Time limit: 1.5 s"
            (directory / "statement.md").write_bytes(old)
            cfg = configuration(ROOT / "config.json")
            files = Artifacts(root / "archive/tasks/2")
            TaskSet.load(directory, cfg).save(files)
            files.json("result.json", {"solutions": {"2-1": {"matches": 123}}})
            (directory / "statement.md").write_bytes(new)
            with patch.dict(KNOWN_STATEMENTS, {sha256(v).hexdigest(): "2" for v in (old, new)}):
                stage, = prior_coverage([root / "archive"], TaskSet.load(directory, cfg))
            self.assertEqual(stage["status"], "previous_statement_revision_skipped")
            self.assertNotIn("matches", json.dumps(stage))
            with self.assertRaisesRegex(ValueError, "Previous run does not match"):
                prior_coverage([root / "archive"], TaskSet.load(directory, cfg))
