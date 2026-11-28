"""Exercise the generator request, actual GCC diagnostics and Docker execution together."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from test_generation import Model, config
from test_pipeline import ROOT
from v2.contracts import statement_limits
from v2.generation import feedback_snapshot, stream_view
from v2.pipeline import run
from v2.provider import ProviderError
from v2.roles import Agents
from v2.sandbox import Sandbox


STATEMENT = "Time Limit: 2 sec / Memory Limit: 976 MiB\nRead an integer from -1 to 2. Print 1 if it is less than two, else 0."
SOURCE = """#include <cstdio>
#warning ordinary-build-evidence
int main() {
    int x;
    unsigned bound = 2;
    if (std::scanf("%d", &x) == 1) std::printf("%d\\n", x < bound);
}
"""
COMMENT = "c0002 printed 0 for -1. Does the unsigned comparison change the ordering at zero?"


def request_block(request, label):
    text = request["messages"][-1]["content"].split(label + " (", 1)[1]
    _, boundary, payload = text.split("\n", 2)
    return json.loads(payload.split("\n" + boundary, 1)[0])


def fixture_validators(kind, *args):
    code = ("def validate_input(input):\n return None if input.strip() in (b'-1', b'0', b'1', b'2') else 'range'"
            if kind == "input" else "def validate(input, output):\n return None if output.strip() in (b'0', b'1') else 'format'")
    return {"code": code, "spec": {}}, {"status": "fixture"}


def fixture_run(state):
    cfg = config(["boundary", "compiler_guided"], rounds=2, budget=4)
    cfg["repairs"]["input"] = 0
    boundary = iter(["bad", "0\n"])
    signed = iter(["-1\n", "2\n"])

    def compiler(request):
        diagnostics = request_block(request, "Applicable GCC diagnostics")
        finding, = diagnostics
        assert finding["flag"] == "-Wsign-compare"
        return {"input": next(signed), "diagnostic_id": finding["diagnostic_id"],
                "hypothesis": "Unsigned conversion may reverse the ordering of negative values."}

    def feedback(request):
        records = request_block(request, "Round observations")["records"]
        if records and records[0]["input"].get("content") == "-1\n":
            return {"comment": COMMENT.replace("c0002", records[0]["candidate_id"])}
        raise ProviderError("fixture feedback unavailable")

    model = Model({"boundary": lambda _: {"candidates": [{"input": next(boundary), "hypothesis": "Check the boundary."}]},
                   "compiler_guided": compiler, "round_feedback": feedback})
    report = run(STATEMENT, SOURCE, cfg, state, agent_factory=lambda c, t: Agents(c, t, model),
                 validator_factory=fixture_validators)
    return report, model


class FeedbackTests(unittest.TestCase):
    def test_stream_states_and_serialized_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stream"
            self.assertEqual(stream_view(path, False)["state"], "absent")
            path.touch()
            self.assertEqual(stream_view(path, False)["state"], "empty")
            path.write_bytes(b"\xff\x00" * 300)
            view = stream_view(path, True, 256)
            self.assertEqual((view["encoding"], view["state"], view["omitted_bytes"]), ("base64", "truncated", 344))
        records = [{"candidate_id": f"c{i:04}", "stdout": "\0" * 256} for i in range(200)]
        snapshot = feedback_snapshot(records, [{"round": i, "comment": "文" * 400} for i in range(200)])
        self.assertLessEqual(len(json.dumps(snapshot, ensure_ascii=False).encode()), 32768)
        self.assertGreater(snapshot["omitted_records"], 0)
        self.assertEqual(snapshot["records"][-1], records[-1])


@unittest.skipUnless(os.environ.get("V2_DOCKER_TESTS") == "1", "requires Docker")
class DockerFeedbackTests(unittest.TestCase):
    def test_clean_source_skip_and_shared_failed_build(self):
        with tempfile.TemporaryDirectory() as state:
            model = Model()
            agents = lambda c, t: Agents(c, t, model)
            clean = run(STATEMENT, "int main(){}", config(["compiler_guided"]), state,
                        agent_factory=agents, validator_factory=fixture_validators)
            self.assertEqual((clean["diagnostic_builds"], clean["ordinary_builds"], model.requests), (2, 0, []))
            values = iter(("0", "1", "2"))
            model = Model({"boundary": lambda _: {"candidates": [
                {"input": next(values), "hypothesis": "Check equality."}]}})
            failed = run(STATEMENT, "int main({}", config(["boundary"], 3, 3), state,
                         agent_factory=agents, validator_factory=fixture_validators)
            self.assertEqual((failed["status"], failed["ordinary_builds"], failed["submission_jobs"],
                              failed["execution_count"]), ("compile_error", 1, 4, 0))
            for d in failed["drafts"]:
                self.assertIsNone(d["sandbox"]["binary_sha256"])
            request, = [r for op, r in model.requests if op == "judge"]
            for card in request_block(request, "Candidate records"):
                self.assertIn("error:", card["streams"]["compiler.stderr"]["content"])

    def test_parallel_runs_reuse_build_within_role_and_share_round_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(fixture_run, [Path(tmp) / "one", Path(tmp) / "two"]))
            build_ids = set()
            for report, model in results:
                self.assertEqual(report["status"], "semantic_unknown", report.get("error"))
                self.assertEqual([report[k] for k in ("ordinary_builds", "submission_jobs", "execution_count",
                                                       "diagnostic_builds", "feedback_calls", "judge_calls")],
                                 [2, 4, 4, 2, 4, 1])
                first, = [d for d in report["drafts"] if d["status"] == "input_rejected"]
                eligible = [d for d in report["drafts"] if d is not first]
                self.assertEqual(first["status"], "input_rejected")
                self.assertNotIn("sandbox", first)
                self.assertEqual(eligible[0]["diagnostic_id"], report["diagnostics"]["selected"][0]["diagnostic_id"])
                builds = {a["sandbox"]["build_id"] for a in eligible}
                self.assertEqual(len(builds), 2)
                self.assertFalse(builds & build_ids)
                build_ids.update(builds)
                self.assertEqual(len({a["sandbox"]["binary_sha256"] for a in eligible}), 1)
                self.assertEqual(len({a["sandbox"]["execute"]["container"] for a in eligible}), 2)
                self.assertEqual(report["exchanges"][-1]["feedback"]["status"], "unavailable")
                previous = []
                for name in ("boundary", "compiler_guided"):
                    one, two = [r for op, r in model.requests if op == name]
                    self.assertEqual(request_block(one, "Prior round feedback")["records"], [])
                    previous.append(request_block(two, "Prior round feedback"))
                self.assertNotEqual(*previous)
                std = previous[1]["records"][0]
                self.assertEqual((std["candidate_id"], std["execution_status"], std["status"], std["stdout"]["content"]),
                                 (eligible[0]["candidate_id"], "normal", "semantic_unknown", "0\n"))
                self.assertIsNotNone(std["elapsed_ms"])
                self.assertEqual(previous[1]["feedback"]["comment"], COMMENT.replace("c0002", std["candidate_id"]))
                judge, = [r for op, r in model.requests if op == "judge"]
                for card in request_block(judge, "Candidate records"):
                    self.assertIn("ordinary-build-evidence", card["streams"]["compiler.stderr"]["content"])

    def test_docker_memory_matrix_and_archived_final_input(self):
        cfg = config([])
        runner = Sandbox(cfg)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build = runner.compile_program("int main(){}", root)
            for supplied, expected in [(256, 256), (976, 976), (1024, 1024), (4096, 4096), (None, 2048)]:
                directory = root / str(supplied)
                directory.mkdir()
                statement = "" if supplied is None else f"Memory Limit: {supplied} MiB"
                result = runner.execute_program(build, b"", statement_limits(statement), directory)
                self.assertEqual(result["status"], "normal")
                obs = result["execute"]
                limit = obs["limits"]["memory_mib"]
                self.assertEqual((limit["statement"], limit["profile_fallback"], limit["value"]), (supplied, 2048, expected))
                self.assertEqual(obs["docker_memory_bytes"], expected * 1024**2)
            archive = ROOT / "reports/trickybugs50-paired-20261126T182347Z-3fe5c24/controls/arc100_d.json"
            saved = json.loads(archive.read_bytes())
            candidate = saved["input"].encode()
            self.assertEqual(hashlib.sha256(candidate).hexdigest(), saved["input_sha256"])
            case = ROOT / "datasets/trickybugs50/tasks/arc100_d"
            limits = statement_limits((case / "statement.txt").read_text())
            build_ids = set()
            for name in ("incorrect", "reference"):
                directory = root / name
                directory.mkdir()
                result = runner.submit((case / (name + ".cpp")).read_text(), candidate, limits, directory)
                self.assertEqual((result["status"], result["execution_count"], result["ordinary_builds"]), ("normal", 1, 1))
                self.assertEqual(result["execute"]["docker_memory_bytes"], 1024**3)
                self.assertEqual(result["execute"]["limits"]["time_seconds"]["value"], 2)
                self.assertEqual((directory / "program.output").read_bytes().split(), [b"2"])
                build_ids.add(result["build_id"])
            self.assertEqual(len(build_ids), 2)
