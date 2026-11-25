"""Summarize recorded wall time across the three parts of the validator experiment."""
import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trickybugs50-followup-20261126"))
from wall_recount import observations, stats


def recount(run, controls):
    records = {}
    image = json.loads((run / "metadata.json").read_bytes())["image"]

    def register(obj, group, path):
        for o in observations(obj):
            if o.get("image_id") != image or o.get("phase") not in {"validator", "validator_input", "validator_syntax"}:
                raise ValueError(f"unexpected image or phase in {path}")
            row = dict(elapsed=o["elapsed_seconds"], timeout=o["wall_timeout"], limit=o["limits"]["time_seconds"]["value"])
            cid = o["container"]
            if cid in records:
                if any(records[cid][k] != v for k, v in row.items()):
                    raise ValueError(f"contradictory duplicate: {cid}")
                continue
            records[cid] = dict(**row, group=group, source=path)

    for file in sorted((run / "results").glob("*/*/events.jsonl")):
        for i, raw in enumerate(file.read_bytes().splitlines(), 1):
            register(json.loads(raw), "generation", f"{file.relative_to(run)}#{i}")
    for file in sorted((run / "external-evidence").glob("*/*/*.json")):
        register(json.loads(file.read_bytes()), "external", str(file.relative_to(run)))
    for file in sorted(controls.glob("*.json")):
        register(json.loads(file.read_bytes()), "output_format", file.name)
    by_group = defaultdict(list)
    for row in records.values():
        by_group[row["group"]].append(row)
    if set(by_group) != {"generation", "external", "output_format"}:
        raise ValueError("missing observations from an experiment phase")
    return {"all": stats(list(records.values())), "by_group": {k: stats(v) for k, v in by_group.items()}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output_format_raw", type=Path)
    args = parser.parse_args()
    print(json.dumps(recount(args.run, args.output_format_raw), indent=2, sort_keys=True))
