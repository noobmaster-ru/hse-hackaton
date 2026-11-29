"""Replay the exact evidence of an offline batch through the public audit entry point."""
from contextlib import redirect_stdout
from functools import partial
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from acceptance.recheck_harness import audit
from harness import batch
from harness.agent import run_agent
from harness.engine import ExperimentEngine
from harness.generated import ExperimentTools
from tests.fixtures.session import (CHECKER, CORRECT, GENERATOR, FixtureBox, REFERENCE, STATEMENT, SUBMISSION,
                                    compare_outputs, scripted_provider)
from tests.test_harness_agent import QueueProvider, answer, call


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dataset = self.root / "dataset"
        self.task = self.dataset / "p"
        self.task.mkdir(parents=True)
        for name, data in (("statement.md", STATEMENT.encode()), ("p-correct.py", REFERENCE),
                           ("p-bad.py", SUBMISSION), ("p-good.py", CORRECT)):
            (self.task / name).write_bytes(data)
        config = self.root / "settings.json"
        config.write_text(json.dumps({"model": {"request_interval_seconds": 0}}))
        runs = self.root / "runs"
        provider = scripted_provider("p-bad")
        with patch.object(batch, "ExperimentEngine", partial(ExperimentEngine, factory=FixtureBox)), \
             patch.object(batch, "ExperimentTools", partial(ExperimentTools, factory=FixtureBox)), \
             patch.object(batch, "run_agent", partial(run_agent, provider=provider)), redirect_stdout(io.StringIO()):
            result = batch.main(["--dataset", str(self.dataset), "--config", str(config), "--llm", "hse-coder-next",
                                 "--max-calls", "6", "--runs-dir", str(runs)])
        self.assertEqual(result, 0)
        self.run, = runs.iterdir()
        self.evidence = self.run / "tasks/p"
        self.info = json.loads((self.run / "result.json").read_bytes())
        self.assertEqual(self.info["coverage"]["verified"], 1)
        self.assertEqual(len(provider.requests), 6)

    def replay(self, output_name):
        # A future change must not turn audit into another model call or generator run.
        with patch("harness.agent.timed_request", side_effect=AssertionError("unexpected model request")), \
             patch.object(ExperimentEngine, "test_inputs", side_effect=AssertionError("unexpected generation")):
            return audit(self.run, self.dataset, self.root / output_name, factory=FixtureBox)

    def test_exact_saved_checker_and_witness(self):
        result = self.replay("reproduced")
        self.assertEqual((result["status"], result["model_calls"]), ("reproduced", 0))
        replayed = result["tasks"]["p"]
        self.assertEqual(set(replayed), {"p-bad"})
        self.assertEqual(replayed["p-bad"]["observed"], ["wrong_answer"])
        original = (self.evidence / "solutions/p-bad/final_counterexample.in").read_bytes()
        self.assertEqual((self.root / "reproduced/p/replays/p-bad/input.in").read_bytes(), original)
        self.assertFalse((self.root / "reproduced/p/observations").exists())

    def test_revision_replay_keeps_native_provenance_with_an_independent_requested_batch(self):
        loose = CHECKER.replace("1 <= len(word) <= 50", "1 <= len(word)")
        self.assertNotEqual(loose, CHECKER)
        class RevisionBox(FixtureBox):
            def perform(self, phase, role, language, data):
                if phase == "build" and repr(loose).encode() in data:
                    from harness.runtime.sandbox import Execution
                    self.programs[role] = {"validate_input": lambda stdin: bool(stdin.strip()),
                                           "compare_outputs": compare_outputs}
                    return Execution("success")
                return super().perform(phase, role, language, data)

        provider = QueueProvider(
            answer(call("generate", "run_generator", {"seed": 0, "count": 1, "python_code": GENERATOR})),
            answer(call("initial", "verify_candidates", {"python_code": loose})),
            answer(call("revise", "verify_candidates", {"candidate_ids": ["missing"], "python_code": CHECKER,
                                                         "revision_reason": "Enforce the 50-letter upper bound."})))
        runs = self.root / "revision-runs"
        with patch.object(batch, "ExperimentEngine", partial(ExperimentEngine, factory=RevisionBox)), \
             patch.object(batch, "ExperimentTools", partial(ExperimentTools, factory=RevisionBox)), \
             patch.object(batch, "run_agent", partial(run_agent, provider=provider)), redirect_stdout(io.StringIO()):
            result = batch.main(["--dataset", str(self.dataset), "--config", str(self.root / "settings.json"),
                                 "--llm", "hse-coder-next", "--max-calls", "3", "--runs-dir", str(runs)])
        self.assertEqual(result, 0)
        run, = runs.iterdir()
        folder = run / "tasks/p"
        selected = json.loads((folder / "result.json").read_bytes())["solutions"]["p-bad"]
        attempt = json.loads((folder / selected["verification"]).read_bytes())
        group = json.loads((folder / attempt["group"]).read_bytes())
        self.assertEqual(group["candidate_ids"], ["missing"])
        self.assertEqual(group["revision_status"], "activated")
        self.assertEqual(audit(run, self.dataset, self.root / "replayed-revision", factory=RevisionBox)["status"],
                         "reproduced")
        prior = folder / group["replay_from"][selected["candidate_id"]]
        prior.write_text(json.dumps({**json.loads(prior.read_bytes()), "verified": False}))
        with self.assertRaisesRegex(ValueError, "provenance mismatch"):
            audit(run, self.dataset, self.root / "tampered-revision", factory=RevisionBox)

    def test_changed_statement_sources_or_limits_refuse_replay(self):
        for i, (name, edited) in enumerate((("statement.md", STATEMENT.replace("Read", "Accept").encode()),
                                            ("statement.md", STATEMENT.replace("64 MiB", "65 MiB").encode()),
                                            ("p-correct.py", REFERENCE + b"# new source\n"),
                                            ("p-bad.py", CORRECT))):
            with self.subTest(name=name, revision=i):
                file = self.task / name
                original = file.read_bytes()
                file.write_bytes(edited)
                try:
                    with self.assertRaisesRegex(ValueError, "revision_mismatch"):
                        self.replay(f"revision-{i}")
                finally:
                    file.write_bytes(original)

    def test_tampered_artifacts_rejected(self):
        row = self.info["tasks"]["p"]["solutions"]["p-bad"]
        summary = self.evidence / row["verification"]
        manifest = json.loads(summary.read_bytes())
        candidate = json.loads((self.evidence / f"candidates/{row['candidate_id']}.json").read_bytes())
        generator = (self.evidence / candidate["call_origin"]["generator_manifest"]).parent
        group = self.evidence / manifest["group"]
        verification_group = json.loads(group.read_bytes())
        checker_manifest = (self.evidence / manifest["checker"]).parent / "manifest.json"
        checker_record = json.loads(checker_manifest.read_bytes())
        # This witness reused a checker supplied in a different physical request.
        self.assertNotEqual(checker_record["origin"]["call_id"], manifest["origin"]["call_id"])
        for i, (path, replacement) in enumerate((
            (self.evidence / manifest["checker"], b"# substituted checker"),
            (checker_manifest, json.dumps({**checker_record, "sha256": "invalid"}).encode()),
            (group, json.dumps({**verification_group, "candidate_ids": []}).encode()),
            (summary.parent / "1/submission/stdout.txt", b"substitute"),
            (self.evidence / f"observations/{row['case_id']}/reference/stderr.txt", b"substitute"),
            (generator / "source.py", b"# substituted generator"),
            (generator / "1/stdout", b'["altered"]'),
            (summary, json.dumps({**manifest, "verified": False}).encode()),
            (self.evidence / "input/p-bad.py", b"unrecorded source"),
            (self.evidence / row["artifact"], b"changed-input\n"),
            (summary.parent / "1/input.txt", b"changed-replay\n"),
        )):
            with self.subTest(artifact=path.name, index=i):
                original = path.read_bytes()
                path.write_bytes(replacement)
                try:
                    with self.assertRaisesRegex(ValueError, "mismatch|differs"):
                        self.replay(f"tampered-{i}")
                finally:
                    path.write_bytes(original)
