"""Collect one offline observation from a fresh countertest pipeline run."""

import json
from pathlib import Path

from .pipeline import run
from .contracts import statement_limits
from .sandbox import Sandbox, SandboxUnavailable
from .validators import save_json


def _read_artifact(directory, filename):
    if filename is None:
        return None
    try:
        return (directory / filename).read_bytes()
    except FileNotFoundError:
        return None


def _selected(report):
    matches = [d for d in report["drafts"] if d["candidate_id"] == report["selected_candidate_id"]]
    if len(matches) != 1:
        raise ValueError("Exported candidate lacks a unique selected attempt")
    return matches[0]


def _final_hypothesis(report, directory, candidate):
    drafts = report["drafts"]
    if not drafts and "selected_candidate_id" not in report:
        return None
    final = _selected(report) if "selected_candidate_id" in report else drafts[-1]
    recorded = _read_artifact(directory, final.get("path"))
    if recorded is None and "selected_candidate_id" not in report:
        return None
    if recorded != candidate or final["validation"]["status"] not in {"accept", "skipped"}:
        raise ValueError(f"Run {report['run_id']} exported a candidate inconsistent with its final draft")
    return final.get("hypothesis")


def _output(directory, result):
    # An unsuccessful exec can still leave an empty monitor pipe on disk.
    if "selected_candidate_id" in result:
        result = _selected(result)
    if result["execution_count"] == 0:
        return None
    artifacts = result.get("artifacts", {})
    return _read_artifact(directory, artifacts.get("program.output", artifacts.get("program.stdout")))


def _reference_output(reference, candidate, report, directory, config, sandbox_factory, statement):
    spec = None
    input_validator = report["validators"].get("input")
    if input_validator:
        accepted = json.loads((directory / input_validator["artifact"]).read_bytes())
        spec = accepted["spec"]
    limits = statement_limits(statement, spec)

    workdir = directory / "reference"
    workdir.mkdir(mode=0o700)
    image = (report.get("sandbox") or {}).get("compile", {}).get("image_id")
    if image:
        config = {**config, "sandbox": {**config["sandbox"], "image": image}}
    try:
        result = sandbox_factory(config).submit(reference, candidate, limits, workdir)
    except (OSError, SandboxUnavailable) as error:
        # The failure may follow dispatch. Keep any actual stream and never retry.
        artifacts = {"program.output": "program.output"} if (workdir / "program.output").is_file() else {}
        result = {"status": "infrastructure_error", "execution_count": None, "artifacts": artifacts,
                  "error": {"type": type(error).__name__}}
    save_json(workdir / "report.json", result)
    return _output(workdir, result)


def collect_entry(statement, submission, reference, config, state, *, pipeline_run=run, sandbox_factory=Sandbox):
    """Run the submission through v2 once; only the collector sees the reference."""
    row = {"statement": statement, "candidate_input": None, "hypothesis": None,
           "reference_output": None, "submission_output": None}
    if statement is None or submission is None:
        return row

    report = pipeline_run(statement, submission, config, state)
    directory = Path(state) / "runs" / report["run_id"]
    candidate = _read_artifact(directory, report["artifacts"].get("candidate"))
    if candidate is None:
        return row

    row["candidate_input"] = candidate.decode("utf-8")
    row["hypothesis"] = _final_hypothesis(report, directory, candidate)
    row["submission_output"] = _output(directory, report)
    if reference is not None:
        row["reference_output"] = _reference_output(reference, candidate, report, directory, config, sandbox_factory, statement)
    return row
