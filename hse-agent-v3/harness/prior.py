"""Read aggregate observations from explicitly selected earlier runs of the same sources."""
from hashlib import sha256
import json
import re

from .contracts import contract_for
from .coverage import merge_ranges, record_metrics
from .dataset import KNOWN_STATEMENTS


def family_coverage(observation, directory, task):
    if "coverage" in observation:
        return observation["coverage"]
    # Older runs recorded exact inputs and streams but did not summarize their shape.
    coverage = {"measured_inputs": 0, "ranges": {}}
    if task.contract_id not in ("3", "8"):
        return coverage
    contract = contract_for(task.contract_id)
    for case_id in observation.get("observation_ids", ()):
        if not re.fullmatch(r"case-[0-9]+", case_id):
            continue
        case = directory / "observations" / case_id
        streams = (case / sid / "execution.json" for sid in task.submissions)
        if any(path.is_file() and json.loads(path.read_bytes()).get("executed", True) for path in streams):
            record_metrics(coverage, contract.input_metrics((case / "input.txt").read_bytes()))
    return coverage


def prior_coverage(roots, task):
    stages = []
    for root in roots:
        directory = root / "tasks" / task.problem_id
        if not directory.is_dir():
            continue
        result = json.loads((directory / "result.json").read_bytes())
        available = [sid for sid in task.submissions if sid in result.get("solutions", {})]
        if not available:
            continue
        if not (directory / "input").is_dir():
            # Offline catalog may have skipped an entire task.
            if result.get("unique_inputs", 0) == 0:
                continue
            raise ValueError(f"Missing original inputs for task {task.problem_id}")
        files = {"reference." + task.reference.language: task.reference.source}
        for sid in available:
            prog = task.submissions[sid]
            files[f"{sid}.{prog.language}"] = prog.source
        if any((directory / "input" / name).read_bytes() != expected for name, expected in files.items()):
            raise ValueError(f"Previous run does not match task {task.problem_id} and its submissions")
        old = (directory / "input/statement.md").read_bytes()
        if old != task.statement:
            old_hash = sha256(old).hexdigest()
            if task.contract_id is None or KNOWN_STATEMENTS.get(old_hash) != task.contract_id:
                raise ValueError(f"Previous run does not match task {task.problem_id} and its submissions")
            # A reviewed semantic checker can apply to multiple revisions. CPU
            # measurements and search verdicts still belong to their own revision.
            stages.append({"status": "previous_statement_revision_skipped", "previous_sha256": old_hash,
                           "current_sha256": sha256(task.statement).hexdigest()})
            continue
        families = {}
        for report in sorted(directory.glob("families/*/result.json")):
            spec = json.loads((report.parent / "request.json").read_bytes())
            observation = json.loads(report.read_bytes())
            name = spec["family"]
            if not re.fullmatch(r"[a-z_0-9-]{1,80}", name):
                continue
            state = families.setdefault(name, {"executed_inputs": 0, "scales": set()})
            state["executed_inputs"] += observation["tested"]
            state["scales"].add(spec["scale"])
            coverage = family_coverage(observation, directory, task)
            if coverage["measured_inputs"]:
                summary = state.setdefault("coverage", {"measured_inputs": 0, "ranges": {}})
                summary["measured_inputs"] += coverage["measured_inputs"]
                merge_ranges(summary["ranges"], coverage["ranges"])
        for state in families.values():
            state["scales"] = sorted(state["scales"])
        stages.append({"families": families, "targets": {
            sid: {k: result["solutions"][sid].get(k, 0) for k in ("matches", "reference_issues", "observations")}
            for sid in available}})
    return stages
