"""Join both completed ordered batches to source fingerprints, split evidence and reviews."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def verified_lines(path, expected):
    data = path.read_bytes()
    require(sha(data) == expected, f"Corrupt observations at {path}")
    return [json.loads(line) for line in data.splitlines()]


def reviews(path):
    rows = read(path)
    by_run = {row["run_id"]: row for row in rows}
    require(len(rows) == len(by_run), f"Duplicate adjudication in {path}")
    return by_run


def verdict(by_run, run_id, index, task, candidate):
    review = by_run.pop(run_id, None)
    if review is None:
        return None
    expect = review.get("input_sha256", review.get("stdin_sha256"))
    require(review["index"] == index and review.get("task", task) == task and candidate is not None
            and sha(candidate.encode()) == expect, f"Wrong review identity for {task}")
    return review["verdict"]


def combine(full, baseline, audit, full_review, baseline_review):
    meta, finished = read(full / "metadata.json"), read(full / "completion.json")
    batch = read(baseline / "batch.json")
    strata = read(audit)
    require(meta["dataset"]["manifest.json"] == batch["manifest_sha256"], "Manifest mismatch")
    require(meta["arm"] == "full-knowledge" and not meta["review_enabled"]
            and meta["split_mode"] == "exploratory", "Unexpected full arm")
    require(meta["workers"] == batch["workers"] and batch["status"] == "complete", "Incomplete baseline")
    require(datetime.fromisoformat(batch["finished_at"]) <= datetime.fromisoformat(meta["started_utc"]),
            "Overlapping experiment jobs")
    full_config = meta["config"]
    baseline_config = batch["config"]
    require(all(full_config["generation"]["strategies"].values()), "Missing full strategy")
    for key in ("model", "provider", "model_settings", "sandbox", "modules", "repairs", "validator_review"):
        require(full_config[key] == baseline_config[key], f"Different shared configuration {key}")
    frows = verified_lines(full / "observations.jsonl", finished["observations_sha256"])
    brows = verified_lines(baseline / batch["observations"], batch["observations_sha256"])
    require(len(frows) == batch["expected_pairs"] == len(strata) == 250, "Expected 250 paired tasks")
    left, right = reviews(full_review), reviews(baseline_review)
    counts = defaultdict(Counter)
    records = []
    for n, (identity, result, f, b, split) in enumerate(
            zip(meta["pairs"], finished["results"], frows, brows, strata, strict=True), 1):
        case = read(baseline / "cases" / f"{n:04d}" / "case.json")
        task = identity["task"]
        require(split["task"] == case["task"] == result["task"] == task and
                case["index"] == identity["row"] == result["row"] == split["row"] == n, f"Order mismatch on {n}")
        require(set(case["source_sha256"]) == {"statement", "reference", "submission"}
                and all(identity[key + "_sha256"] == val for key, val in case["source_sha256"].items())
                and f["statement"] == b["statement"] and sha(f["statement"].encode()) == identity["statement_sha256"],
                f"Input identity mismatch for {task}")
        fc, bc = f["candidate_input"], b["candidate_input"]
        fv = verdict(left, result["run_id"], n, task, fc)
        bv = verdict(right, case["run_id"], n, task, bc)
        a, z = fv == "confirmed_hack", bv == "confirmed_hack"
        group = "both" if a and z else "full_only" if a else "baseline_only" if z else "neither"
        for category in ("all", split["stratum"]):
            counts[category].update({"pairs": 1, "confirmed_full": int(a), "confirmed_baseline": int(z),
                                     group: 1, "exported_full": int(fc is not None),
                                     "exported_baseline": int(bc is not None),
                                     "same_selected_input": int(fc is not None and fc == bc)})
        records.append({"row": n, "task": task, "stratum": split["stratum"], "full_run_id": result["run_id"],
                        "baseline_run_id": case["run_id"], "full_verdict": fv, "baseline_verdict": bv})
    require(not left and not right, "Unmatched reviews")
    return {"manifest_sha256": batch["manifest_sha256"], "model": full_config["model"],
            "image": full_config["sandbox"]["image"], "workers_per_arm": meta["workers"], "strata": counts,
            "records": records, "candidate_hsr_or_oracle_at_k": None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("full", "baseline", "audit", "full-review", "baseline-review", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    report = combine(args.full, args.baseline, args.audit, args.full_review, args.baseline_review)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
