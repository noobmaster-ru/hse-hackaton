"""Compare the two runs on identical statements, official controls and fixed archive bytes."""

from collections import Counter
import json
from pathlib import Path


def load_rows(path):
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    indexed = {(r["task"], r["kind"]): r for r in rows}
    if len(indexed) != len(rows) or len(rows) != 100:
        raise ValueError(f"expected 100 different role rows in {path}")
    return indexed


def compare(root):
    old = root.parent / "trickybugs50-validator-evaluation"
    official = load_rows(old / "official-samples.jsonl")
    fixed = load_rows(old / "heldout-checks.jsonl")
    new = load_rows(root / "external-checks.jsonl")
    whitespace = json.loads((root.parent / "trickybugs50-followup-20261126" / "whitespace.json").read_bytes())
    if fixed.keys() != official.keys() or fixed.keys() != new.keys():
        raise ValueError("different task cohorts")
    changes = {"input": {}, "output": {}}
    for key, row in new.items():
        before, old_archive = official[key], fixed[key]
        if before["statement_sha256"] != row["statement_sha256"]:
            raise ValueError(f"{key}: statement changed")
        if row["stage_status"] == "accepted":
            if len(before["case_hashes"]) != len(row["official"]):
                raise ValueError(f"{key}: missing controls")
            for old_hashes, probe in zip(before["case_hashes"] + old_archive["case_hashes"],
                                         row["official"] + [row["fixed_archive"]], strict=True):
                if probe["stdin_sha256"] != old_hashes[0] or (
                    key[1] == "output" and probe["stdout_sha256"] != old_hashes[1]
                ):
                    raise ValueError(f"{key}: probe payload changed")
        old_status = before["stage_status"]
        if old_status == "accepted":
            old_status = "pass" if before["all_samples_passed"] and old_archive["all_samples_passed"] else "failed_controls"
        now = row["stage_status"]
        if now == "accepted":
            probes = row["official"] + [row["fixed_archive"]]
            now = "pass" if all(p["status"] == "accept" for p in probes) else "failed_controls"
        changes[key[1]].setdefault(old_status, Counter())[now] += 1
    nbsp = {}
    for item in whitespace["rows"]:
        if "nbsp" not in item:
            continue
        row = new[item["task"], "input"]
        now = row["stage_status"]
        if now == "accepted":
            if row["fixed_archive"]["stdin_sha256"] != item["input_sha256"]:
                raise ValueError("previous supplementary control used a different input")
            now = row["nbsp"]["status"] if row["nbsp"] else "original_not_accepted"
        nbsp.setdefault(item["nbsp"], Counter())[now] += 1
    return {"combined_controls_previous_to_current": changes, "prior_14_nbsp_previous_to_current": nbsp}


if __name__ == "__main__":
    print(json.dumps(compare(Path(__file__).resolve().parent), indent=2, sort_keys=True))
