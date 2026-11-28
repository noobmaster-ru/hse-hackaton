"""Collect one offline observation from a fresh countertest pipeline run."""

import hashlib
from pathlib import Path

from .language import Language
from .pipeline import run
from .sandbox import Sandbox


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
    draft = matches[0]
    check = draft.get("final_check")
    if check and (check["sha256"] != draft["sha256"] or check["candidate_id"] != draft["candidate_id"]):
        raise ValueError("Final judge evidence belongs to another input")
    return {**draft, **check} if check else draft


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


def collect_entry(statement, submission, reference, config, state, *, pipeline_run=run, sandbox_factory=Sandbox,
                  submission_language=Language.CPP, reference_language=Language.CPP, problem_id=None, target_id=None, peers=None,
                  comparison="unknown"):
    """Publish the two streams associated with the selected input."""
    row = {"statement": statement, "candidate_input": None, "hypothesis": None,
           "reference_output": None, "submission_output": None}
    if problem_id is not None:
        row.update(problem_id=problem_id, target_id=target_id)
    if statement is None or submission is None:
        return row

    options = {}
    if reference is not None:
        options.update(reference=reference, reference_language=reference_language)
    if target_id is not None:
        options.update(problem_id=problem_id, target_id=target_id, peers=peers)
    if comparison != "unknown":
        options["comparison"] = comparison
    if sandbox_factory is not Sandbox:
        options["sandbox_factory"] = sandbox_factory
    report = pipeline_run(statement, submission, config, state, language=submission_language, **options)
    directory = Path(state) / "runs" / report["run_id"]
    candidate = _read_artifact(directory, report["artifacts"].get("candidate"))
    if candidate is None:
        return row

    row["candidate_input"] = candidate.decode("utf-8")
    row["hypothesis"] = _final_hypothesis(report, directory, candidate)
    row["submission_output"] = _output(directory, report)
    if report.get("selected_candidate_id"):
        selected = _selected(report)
        digest = hashlib.sha256(candidate).hexdigest()
        for observation in (selected.get("sandbox"), selected.get("reference")):
            if observation and observation.get("input_sha256", digest) != digest:
                raise ValueError("Selected input differs from execution observation")
        if selected.get("reference"):
            row["reference_output"] = _output(directory, selected["reference"])
    return row
