import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from harness.dataset import TaskSet
from harness.runtime.artifacts import Artifacts


class TaskLoading(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = self.root / "example-id"
        self.task.mkdir()
        self.statement = self.task / "statement.md"
        self.source = self.task / "example-id-variant_a.py"
        self.statement.write_bytes(b"Echo a label.\nTime limit: 0.5 s\nMemory limit: 48 MiB\n")
        (self.task / "example-id-correct.py").write_bytes(b"print(input())\n")
        self.source.write_bytes(b"print(input())\n")

    def test_saved_bytes_and_hashes_identify_each_revision(self):
        task = TaskSet.load(self.task, {})
        files = Artifacts(self.root / "artifacts")
        task.save(files)
        manifest = json.loads((files.root / "task.json").read_bytes())
        self.assertEqual(manifest, task.identity())
        self.assertEqual(manifest["limits"]["cpu"]["effective"], .5)
        self.assertEqual(manifest["reference"]["sha256"], hashlib.sha256(task.reference.source).hexdigest())
        sid, = manifest["solutions"]
        self.assertEqual((files.root / f"input/{sid}.py").read_bytes(), self.source.read_bytes())
        self.statement.write_bytes(self.statement.read_bytes().replace(b"0.5", b"0.25"))
        self.source.write_text("print('updated')\n")
        updated = TaskSet.load(self.task, {}).identity()
        self.assertNotEqual(manifest["submissions"][sid]["sha256"], updated["submissions"][sid]["sha256"])
        self.assertNotEqual(manifest["statement_sha256"], updated["statement_sha256"])
        self.assertEqual(updated["limits"]["cpu"]["effective"], .25)

    def test_input_cannot_alias_an_external_artifact(self):
        archive = self.root / "unrelated"
        archive.write_text("marker")
        self.source.unlink()
        self.source.symlink_to(archive)
        with self.assertRaisesRegex(ValueError, "regular task file"):
            TaskSet.load(self.task, {})
        alias = self.root / "alias"
        alias.symlink_to(self.task, target_is_directory=True)
        with self.assertRaises(ValueError):
            TaskSet.load(alias, {})
