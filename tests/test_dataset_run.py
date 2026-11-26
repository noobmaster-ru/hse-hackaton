"""Offline collector adapter tests. All streams belong to separate fixture job directories."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from v2.dataset_run import collect_entry


class DatasetRunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.run_dir = self.state / "runs" / "test-id"
        self.run_dir.mkdir(parents=True)
        self.config = {"sandbox": {}}
        self.report = {"run_id": "test-id", "execution_count": 1,
                       "artifacts": {}, "drafts": [], "validators": {}}
        self.pipeline = Mock(return_value=self.report)
        self.sandbox = Mock()
        self.factory = Mock(return_value=self.sandbox)

    def collect(self, statement="Full statement.\r\n", source="wrong C++", reference="reference C++"):
        return collect_entry(statement, source, reference, self.config, self.state,
                             pipeline_run=self.pipeline, sandbox_factory=self.factory)

    def draft(self, input, reason, *, final=True):
        name = f"draft-{len(self.report['drafts'])}.input"
        (self.run_dir / name).write_bytes(input)
        self.report["drafts"].append({"path": name, "hypothesis": reason,
                                      "validation": {"status": "accept" if final else "reject"}})
        if final:
            self.report["artifacts"]["candidate"] = "candidate.input"
            (self.run_dir / "candidate.input").write_bytes(input)

    def test_repaired_draft_owns_hypothesis_and_exact_bytes(self):
        self.draft(b"wrong", "Stale hypothesis.", final=False)
        final = b" 2\r\n1\t-3 \r\n"
        reason = "  A signed boundary may change the answer.  "
        self.draft(final, reason)
        self.report["hypothesis"] = "Stale top-level data for this fixture"
        self.report["artifacts"]["program.output"] = "program.output"
        (self.run_dir / "program.output").write_bytes(b"bad\r\n")
        limits = {"time_seconds": 0.5, "time_clause": "0.5 seconds",
                  "memory_mib": 128, "memory_clause": "128 MiB"}
        (self.run_dir / "accepted.json").write_text(json.dumps({"spec": {**limits, "rules": []}}))
        self.report["validators"]["input"] = {"artifact": "accepted.json"}

        def reference_job(source, input, supplied, workdir):
            self.assertEqual((source, input, supplied), ("reference C++", final, limits))
            self.assertEqual(workdir, self.run_dir / "reference")
            (workdir / "program.output").write_bytes(b"\xffcorrect\n")
            return {"status": "normal", "execution_count": 1, "artifacts": {"program.output": "program.output"}}

        self.sandbox.submit.side_effect = reference_job
        row = self.collect()
        self.pipeline.assert_called_once_with("Full statement.\r\n", "wrong C++", self.config, self.state)
        self.factory.assert_called_once_with(self.config)
        self.sandbox.submit.assert_called_once()
        self.assertEqual(row, {"statement": "Full statement.\r\n", "candidate_input": final.decode(),
                               "hypothesis": reason, "reference_output": b"\xffcorrect\n",
                               "submission_output": b"bad\r\n"})
        saved = json.loads((self.run_dir / "reference" / "report.json").read_bytes())
        self.assertEqual(saved["status"], "normal")

    def test_only_exported_candidate_reaches_reference(self):
        self.draft(b"rejected input", "Irrelevant.", final=False)
        (self.run_dir / "program.output").write_bytes(b"uncorrelated output")
        row = self.collect()
        self.assertEqual(row, {"statement": "Full statement.\r\n", "candidate_input": None,
                               "hypothesis": None, "reference_output": None, "submission_output": None})
        self.pipeline.assert_called_once()
        self.factory.assert_not_called()

    def test_archived_artifact_names_publish_current_fields(self):
        (self.run_dir / "candidate.stdin").write_bytes(b"3\r\n")
        (self.run_dir / "program.stdout").write_bytes(b"\xff")
        self.report["artifacts"] = {"candidate": "candidate.stdin", "program.stdout": "program.stdout"}
        self.report["drafts"] = [{"path": "candidate.stdin", "validation": {"status": "accept"},
                                  "hypothesis": "A boundary changes the result."}]
        row = self.collect(reference=None)
        self.assertEqual((row["candidate_input"], row["submission_output"]), ("3\r\n", b"\xff"))

    def test_missing_inputs(self):
        for statement, source in [(None, "wrong C++"), ("", None)]:
            row = self.collect(statement, source)
            self.assertEqual(row["statement"], statement)
            self.assertTrue(all(v is None for k, v in row.items() if k != "statement"))
        self.pipeline.assert_not_called()
        self.factory.assert_not_called()

    def test_empty_input_and_empty_or_unavailable_streams(self):
        self.draft(b"", "The program expects a token.")
        self.report["artifacts"]["program.output"] = "program.output"
        (self.run_dir / "program.output").write_bytes(b"")
        row = self.collect(reference=None)
        self.assertEqual((row["candidate_input"], row["submission_output"], row["reference_output"]), ("", b"", None))
        self.factory.assert_not_called()

    def test_failed_submission_can_have_successful_reference(self):
        self.draft(b"1", "Boundary.")
        self.report["execution_count"] = 0
        self.report["artifacts"]["program.output"] = "program.output"
        (self.run_dir / "program.output").write_bytes(b"")

        def empty_reference(source, input, supplied, workdir):
            self.assertEqual(supplied, {})
            (workdir / "program.output").write_bytes(b"")
            return {"status": "normal", "execution_count": 1, "artifacts": {"program.output": "program.output"}}

        self.sandbox.submit.side_effect = empty_reference
        row = self.collect()
        self.assertEqual((row["submission_output"], row["reference_output"]), (None, b""))
        self.pipeline.assert_called_once()
        self.sandbox.submit.assert_called_once()

    def test_reference_compiler_failure_keeps_submission(self):
        self.draft(b"1", "Boundary.")
        self.report["artifacts"]["program.output"] = "program.output"
        (self.run_dir / "program.output").write_bytes(b"\x00")
        self.sandbox.submit.return_value = {"status": "compile_error", "execution_count": 0, "artifacts": {}}
        row = self.collect()
        self.assertEqual((row["reference_output"], row["submission_output"]), (None, b"\x00"))
        self.assertEqual(json.loads((self.run_dir / "reference/report.json").read_bytes())["status"], "compile_error")

    def test_inconsistent_draft_pair_is_rejected(self):
        self.draft(b"original", "Original reason.")
        (self.run_dir / "candidate.input").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "inconsistent with its final draft"):
            self.collect()
        self.factory.assert_not_called()

    def test_runtime_failure_preserves_captured_prefix(self):
        self.draft(b"1", "Boundary.")

        def bounded_reference(source, input, supplied, workdir):
            (workdir / "program.output").write_bytes(b"prefix\xff")
            return {"status": "local_limit", "execution_count": 1, "artifacts": {"program.output": "program.output"}}

        self.sandbox.submit.side_effect = bounded_reference
        self.assertEqual(self.collect()["reference_output"], b"prefix\xff")
