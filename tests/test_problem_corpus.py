"""Exercise byte identity, replay precedence and independent adjudication at the pipeline boundary."""
import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from test_execution_feedback import request_block
from test_generation import Box, Model, config
from test_pipeline import ROOT, STATEMENT
from v2.pipeline import run
from v2.roles import Agents


class IdentityBox(Box):
    """The reference echoes stdin. Each fixture target is wrong on a declared set of digits."""
    def submit(self, source, input, limits, directory):
        result = super().submit(source, input, limits, directory)
        if source == "reference error":
            return {**result, "status": "runtime_error"}
        if source == "flaky":
            wrong = input.strip() == b"7" and "judge" not in directory.parts
        else:
            wrong = source.startswith("wrong:") and input.strip().decode() in source[6:].split(",")
        if wrong:
            (directory / "program.output").write_bytes(b"0\n")
        return result

    def materialize(self, code, directory, **limits):
        # Only these two fixture programs are simulated by the double.
        prefix, body = code.split("import random\n", 1)
        params = dict(line.split(" = ") for line in prefix.strip().splitlines())
        seed = int(params["seed"])
        index = int(params["case_index"])
        assert body in (RANDOM_BODY, DUPLICATE_BODY)
        digit = random.Random(seed + index).randrange(1, 4) if body == RANDOM_BODY else 7
        (directory / "generator.py").write_text(code)
        return {"status": "ok", "artifacts": {}}, f" {digit}\r\n".encode()


RANDOM_BODY = "print(' ' + str(random.Random(seed + case_index).randrange(1, 4)), end='\\r\\n')"
DUPLICATE_BODY = "print(' 7', end='\\r\\n')"


def search(state, target, source, responses, *, names=("logic",), attempts=1, rounds=1, problem="1",
           rule="tokens", reference="echo", budgets=None):
    cfg = config(names, rounds=rounds)
    cfg["generation"]["local_attempts"] = attempts
    cfg["generation"].update(budgets or {})
    cfg["repairs"]["input"] = 0
    model = Model(responses)
    box = IdentityBox()
    report = run(STATEMENT, source, cfg, state, reference=reference, reference_language="py", comparison=rule,
                 problem_id=problem, target_id=target, agent_factory=lambda c,t: Agents(c,t,model),
                 sandbox_factory=lambda c: box)
    assert not report.get("error"), report.get("error")
    return report, model, box


def literal(text):
    return {"input": text, "hypothesis": "Check the digit equality branch."}


def replay_fixture(state, target):
    answers = iter([literal(" 7\r\n")])
    source = "wrong:7" if target == "1-1" else "wrong:7,8"
    return search(state, target, source, {"generate": lambda _: next(answers)})[0]


