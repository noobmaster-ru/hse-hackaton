"""Recompute validator quality and historical cohort counts from public evidence."""

import json
from collections import Counter
from pathlib import Path


def indexed(path):
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    by_key = {(r["task"], r["kind"]): r for r in rows}
    if len(by_key) != len(rows) or len(rows) != 100:
        raise ValueError(f"expected 100 distinct task/role rows in {path}")
    return by_key


def main(root):
    stages = indexed(root / "cases.jsonl")
    official = indexed(root / "official-samples.jsonl")
    archive = indexed(root / "heldout-checks.jsonl")
    if stages.keys() != official.keys() or stages.keys() != archive.keys():
        raise ValueError("suites cover different roles")
    counts = {kind: Counter() for kind in ("input", "output")}
    attempts = {kind: Counter() for kind in counts}
    outcomes = {}
    for key, stage in stages.items():
        task, kind = key
        off, arc = official[key], archive[key]
        for suite in (off, arc):
            for left, right in (("status", "stage_status"), ("accepted_attempt", "accepted_attempt"),
                                ("accepted_code_sha256", "validator_sha256"), ("statement_sha256", "statement_sha256")):
                if stage[left] != suite[right]:
                    raise ValueError(f"{key}: {left} mismatch")
        if stage["status"] != "accepted":
            verdict = "not_accepted_by_pipeline"
        elif off["all_samples_passed"] is None or arc["all_samples_passed"] is None:
            verdict = "inconclusive"
        elif off["all_samples_passed"] and arc["all_samples_passed"]:
            verdict = "passed_both"
            attempts[kind][stage["accepted_attempt"]] += 1
        elif off["all_samples_passed"]:
            verdict = "failed_archive_only"
        elif arc["all_samples_passed"]:
            verdict = "failed_official_only"
        else:
            verdict = "failed_both"
        counts[kind][verdict] += 1
        outcomes[key] = verdict

    whole_tasks = Counter()
    for task in {task for task, _ in stages}:
        successes = [k for k in counts if outcomes[task, k] == "passed_both"]
        whole_tasks["+".join(successes) or "neither"] += 1

    previous = root.parent / "trickybugs50-20261124T212259Z-ykm09fx_"
    diagnostic = json.loads((previous / "diagnostics.json").read_bytes())["tasks_by_flag"]
    controls = json.loads((previous / "control-replays.json").read_bytes())["samples"]
    old = {kind + "_terminal_brace": [(t, kind) for t in diagnostic[
        "terminal_detail/" + kind + ": unmatched '}'"]] for kind in counts}
    old["input_required_stdout_on_sample_1"] = [
        (c["task"], "input") for c in controls if c["kind"] == "input" and c["sample"] == 1
        and c["status"] == "reject" and c.get("with_sample_stdout") == "accept"
    ]
    matched = {}
    for label, keys in old.items():
        same_flip = []
        for key in keys:
            checks = official[key]["sample_checks"]
            if checks and checks[0].get("with_official_stdout_control", {}).get("status") == "accept":
                same_flip.append(key[0])
        matched[label] = {
            "cohort": len(keys), "current_stage": Counter(stages[k]["status"] for k in keys),
            "current_both_suites": Counter(outcomes[k] for k in keys),
            "current_first_sample_flips_to_accept_with_stdout": sorted(same_flip),
        }
    return {"role_outcomes": counts, "passed_both_by_acceptance_round": attempts,
            "task_outcomes": whole_tasks, "matched_historical_cohorts": matched}


if __name__ == "__main__":
    print(json.dumps(main(Path(__file__).resolve().parent), indent=2, sort_keys=True))
