"""Summarize completed differential executions and retain bounded resource evidence."""
from collections import Counter


def resources(execution):
    return {key: execution.metrics[key] for key in ("cpu_seconds", "peak_memory_bytes", "wall_seconds")
            if key in execution.metrics}


def reference_failure(obs):
    result = obs.get("reference", {})
    status = result.get("execution_status", "unknown")
    return status if status != "success" else "incomplete_capture"


def update_peaks(peaks, obs, limits):
    """Two cases per target, ranked by the larger measured fraction of CPU or RAM."""
    for target, row in obs["outcomes"].items():
        measured = row.get("resources", {})
        if not row.get("executed") or row["status"] == "inconclusive" or not measured:
            continue
        fractions = {}
        for resource, field in (("cpu", "cpu_seconds"), ("memory", "peak_memory_bytes")):
            limit = limits.get(resource, {}).get("effective")
            if limit and field in measured:
                fractions[resource] = round(measured[field] / limit, 5)
        if not fractions:
            continue
        record = {"case_id": obs["id"], "bytes": obs["stdin"]["bytes"], "stdin_prefix": obs["stdin"]["text"][:64],
                  "generator_index": obs.get("generator_index"), "submission": measured,
                  "reference": obs["reference"]["resources"], "limit_fractions": fractions}
        entries = [r for r in peaks.get(target, []) if r["case_id"] != obs["id"]] + [record]
        peaks[target] = sorted(entries, key=lambda r: -max(r["limit_fractions"].values()))[:2]


def summarize(observations, target_limit=8):
    outcomes, peaks, issues = {}, {}, Counter()
    samples = []
    pairs = successes = 0
    for obs in observations:
        if obs["reference_issue"]:
            reason = reference_failure(obs)
            issues[reason] += 1
            if len(samples) < 2:
                samples.append({"case_id": obs["id"], "reason": reason, "stdin": obs["stdin"],
                                **obs["reference"]})
        else:
            successes += 1
        for target, row in obs["outcomes"].items():
            counts = outcomes.setdefault(target, Counter())
            counts[row["status"]] += 1
            pairs += bool(row.get("executed"))
            sample = row.get("resources", {})
            cpu = sample.get("cpu_seconds")
            if cpu is not None and (target not in peaks or cpu > peaks[target]["cpu_seconds"]):
                peaks[target] = {"case_id": obs["id"], **sample}
    return {"outcome_counts": dict(list(outcomes.items())[:target_limit]),
            "highest_cpu": dict(list(peaks.items())[:target_limit]),
            "reference_successes": successes, "executed_target_pairs": pairs,
            "reference_failures": dict(issues), "reference_failure_samples": samples}