class CorpusTests(unittest.TestCase):
    def test_restart_replays_before_any_model_call(self):
        with TemporaryDirectory() as state:
            first = replay_fixture(state, "1-1")
            script = ("import json,sys;sys.path.insert(0,'tests');from test_problem_corpus import replay_fixture;"
                      "print(json.dumps(replay_fixture(sys.argv[1],'1-2')))")
            second = json.loads(subprocess.check_output([sys.executable, "-c", script, state], cwd=ROOT))
            for report, expected in ((first, (1, 0, 1)), (second, (0, 1, 0))):
                self.assertEqual(tuple(report[k] for k in ("generator_calls", "cache_inputs", "new_unique_inputs")), expected)
                self.assertEqual((report["submission_jobs"], report["reference_jobs"], len(report["judge_checks"])), (2, 2, 1))
                self.assertEqual(report["final_check"]["comparison"]["verdict"], "confirmed")
                self.assertEqual(report["error_confirmation"], "confirmed")
                final = Path(state) / "runs" / report["run_id"] / "candidate.input"
                self.assertEqual(final.read_bytes(), b" 7\r\n")
            self.assertNotEqual(first["inputs"]["submission"]["sha256"], second["inputs"]["submission"]["sha256"])
            self.assertEqual(second["selected_source"], "cache")
            self.assertEqual(second["model_calls"], 0)
            self.assertEqual(second["hypotheses_path"], first["hypotheses_path"])

    def test_match_and_idea_survive_exhaustion_and_next_target(self):
        with TemporaryDirectory() as state:
            replies = iter([literal(None), literal("7"), literal("8")])
            first, _, _ = search(state, "1-1", "wrong:8", {"generate": lambda _: next(replies)}, attempts=3)
            second, _, box = search(state, "1-2", "wrong:7", {})
            self.assertEqual([data for src,data in box.jobs if src == "wrong:7"], [b"8", b"7", b"7"])
            self.assertEqual((second["cache_inputs"], second["generator_calls"]), (2, 0))
            def revise(request):
                history = request_block(request, "All strategy observations")["records"]
                self.assertEqual([item["comparison"]["verdict"] for item in history], ["match", "match"])
                self.assertIn("Check the digit", str(request_block(request, "Problem hypotheses")))
                return literal("9")
            third, _, _ = search(state, "1-3", "wrong:9", {"generate": revise})
            self.assertEqual((third["cache_inputs"], third["generator_calls"], third["error_confirmation"]),
                             (2, 1, "confirmed"))
            journal = [json.loads(line) for line in (Path(state) / first["hypotheses_path"]).read_text().splitlines()]
            idea = next(row for row in journal if row["event"] == "hypothesis" and "input" not in row)
            self.assertEqual((idea["target_id"], idea["iteration"], idea["strategy"]), ("1-1", 1, "logic"))
            self.assertTrue(any(row.get("trial", {}).get("status") == "idea_only" and
                                row["hypothesis_id"] == idea["hypothesis_id"] for row in journal))
            inputs = [row for row in journal if row["event"] == "input"]
            self.assertTrue(all((Path(state) / row["result"]).is_file() for row in inputs))

    def test_seeded_series_revision_and_selection_by_id(self):
        series = {"generator_code": "import random\n" + RANDOM_BODY, "seed": 37, "case_count": 4,
                  "hypothesis": "Check distinct small digits.", "target": "answer"}
        def run_batch(state):
            def generate(request):
                trials = request_block(request, "Local attempts")
                if not trials:
                    return series
                if len(trials) == 1:
                    self.assertEqual(trials[0]["received"], 4)
                    self.assertEqual(len(trials[0]["matches"]), 4)
                    self.assertEqual(trials[0]["reference"]["status"], "normal")
                    return {**series, "generator_code": "import random\n" + DUPLICATE_BODY,
                            "hypothesis": "Seven remains untested after the small digits."}
                last = trials[-1]
                self.assertEqual((last["received"], last["duplicates"]), (4, 3))
                cid = last["differences"][0]["candidate_id"]
                self.assertEqual(last["differences"][0]["difference"]["index"], 0)
                return {"selected_candidate_id": cid, "generator_code": None, "target": None, "hypothesis": None}
            report, _, box = search(state, "1-1", "wrong:7", {"stress": generate}, names=("stress",), attempts=3)
            self.assertEqual((report["generator_calls"], report["python_jobs"], report["judge_calls"]), (3, 8, 0))
            self.assertEqual(report["final_check"]["comparison"]["verdict"], "confirmed")
            for record in [*report["drafts"], report["final_check"]]:
                self.assertEqual(record["sha256"], record["reference"]["input_sha256"])
                self.assertEqual(record["sha256"], record["sandbox"]["input_sha256"])
            self.assertEqual([data for src,data in box.jobs if src == "echo"],
                             [data for src,data in box.jobs if src == "wrong:7"])
            return [record["sha256"] for record in report["drafts"]]
        with TemporaryDirectory() as first, TemporaryDirectory() as second:
            observed = run_batch(first)
            expected = [f" {random.Random(37+i).randrange(1,4)}\r\n".encode() for i in range(4)]
            self.assertEqual(observed, list(dict.fromkeys(hashlib.sha256(x).hexdigest() for x in expected + [b" 7\r\n"])))
            self.assertEqual(observed, run_batch(second))

    def test_flaky_difference_and_parallel_duplicates(self):
        with TemporaryDirectory() as state:
            responses = {"generate": lambda _: literal("7"), "boundary": lambda _: {"candidates": [literal("7")]}}
            report, _, box = search(state, "t", "flaky", responses, names=("logic", "boundary"), rounds=3)
            self.assertEqual(report["status"], "no_candidate")
            self.assertEqual((report["new_unique_inputs"], report["submission_jobs"], report["reference_jobs"]), (1, 2, 2))
            self.assertEqual(report["duplicates"], report["generator_calls"] - 1)
            self.assertGreaterEqual(report["duplicates"], 3)
            self.assertEqual(len(box.jobs), 4)
            self.assertEqual(len(report["rounds"]), 3)
            self.assertEqual(report["judge_checks"][0]["comparison"]["verdict"], "match")
            self.assertEqual(report["drafts"][0]["comparison"]["verdict"], "difference")
            self.assertEqual(report["drafts"][0]["error_confirmation"], "unconfirmed")
            self.assertNotIn("candidate", report["artifacts"])

    def test_pending_recipe_materializes_after_restart_within_new_budget(self):
        series = {"generator_code": "import random\n" + RANDOM_BODY, "seed": 37, "case_count": 4,
                  "hypothesis": "Check sampled digits.", "target": "answer"}
        with TemporaryDirectory() as state:
            first, _, _ = search(state, "1-1", "echo", {"stress": lambda _: series},
                                 names=("stress",), budgets={"batch_size": 1})
            self.assertEqual(first["status"], "no_candidate")
            log = Path(state) / first["hypotheses_path"]
            # Simulate interruption while writing the final JSONL row.
            with log.open("ab") as stream:
                stream.write(b'{"event":"incomplete"')
            second, _, _ = search(state, "1-2", "wrong:1", {})
            self.assertEqual((second["cache_inputs"], second["python_jobs"], second["duplicates"],
                              second["generator_calls"], second["error_confirmation"]), (2, 2, 1, 0, "confirmed"))
            rows = [json.loads(line) for line in log.read_bytes().splitlines()]
            self.assertEqual(rows[-2]["event"], "judge")
            self.assertEqual(second["drafts"][-1]["origin_target_id"], "1-1")

    def test_rejected_input_and_failed_reference_cannot_confirm(self):
        with TemporaryDirectory() as state:
            failed, _, _ = search(state, "1-1", "wrong:7", {"generate": lambda _: literal("7")},
                                  reference="reference error")
            self.assertEqual(failed["drafts"][0]["comparison"]["reason"], "reference runtime_error")
            self.assertEqual((failed["status"], failed["judge_checks"]), ("no_candidate", []))
            invalid, _, box = search(state, "1-2", "wrong:100", {"generate": lambda _: literal("100")})
            self.assertEqual((invalid["status"], box.jobs), ("input_rejected", []))

    def test_fallback_identity_partitions_reference_and_comparison(self):
        with TemporaryDirectory() as state:
            variants = [(None, "echo", "tokens"), (None, "echo", "exact"), (None, "other", "tokens"),
                        ("named", "echo", "tokens")]
            paths = set()
            for problem, reference, rule in variants:
                report, _, _ = search(state, "t", "wrong:7", {"generate": lambda _: literal("7")},
                                      problem=problem, reference=reference, rule=rule)
                self.assertEqual(report["cache_inputs"], 0)
                paths.add(report["hypotheses_path"])
            self.assertEqual(len(paths), len(variants))
            replay, _, _ = search(state, "t2", "wrong:7,8", {}, problem=None)
            self.assertEqual(replay["generator_calls"], 0)
