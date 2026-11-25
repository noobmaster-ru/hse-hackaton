"""Join generation, external positive checks and the independently labeled output checks."""
import json
from collections import Counter, defaultdict
from pathlib import Path

from generation_summary import aggregate


def keyed(path):
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    keys = {(r["task"], r["kind"]): r for r in rows}
    if len(rows) != 100 or len(keys) != 100:
        raise ValueError(f"expected 100 distinct roles in {path}")
    return keys


def results(root):
    stages = keyed(root / "roles.jsonl")
    recorded = json.loads((root / "generation.json").read_bytes())["roles"]
    if json.loads(json.dumps(aggregate(list(stages.values())))) != recorded:
        raise ValueError("published generation totals do not match per-role traces")
    external = keyed(root / "external-checks.jsonl")
    historical = root.parent / "trickybugs50-validator-evaluation"
    old_official = keyed(historical / "official-samples.jsonl")
    old_archive = keyed(historical / "heldout-checks.jsonl")
    if not (stages.keys() == external.keys() == old_official.keys() == old_archive.keys()):
        raise ValueError("role sets differ")
    panel = json.loads((root / "output_checks.json").read_bytes())
    controls = defaultdict(list)
    for test in panel["results"]:
        if test["validator_sha256"] != stages[test["task"], "output"]["code_sha256"]:
            raise ValueError("output specimen identity mismatch")
        controls[test["task"]].append(test)
    metrics, tasks, former_stdout = {}, defaultdict(list), Counter()
    for kind in ("input", "output"):
        counts, accepted, positive_rounds, all_rounds, change = (Counter() for _ in range(5))
        for (task, side), stage in stages.items():
            if side != kind:
                continue
            e = external[task, kind]
            if (stage["status"], stage["result_sha256"], stage["accepted_attempt"]) != (
                e["stage_status"], e["result_sha256"], e["accepted_attempt"]
            ):
                raise ValueError(f"mismatched generation/QA record: {task}/{kind}")
            passed_official = bool(e["official"]) and all(c["status"] == "accept" for c in e["official"])
            final_archive = e["clean_archive"]
            passed = bool(passed_official and final_archive and final_archive["status"] == "accept")
            fixed = bool(passed_official and e["fixed_archive"] and e["fixed_archive"]["status"] == "accept")
            old = (old_official[task, kind]["all_samples_passed"] is True and
                   old_archive[task, kind]["all_samples_passed"] is True)
            if kind == "input" and any(c.get("with_official_stdout_control", {}).get("status") == "accept"
                                       for c in old_official[task, kind]["sample_checks"]):
                outcome = ("passed_same_positives" if fixed else
                           "failed_same_positives" if stage["status"] == "accepted" else stage["status"])
                former_stdout[outcome] += 1
            change[f"old_{int(old)}_new_{int(fixed)}"] += 1
            n = stage["accepted_attempt"]
            if n:
                checks = [*e["official"], e["fixed_archive"], final_archive]
                if not e["official"] or any(not c or c["code_sha256"] != stage["code_sha256"] for c in checks):
                    raise ValueError(f"incomplete external checks: {task}/{kind}")
                accepted[n] += 1
            if side == "output" and bool(n) != bool(controls.get(task)):
                raise ValueError(f"missing or unexpected output controls for {task}")
            if passed:
                positive_rounds[n] += 1
                tasks[task].append(kind)
                ok = all(c["expected"] == c["observed"] for c in controls[task]) if kind == "output" else True
                if ok:
                    all_rounds[n] += 1
            counts[stage["status"]] += 1
        metrics[kind] = {"stage": counts, "accepted_by_round": accepted,
                         "pass_all_positive_by_round": positive_rounds,
                         "pass_positives_and_output_controls_if_applicable_by_round": all_rounds,
                         "paired_on_original_archive": change}
    return {"roles": metrics, "old_25_inputs_that_required_stdout": former_stdout,
            "tasks_with_both_passing_positives": sorted(k for k, v in tasks.items() if len(v) == 2)}


if __name__ == "__main__":
    print(json.dumps(results(Path(__file__).resolve().parent), indent=2, sort_keys=True))
