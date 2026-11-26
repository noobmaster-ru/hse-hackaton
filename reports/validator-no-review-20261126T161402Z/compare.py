"""Compare a fresh builder-only run with a reviewed run on the same TrickyBugs50 panels."""

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from statistics import mean, median


HERE = Path(__file__).resolve().parent
BASELINE = HERE.parent / "validator-stability-20261126T151233Z" / "code3"


def read(root, name):
    return json.loads((root / name).read_text(encoding="utf-8"))


def panel(kind, case, expected):
    if case.startswith("official/"):
        return kind + "_official"
    if case == "clean_archive":
        return kind + "_archive"
    if case.startswith("format/"):
        return "output_format_" + expected
    if case.startswith("input_negative/"):
        return "input_negative"
    if case == "nbsp":
        return "nbsp"
    return None


def timing(rows):
    times = {"input": [], "output": [], "pair": [], "start_skew": []}
    intervals = {}
    for row in rows:
        elapsed = row["elapsed_seconds"]
        start = datetime.fromisoformat(row["started_utc"]).timestamp()
        times[row["kind"]].append(elapsed)
        intervals.setdefault(row["task"], []).append((start, start + elapsed))
    for pair in intervals.values():
        if len(pair) != 2:
            raise ValueError("Expected two timed roles per task")
        first = min(start for start, _ in pair)
        times["pair"].append(max(end for _, end in pair) - first)
        times["start_skew"].append(max(start for start, _ in pair) - first)
    times["all_roles"] = times["input"] + times["output"]
    return {k: {"count": len(v), "mean_seconds": round(mean(v), 3),
                "median_seconds": round(median(v), 3)} for k, v in times.items()}


def load_run(root):
    rows = read(root, "completion.json")["results"]
    external = read(root, "external.json")
    summary = read(root, "summary.json")
    status = {(r["task"], r["kind"]): r["status"] for r in rows}
    if (len(rows) != 100 or len(status) != 100 or len(external) != 100 or
            status != {(r["task"], r["kind"]): r["stage_status"] for r in external}):
        raise ValueError("Expected one result and one external record per requested role")
    operation_calls = Counter()
    for row in rows:
        if row["calls"] != sum(row["by_operation"].values()):
            raise ValueError("Physical model call count mismatch")
        operation_calls.update(row["by_operation"])
    cells, passing = {}, {"input": set(), "output": set(), "input_controls": set(), "output_controls": set()}
    for row in external:
        task, kind = row["task"], row["kind"]
        original = next((c["observed"] for c in row["checks"] if c["case"] == "fixed_archive"), None)
        for check in row["checks"]:
            case = check["case"]
            group = panel(kind, case, check["expected"])
            if group is None or (case == "nbsp" and original != "accept"):
                continue
            key = (group, task, case)
            if key in cells:
                raise ValueError(f"Duplicate check {key}")
            cells[key] = (check["stdin_sha256"], check["stdout_sha256"], check["expected"], check["observed"])
        if row["positive"]:
            passing[kind].add(task)
            if all(c["expected"] == c["observed"] for c in row["checks"]
                   if c["case"].startswith(("input_negative/", "format/"))):
                passing[kind + "_controls"].add(task)
    passing["pairs"] = passing["input"] & passing["output"]
    passing["pairs_with_controls"] = passing["input_controls"] & passing["output_controls"]
    if passing["pairs"] != set(summary["tasks_with_both"]):
        raise ValueError("Published full-pair count differs from the external records")
    return read(root, "metadata.json"), summary, cells, passing, dict(operation_calls), timing(rows)


def compare(before, after):
    meta0, sum0, old, passed0, calls0, times0 = load_run(before)
    meta1, sum1, new, passed1, calls1, times1 = load_run(after)
    for key in ("dataset", "config", "selected_roles", "workers", "validator_version", "profile_sha256"):
        if meta0[key] != meta1[key]:
            raise ValueError(f"Different comparison settings: {key}")
    for key in ("input_negative_panel_sha256", "scoring_source_sha256"):
        if sum0[key] != sum1[key]:
            raise ValueError(f"Different scoring inputs: {key}")
    if calls1.get("evaluator.review", 0) or set(calls1) - {"builder.extract", "builder.build"}:
        raise ValueError("Unexpected model operations in the builder-only run")
    if not meta0.get("review_enabled", True) or meta1.get("review_enabled") is not False:
        raise ValueError("Expected a reviewed baseline and a builder-only comparison")
    transitions = {}
    for key in passed0:
        transitions[key] = {"retained": len(passed0[key] & passed1[key]),
                            "lost": sorted(passed0[key] - passed1[key]),
                            "gained": sorted(passed1[key] - passed0[key]),
                            "before": len(passed0[key]), "after": len(passed1[key])}
    groups, changed = {}, []
    for group, task, case in sorted(old.keys() | new.keys()):
        key = (group, task, case)
        counters = groups.setdefault(group, {g: Counter() for g in
                      ("before_all", "after_all", "before_only", "after_only", "matched")})
        if key in old:
            counters["before_all"][old[key][-1]] += 1
        if key in new:
            counters["after_all"][new[key][-1]] += 1
        if key not in old:
            counters["after_only"][new[key][-1]] += 1
        elif key not in new:
            counters["before_only"][old[key][-1]] += 1
        else:
            if old[key][:3] != new[key][:3]:
                raise ValueError(f"Different check bytes or expectation: {key}")
            first, second = old[key][-1], new[key][-1]
            counters["matched"][first + "/" + second] += 1
            if first != second:
                changed.append({"task": task, "case": case, "panel": group, "before": first, "after": second})
    return {"operations": {"reviewed": calls0, "builder_only": calls1},
            "latency": {"reviewed": times0, "builder_only": times1}, "tasks": transitions,
            "panels": groups, "changed_matched_checks": changed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, default=BASELINE)
    parser.add_argument("--after", type=Path, default=HERE)
    args = parser.parse_args()
    print(json.dumps(compare(args.before, args.after), ensure_ascii=False, indent=2))
