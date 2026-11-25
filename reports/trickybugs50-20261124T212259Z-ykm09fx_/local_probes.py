"""Offline controls for the audit. Uses the checkout's test doubles, never experiment data."""

import json
from pathlib import Path
import sys
import tempfile

from inspect_observations import inspect
from inspect_runs import summarize

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_pipeline import exercise
from v2.validators import StageFailure, construct


def contradictory_labels():
    class Reviewer:
        def extract(self, *args):
            return {"rules": ["An input contains one integer in [1, 10]."]}

        def build(self, *args):
            return {"code": "fixed validator"}

        def review(self, kind, statement, spec, code, iteration, feedback):
            labeled = [("normal", "5", True), ("boundary", "11", iteration == 0), ("malformed", "x", False)]
            fixtures = [{"category": cat, "stdin": value, "stdout": "", "expected": expected,
                         "clause": statement} for cat, value, expected in labeled]
            return {"accepted": True, "findings": [], "fixtures": fixtures}

    class FixedValidator:
        def validate(self, code, stdin, stdout):
            accepted = stdin.isdigit() and 1 <= int(stdin) <= 10
            return {"status": "accept" if accepted else "reject", "rule": None if accepted else "range"}

    class Trace:
        def __init__(self):
            self.rounds = []

        def event(self, name, inputs, outputs, **kwargs):
            if name == "validator.evaluation":
                self.rounds.append({"iteration": inputs["iteration"], "retained": outputs["retained"],
                                    "mismatches": len(outputs["mismatches"])})

    trace = Trace()
    try:
        construct("input", "An input contains one integer in [1, 10].", Reviewer(), FixedValidator(), 2, trace)
    except StageFailure as error:
        assert error.status == "validator_failure"
        assert [r["retained"] for r in trace.rounds] == [3, 4, 4]
        return {"status": error.status, "rounds": trace.rounds}
    raise AssertionError("Expected a contradiction between the retained labels")


def cache_controls(state):
    results = []
    for key in ("cold", "warm"):
        report, _, model, sandbox = exercise(state, source=key)
        assert report["status"] == "semantic_unknown"
        results.append({"cache": key, "model_calls": len(model.calls),
                        "validator_calls": len(sandbox.validation_calls), "submission_jobs": len(sandbox.jobs)})
    assert [r["validator_calls"] for r in results] == [8, 2]
    traces = summarize(sorted((state / "runs").iterdir()))
    assert traces["run_count"] == 2 and traces["coverage_issues"] == []
    assert sum(traces["counts"]["llm_status"].values()) == 7
    return results


def comparisons(directory):
    pairs = [(None, None, None), ("", "", ""), ("a", "1\r\n", "1 "),
             ("b", "1", "2"), ("c", "1", None), ("d", None, ""),
             ("e", None, None), ("f", {"encoding": "base64", "data": "/w=="}, "")]
    data = [{"statement": "fixture", "candidate_stdin": stdin, "hypothesis": None,
             "reference_stdout": ref, "submission_stdout": sub} for stdin, ref, sub in pairs]
    path = directory / "fixture.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in data), encoding="utf-8")
    result = inspect(path)
    counts = result["comparisons"]
    assert counts == {"no_candidate": 1, "equal_bytes": 1, "whitespace_only": 1,
                      "different_tokens": 2, "submission_missing": 1, "reference_missing": 1,
                      "both_streams_missing": 1}
    assert result["unique_statement_texts"] == 1 and result["unique_statement_and_candidate"] == 7
    return counts


def container_evidence(directory):
    directory.mkdir()
    measure = {"container": "fixture-a", "elapsed_seconds": 0.1, "oom_kill": True,
               "docker_state": {"StartedAt": "2020-01-01T12:00:00Z", "OOMKilled": False}}
    reservation = {"container": "fixture-b", "failure": "infrastructure_error"}
    result = {"status": "local_limit", "compile": reservation, "execute": measure}
    report = {"run_id": "probe", "status": "local_limit", "sandbox": result}
    (directory / "report.json").write_text(json.dumps(report))
    events = [{"run_id": "probe", "name": "sandbox.result", "output": result},
              {"run_id": "probe", "name": "run.disposition"}]
    (directory / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    parsed = summarize([directory])
    assert parsed["runs"]["probe"]["containers_named"] == 2
    assert parsed["runs"]["probe"]["containers_started_with_evidence"] == 1
    assert parsed["counts"]["resource_flags"]["submission.execute/oom_kill/True"] == 1
    assert parsed["counts"]["docker_oom_killed"]["submission.execute/False"] == 1
    assert parsed["counts"]["start_unknown"]["submission.compile"] == 1
    return {"named": 2, "started_with_evidence": 1, "cgroup_oom_events": 1}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        print(json.dumps({"source": "local deterministic controls",
                          "classification": comparisons(directory), "pipeline": cache_controls(directory / "state"),
                          "container_log_control": container_evidence(directory / "docker_control"),
                          "conflicting_labels": contradictory_labels()}, ensure_ascii=False, indent=2))
