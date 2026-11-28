"""Exercise two real episode boundaries on different legitimate inputs to the same programs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from harness.runtime.config import ROOT
from tests.fixtures.episode_cli import prepare_episode_example


@unittest.skipUnless(os.getenv("V3_DOCKER_TESTS") == "1", "requires Linux Docker and cgroup v2")
class EpisodeDocker(unittest.TestCase):
    def test_restart_and_disabled_control_through_cli_and_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            for enabled in (False, True):
                with self.subTest(enabled=enabled):
                    directory = Path(tmp) / str(enabled)
                    dataset, config = prepare_episode_example(directory, enabled)
                    subprocess.run([sys.executable, "-I", str(ROOT/"tests/fixtures/episode_cli.py"),
                                    "--llm", "openrouter-coder-next", "--dataset", str(dataset), "--config", str(config),
                                    "--runs-dir", str(directory/"runs"), "--max-calls", "24", "--max-cases-per-task", "3"],
                                   check=True, cwd=directory, capture_output=True, timeout=150)
                    run, = (directory/"runs").iterdir()
                    batch = json.loads((run/"result.json").read_bytes())
                    task = batch["tasks"]["extrema"]
                    self.assertEqual(task["executed_pairs"], 2)
                    self.assertLessEqual(task["llm_calls"], 24)
                    self.assertEqual(task["locally_verified_pairs"], int(enabled))
                    if not enabled:
                        self.assertEqual(task["unique_inputs"], 1)
                        self.assertEqual(task["agent"]["summary_calls"], 0)
                        continue
                    self.assertEqual(task["unique_inputs"], 3)
                    self.assertEqual(task["reference_executions"], 3)
                    self.assertEqual(task["agent"]["summary_calls"], 2)
                    self.assertEqual(task["agent"]["summary_fallbacks"], 0)
                    self.assertEqual(task["solutions"]["extrema-a"]["status"], "inconclusive")
                    self.assertEqual(task["solutions"]["extrema-b"]["failure_type"], "wrong_answer")
                    taskdir = run / "tasks/extrema"
                    metas = [json.loads(p.read_bytes()) for p in sorted(taskdir.glob("agent/calls/*/metadata.json"))]
                    self.assertEqual([r["call_id"] for r in metas], list(range(1,len(metas)+1)))
                    self.assertEqual(len({r["episode_id"] for r in metas if r["request_kind"] == "search"}), 3)
                    subprocess.run([sys.executable,"-I",str(ROOT/"acceptance/recheck_harness.py"),
                                    "--run",str(run),"--dataset",str(dataset),"--out",str(directory/"audit")],
                                   check=True, capture_output=True, timeout=120)
                    audited = json.loads((directory/"audit/result.json").read_bytes())
                    self.assertEqual((audited["status"],audited["model_calls"]),("reproduced",0))
