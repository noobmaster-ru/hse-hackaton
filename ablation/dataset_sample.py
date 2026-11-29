"""Freeze a public TrickyBugs50 sample without reading any model outcomes."""
import argparse
import hashlib
import json
from pathlib import Path
import random

SEED = 20261129
COUNT = 15
LIST_ANSWERS = {"abc160_d", "arc061_b"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def select(root):
    provenance = json.loads((root / "provenance.json").read_text())
    entries = json.loads((root / "manifest.json").read_text())
    rows = sorted(provenance["pairs"], key=lambda row: row["task"])
    by_task = {Path(entry["statement"]).parent.name: entry for entry in entries}
    if len(by_task) != 50 or len(rows) != 50 or {row["task"] for row in rows} != set(by_task):
        raise ValueError("Expected exactly 50 distinct matching task IDs")
    random.Random(SEED).shuffle(rows)
    pairs = []
    for position, row in enumerate(rows[:COUNT], 1):
        task = row["task"]
        files = by_task[task]
        hashes = {role: digest(root / path) for role, path in files.items()}
        if hashes != row["sha256"]:
            raise ValueError(f"Source changed: {task}")
        pairs.append({
            "position": position, "task": task, "title": row["title"],
            "trickybugs_id": row["trickybugs_id"], "source_row": row["row"],
            "difficulty": row["source_difficulty"], "source_url": row["task_url"],
            "statement_language": "en", "program_language": "C++",
            "answer_format": ("integer lines" if task in LIST_ANSWERS else
                              "Yes/No" if task == "agc034_a" else "integer"),
            "paths": files, "sha256": hashes,
            "official_sample_count": row["sample_pairs"],
            "cpu_seconds": row["time_seconds"], "memory_mib": row["memory_mib"],
            "reference_id": row["archive_sources"]["reference"],
            "submission_id": row["archive_sources"]["submission"],
        })
    return {
        "dataset": provenance["dataset"], "release": provenance["release"],
        "manifest_sha256": digest(root / "manifest.json"),
        "provenance_sha256": digest(root / "provenance.json"),
        "seed": SEED, "population": len(rows), "sample_size": COUNT,
        "selection": "Sort all 50 distinct task IDs lexicographically, shuffle with Python random.Random(seed), take first 15 in order. Each task has one supplied reference and target. No outcome-based replacements.",
        "metric_scope": "Only semantic wrong answers on valid inputs with both processes exiting normally qualify. The corpus provenance does not label the historical failure type.",
        "pairs": pairs,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(select(args.dataset), indent=2, ensure_ascii=False) + "\n")
