"""Replay the fixed historical batch and save compact evidence from fresh Docker jobs."""
import argparse
from collections import Counter
from functools import partial
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from test_execution_feedback import SOURCE, STATEMENT, fixture_run, fixture_validators, request_block
from test_generation import Model, config
from v2.baseline.collector import collect_case
from v2.baseline.inference import infer
from v2.dataset_io import ManifestEntry
from v2.dataset_run import collect_entry
from v2.generation import source_diagnostics
from v2.pipeline import run
from v2.roles import Agents
from v2.validators import save_json


SERIES = "trickybugs50-paired-20261126T182347Z-3fe5c24"


def replay_archive(runs):
    rows = (ROOT / "reports" / SERIES / "full/cases.jsonl").read_text().splitlines()
    counts, merged = Counter(), Counter()
    coverage = {}
    old_calls = old_selected = builds = 0
    for row in map(json.loads, rows):
        directory = runs / row["run_id"]
        legacy = json.loads((directory / "report.json").read_bytes())
        old_calls += row["strategies"]["compiler_guided"]["calls"]
        old_selected += len(legacy["diagnostics"]["selected"])
        raw = {p.stem: p.read_bytes() for p in sorted((directory / "diagnostics").glob("*.stderr"))}
        builds += len(raw)
        for data in raw.values():
            counts.update(i["option"] for i in json.loads(data) if i["kind"] == "warning")
        findings = source_diagnostics(raw)
        merged.update(i["flag"] for i in findings)
        selected = [i for i in findings if i["generation_eligible"]]
        if selected:
            coverage[row["task"]] = dict(Counter(i["flag"] for i in selected))
    return {"series": SERIES, "tasks": len(rows), "archived_builds": builds, "archived_calls": old_calls,
            "archived_selected": old_selected, "raw_warning_counts": counts, "merged_warning_counts": merged,
            "new_filter_coverage": coverage, "eligible_diagnostics": sum(sum(c.values()) for c in coverage.values())}


def observed(result, directory):
    obs = result["execute"]
    return {"status": result["status"], "build_id": result["build_id"], "binary_sha256": result["binary_sha256"],
            "image_id": obs["image_id"], "container": obs["container"], "docker_memory_bytes": obs["docker_memory_bytes"],
            "memory": obs["limits"]["memory_mib"], "time": obs["limits"]["time_seconds"],
            "elapsed_ms": obs["elapsed_seconds"] * 1000, "executions": result["execution_count"],
            "stdout": (directory / result["artifacts"]["program.output"]).read_bytes().decode()}


def arc100(runs, state):
    control = json.loads((ROOT / "reports" / SERIES / "controls/arc100_d.json").read_bytes())
    archived = runs / control["full_run_id"]
    candidate = (archived / "candidate.input").read_bytes()
    assert hashlib.sha256(candidate).hexdigest() == control["input_sha256"]
    directory = ROOT / "datasets/trickybugs50/tasks/arc100_d"
    entry = ManifestEntry(*[(directory / filename).read_bytes().decode() for filename in
                            ("statement.txt", "incorrect.cpp", "reference.cpp")])
    for key, data in vars(entry).items():
        assert hashlib.sha256(data.encode()).hexdigest() == control["source_sha256"][key]
    model = Model({"generate": lambda _: {"input": candidate.decode(), "hypothesis": "Test the short sequence."}})
    cfg = config(["logic"], rounds=1, budget=1)

    def validators(kind, *args):
        return json.loads((archived / f"{kind}-validator.json").read_bytes()), {"status": "archived_for_replay"}

    pipeline = partial(run, validator_factory=validators, agent_factory=lambda c, t: Agents(c, t, model))
    full_state = state / "full"
    row = collect_entry(entry.statement, entry.submission, entry.reference, cfg, full_state, pipeline_run=pipeline)
    assert row["candidate_input"].encode() == candidate
    run_dir, = (full_state / "runs").iterdir()
    full = json.loads((run_dir / "report.json").read_bytes())
    reference = json.loads((run_dir / "reference/report.json").read_bytes())
    pair = {"input_sha256": control["input_sha256"], "archived_run_id": archived.name,
            "full": {"run_id": run_dir.name, "submission_builds": full["ordinary_builds"],
                     "reference_builds": reference["ordinary_builds"],
                     "submission": observed(full["sandbox"], run_dir),
                     "reference": observed(reference, run_dir / "reference")}}
    cases = state / "baseline-cases"
    cases.mkdir()
    collect_case((1, "arc100_d", entry), config=cfg, state=state / "baseline", cases=cases,
                 inference=partial(infer, transport=model))
    case_dir = cases / "0001"
    case = json.loads((case_dir / "case.json").read_bytes())
    pair["baseline"] = {"run_id": case["run_id"], "inference_calls": case["llm_calls"]}
    for role in ("submission", "reference"):
        result = json.loads((case_dir / role / "report.json").read_bytes())
        pair["baseline"][role] = observed(result, case_dir / role)
        pair["baseline"][role + "_builds"] = result["ordinary_builds"]
    for method in ("full", "baseline"):
        for role in ("submission", "reference"):
            actual = pair[method][role]
            assert (actual["status"], actual["stdout"].strip(), actual["docker_memory_bytes"]) == ("normal", "2", 1024**3)
    return pair


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new results directory")
    parser.add_argument("--live", action="store_true", help="use Qwen for two rounds with fixed fixture validators")
    parser.add_argument("--archive-runs", type=Path,
                        default=Path("/root/hackathon_experiments") / SERIES / "full/run/state/runs")
    args = parser.parse_args()
    state = args.destination
    state.mkdir(parents=True, exist_ok=False)
    if args.live:
        cfg = config(["compiler_guided"], rounds=2, budget=2)
        cfg["tracing"]["enabled"] = True
        report = run(STATEMENT, SOURCE, cfg, state, validator_factory=fixture_validators)
        directory = state / "runs" / report["run_id"]
        events = map(json.loads, (directory / "events.jsonl").read_bytes().splitlines())
        calls = [e for e in events if e["name"] == "generator.compiler_guided"]
        summary = {k: report[k] for k in ("run_id", "status", "ordinary_builds", "execution_count",
                   "diagnostic_builds", "feedback_calls", "judge_calls", "model_calls", "rounds", "strategies", "trace")}
        if len(calls) > 1:
            summary["round_two"] = request_block(calls[1]["input"]["request"], "Prior round feedback")
        save_json(state / "live.json", summary)
        return
    result = {"historical_replay": replay_archive(args.archive_runs), "arc100_d": arc100(args.archive_runs, state)}
    report, model = fixture_run(state / "signed-comparison")
    assert report["status"] == "semantic_unknown", report.get("error")
    second = [r for op, r in model.requests if op == "compiler_guided"][1]
    result["signed_comparison"] = {k: report[k] for k in (
        "run_id", "ordinary_builds", "diagnostic_builds", "submission_jobs", "execution_count", "feedback_calls", "judge_calls")}
    result["signed_comparison"].update(selected=report["diagnostics"]["selected"],
                                        round_two=request_block(second, "Prior round feedback"))
    save_json(state / "evidence.json", result)


if __name__ == "__main__":
    main()
