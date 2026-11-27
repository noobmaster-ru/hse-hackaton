"""Compare rendered Knowledge cards against independently matched raw case records."""

from collections import Counter
import hashlib
import json
import re


def rendered_blocks(event):
    request = event["input"]
    text = request["request"]["messages"][-1]["content"].encode()
    header = rb"^Retrieved Knowledge bundles \(([0-9]+) UTF-8 bytes\)\n(===DATA===+)\n"
    for match in re.finditer(header, text, re.MULTILINE):
        count = int(match[1])
        blob = text[match.end():match.end() + count]
        if (len(blob) == count and hashlib.sha256(blob).hexdigest() == request["bundle_id"]
                and text[match.end() + count:].startswith(b"\n" + match[2])):
            return json.loads(blob)["bundles"]
    raise ValueError("Actual request has no matching recorded Knowledge envelope")


def audit_context(run, split_rows, target_cases, patterns, recipes, partial):
    base_cases = {key for p in patterns.values() for key in p["case_ids"]}
    base_counts = {"patterns": len(patterns), "cases": len(base_cases), "recipes": len(recipes)}
    # This snapshot admits every pattern and recipe and their complete set of supporting cases.
    # Check the real counts in each reached run before using that base.
    if base_counts != {"patterns": 60, "cases": 63, "recipes": 61}:
        raise ValueError(f"Unexpected starting inventory for this snapshot: {base_counts}")
    totals = Counter()
    records = []
    for split in split_rows:
        task = split["task"]
        result = run / "pairs" / task / "result.json"
        if not result.is_file() and partial:
            continue
        pair = json.loads(result.read_bytes())
        assert pair["row"] == split["row"] and pair["task"] == task
        home = run / "state/runs" / pair["run_id"]
        report = json.loads((home / "report.json").read_bytes())
        k = report.get("knowledge") or {}
        excluded_cases = base_cases & target_cases[task]
        excluded_patterns = {key for key, p in patterns.items() if excluded_cases.intersection(p["case_ids"])}
        excluded_recipes = {key for key, r in recipes.items()
                            if excluded_cases.intersection(r["case_ids"]) or excluded_patterns.intersection(r["pattern_ids"])}
        expected = {"cases": len(excluded_cases), "patterns": len(excluded_patterns), "recipes": len(excluded_recipes)}
        issues = Counter()
        checks = Counter()
        for line in (home / "events.jsonl").open("rb"):
            event = json.loads(line)
            assert event["run_id"] == pair["run_id"]
            if event["name"] == "knowledge.retrieval":
                output = event["output"]
                checks["retrievals"] += 1
                issues["excluded_count_mismatches"] += int(output["excluded_counts"] != expected)
                unknown_holdout = "pre_extraction_target_holdout_unverified" in output["warnings"]
                issues["holdout_warning_mismatches"] += int(unknown_holdout != (not split["pre_extraction_rule"]))
                for rank in output["ranking"]:
                    checks["ranked_pattern_ids"] += 1
                    key = rank["pattern_id"]
                    issues["ineligible_ranked_pattern_ids"] += int(key not in patterns or key in excluded_patterns)
            elif event.get("kind") == "generation" and event["name"] == "knowledge_generator.knowledge_guided":
                checks["actual_requests"] += 1
                for b in rendered_blocks(event):
                    key = b["pattern"]["id"]
                    checks["rendered_pattern_ids"] += 1
                    issues["ineligible_rendered_pattern_ids"] += int(key not in patterns or key in excluded_patterns)
                    parent = patterns.get(key, {})
                    for group, excluded in (("cases", excluded_cases), ("recipes", excluded_recipes)):
                        singular = group[:-1]
                        linked = set(parent.get(singular + "_ids", ()))
                        references = b.get(singular + "_refs", [])
                        children = [child["id"] for child in b[group]] + references
                        checks["rendered_" + singular + "_ids_including_refs"] += len(children)
                        issues["ineligible_rendered_" + singular + "_ids"] += sum(
                            child not in linked or child in excluded for child in children)
        observed = k.get("excluded_counts")
        if checks["retrievals"]:
            if k["snapshot"]["eligible_counts"] != base_counts:
                raise ValueError("Recorded snapshot base does not match raw aggregate support")
            issues["report_count_mismatches"] += int(expected != observed)
        issues["generation_without_retrieval"] += int(bool(checks["actual_requests"]) and checks["retrievals"] != 1)
        issues["duplicate_retrievals"] += max(checks["retrievals"] - 1, 0)
        nonzero = {issue: n for issue, n in issues.items() if n}
        rep = {"row": split["row"], "task": task, "stratum": split["stratum"], "status": pair["status"],
               "expected_exclusions": expected, "reported_exclusions": observed, "checks": dict(checks),
               "issues": nonzero}
        records.append(rep)
        totals.update(checks)
        totals.update(nonzero)
        totals["rows_with_issues"] += bool(nonzero)
        totals["rows_without_retrieval"] += not checks["retrievals"]
        totals["retrieved_rows_with_related_aggregates"] += bool(checks["retrievals"] and excluded_patterns)
    if not partial and len(records) != 250:
        raise ValueError("Complete context audit requires all 250 rows")
    return {"rows": len(records), "partial": partial, "initial_eligible_counts": base_counts,
            "totals": dict(totals), "per_target": records}
