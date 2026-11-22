"""Paired micro-averages. The positive label is a correct submission."""

from collections import Counter


def ratio(numerator, denominator):
    return {
        "numerator": numerator, "denominator": denominator,
        "rate": numerator / denominator if denominator else None,
    }


def summarize(solutions, inputs):
    """Include every selected solution, even if infrastructure or budget halted work.

    Inputs contain one status per generated input occurrence (including duplicates).
    'targeted' means generation was actually attempted. 'confirmed' means the
    targeted submission reproduced a failure on its own checked input.
    The after verdict is evaluated on the union of the original and new tests.
    """
    rows = list(solutions)
    keys = {(r["problem_id"], r["id"]) for r in rows}
    if len(keys) != len(rows):
        raise ValueError("duplicate solution identity")
    final = {"pass", "fail"}
    for row in rows:
        if row["label"] not in {"correct", "incorrect"}:
            raise ValueError("unknown solution label")
        if any(row[k] not in final | {"infra", "pending"} for k in ("before", "after")):
            raise ValueError("unknown solution verdict")
        if any(type(row[k]) is not bool for k in ("confirmed", "targeted")):
            raise ValueError("confirmed and targeted must be booleans")
        if row["targeted"] and (row["before"] != "pass" or row["label"] != "incorrect"):
            raise ValueError("ineligible target")
        if row["confirmed"] and (not row["targeted"] or row["after"] != "fail"):
            raise ValueError("unsubstantiated hit")
        if row["before"] == "fail" and row["after"] == "pass":
            raise ValueError("augmented suite lost an original failure")
    eligible = [r for r in rows if r["label"] == "incorrect" and r["before"] == "pass"]
    targets = [r for r in eligible if r["targeted"]]
    paired = [r for r in rows if r["before"] in final and r["after"] in final]
    result = {
        "selected": len(rows), "paired": len(paired),
        "eligible_targets": len(eligible), "attempted_targets": len(targets),
        "target_coverage": ratio(len(targets), len(eligible)),
        "HSR": ratio(sum(r["confirmed"] for r in targets), len(targets)),
        "hits_per_eligible": ratio(sum(r["confirmed"] for r in targets), len(eligible)),
    }
    for stage in ("before", "after"):
        counts = Counter(r[stage] for r in rows)
        scores = {}
        for label, name, expected in (("correct", "TPR", "pass"), ("incorrect", "TNR", "fail")):
            cohort = [r for r in paired if r["label"] == label]
            scores[name] = ratio(sum(r[stage] == expected for r in cohort), len(cohort))
        result[stage] = {**scores, "verdict_counts": dict(counts)}
    statuses = Counter(i["status"] if isinstance(i, dict) else i for i in inputs)
    if statuses.keys() - {"valid", "invalid", "infra", "pending"}:
        raise ValueError("unknown input validation status")
    result["input_counts"] = dict(statuses)
    result["valid_inputs"] = ratio(statuses["valid"], statuses["valid"] + statuses["invalid"])
    result["validation_coverage"] = ratio(statuses["valid"] + statuses["invalid"], sum(statuses.values()))
    return result
