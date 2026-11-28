"""Summarize measurements reported by the sandbox."""
from collections import Counter


def resources(execution):
    return {key: execution.metrics[key] for key in ("cpu_seconds", "peak_memory_bytes", "wall_seconds")
            if key in execution.metrics}


def summarize(observations):
    outcomes = {}
    peaks = {}
    for obs in observations:
        for target, row in obs["outcomes"].items():
            counts = outcomes.setdefault(target, Counter())
            counts[row["status"]] += 1
            sample = row.get("resources", {})
            cpu = sample.get("cpu_seconds")
            if cpu is not None and (target not in peaks or cpu > peaks[target]["cpu_seconds"]):
                peaks[target] = {"case_id": obs["id"], **sample}
    return {"outcome_counts": outcomes, "highest_cpu": peaks}
