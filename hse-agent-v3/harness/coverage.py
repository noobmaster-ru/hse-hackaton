"""Summaries of measured observations from this session's executions."""


def resources(execution):
    return {key: execution.metrics[key] for key in ("cpu_seconds", "peak_memory_bytes", "wall_seconds")
            if key in execution.metrics}


def summarize(cases, matrix, ids):
    sizes, maxima = [], {}
    for case_id in ids:
        case = cases[case_id]
        measured = [(target, row["resources"]) for target, row in matrix[case_id].items()
                    if row.get("executed")]
        if measured:
            sizes.append(case["size"])
        for role, sample in [("reference", case["reference_resources"]), *measured]:
            for metric, value in sample.items():
                if metric not in maxima or value > maxima[metric]["value"]:
                    maxima[metric] = {"value": value, "id": case_id, "role": role}
    return {"tested_inputs": len(sizes), "input_size_bytes": [min(sizes), max(sizes)] if sizes else [],
            "maxima": maxima}
