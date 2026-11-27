"""Independent, deterministic stratification and evidence checks for the published rows."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

try:
    from .split import SplitIndex
except ImportError:
    from split import SplitIndex


def rows(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def evidence_errors(case):
    status = case["evidence_status"]
    examples = case["counterexamples"]
    problems = []
    if status == "verdict_only" and examples:
        problems.append("verdict_only_contains_counterexamples")
    if status in ("source_confirmed", "locally_reproduced") and not examples:
        problems.append("positive_evidence_without_case_example")
    if status == "verdict_only" and case["bug"]["root_cause_status"] == "demonstrated":
        problems.append("unsubstantiated_demonstrated_cause")
    if not case["provenance"] or any(not row.get("record_locator") or not row.get("source_id") for row in case["provenance"]):
        problems.append("missing_provenance")
    locally_replayed = [item for item in examples if item.get("verification_status") == "locally_reproduced"]
    if status == "locally_reproduced" and not locally_replayed:
        problems.append("missing_execution_configuration")
    for example in examples:
        if not example.get("evidence_refs"):
            problems.append("missing_example_evidence")
        if example in locally_replayed and not example.get("runtime_config"):
            problems.append("missing_execution_configuration")
    return problems


def sample(root, per_stratum=2, additional=None):
    if per_stratum < 1:
        raise ValueError("per_stratum must be positive")
    gate = SplitIndex.load(root / "excluded_problems.json", additional)
    patterns = {item["id"]: item for item in rows(root / "patterns.jsonl")}
    recipes = {item["id"]: item for item in rows(root / "recipes.jsonl")}
    pattern_cases = {pid: set(row["case_ids"]) for pid, row in patterns.items()}
    recipe_cases = {rid: set(row["case_ids"]) for rid, row in recipes.items()}
    strata = defaultdict(list)
    totals = Counter()
    errors = Counter()
    examples = defaultdict(list)
    mandatory = set()
    count = 0
    for case in rows(root / "cases.jsonl"):
        count += 1
        cid = case["id"]
        if case["evidence_status"] == "locally_reproduced" or case["bug"]["root_cause_status"] == "demonstrated":
            mandatory.add(cid)
        failure = evidence_errors(case)
        problem = case["problem"]
        submission = case["submission"]
        blocked = gate.match(problem["canonical_id"], aliases=problem.get("aliases", []), title=problem.get("title"),
                             submission_id=submission["id"], hashes=[problem.get("statement_sha256"),
                             submission["sha256"], (case.get("reference") or {}).get("sha256")])
        if blocked:
            failure.append(blocked)
        for pid in case["pattern_ids"]:
            if pid not in patterns or cid not in pattern_cases[pid]:
                failure.append("unresolved_pattern_backlink")
        for rid in case["recipe_ids"]:
            if rid not in recipes or cid not in recipe_cases[rid]:
                failure.append("unresolved_recipe_backlink")
        for err in set(failure):
            errors[err] += 1
            if len(examples[err]) < 5:
                examples[err].append(cid)
        sources = sorted({p["source_id"] for p in case["provenance"]})
        tags = sorted({tag for pid in case["pattern_ids"] for tag in patterns.get(pid, {}).get("algorithm_tags", [])})
        rank = hashlib.sha256(("kb-independent-v1/" + cid).encode()).hexdigest()
        for source in sources:
            for tag in tags or ["(unclassified)"]:
                group = (source, case["evidence_status"], tag)
                totals[group] += 1
                current = strata[group]
                current.append((rank, cid))
                current.sort()
                del current[per_stratum:]
    selected = sorted({cid for current in strata.values() for _, cid in current} | mandatory)
    return {"method": "Lowest SHA-256 of kb-independent-v1/ concatenated with case ID, per source/evidence/algorithm-tag stratum. Include every local replay or demonstrated root cause.",
            "per_stratum": per_stratum, "cases_checked_for_evidence_links_split": count,
            "sample_size": len(selected), "sample_case_ids": selected,
            "strata": [{"source": key[0], "evidence_status": key[1], "algorithm_tag": key[2],
                        "population": totals[key], "sample": [cid for _, cid in strata[key]]} for key in sorted(strata)],
            "error_counts": dict(sorted(errors.items())), "example_errors": dict(sorted(examples.items()))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--additional-denylist", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--per-stratum", type=int, default=2)
    args = parser.parse_args()
    outcome = sample(args.root, args.per_stratum, args.additional_denylist)
    output = json.dumps(outcome, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.output:
        with args.output.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(output)
    else:
        print(output, end="")
    raise SystemExit(bool(outcome["error_counts"]))
