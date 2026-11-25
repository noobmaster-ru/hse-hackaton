"""Recount monitored wall time from the two original validator experiment archives."""

import argparse
import hashlib
import json
import math
import re
import tarfile
from collections import Counter, defaultdict
from pathlib import Path


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def observations(node):
    if isinstance(node, dict):
        if "container" in node and "elapsed_seconds" in node:
            yield node
        else:
            for value in node.values():
                yield from observations(value)
    elif isinstance(node, list):
        for value in node:
            yield from observations(value)


def stats(entries):
    if not entries:
        return {"count": 0}
    slowest = max(entries, key=lambda e: (e["elapsed"], e["source"]))
    return {
        "count": len(entries),
        "limits_seconds": sorted({e["limit"] for e in entries}),
        "max_elapsed_seconds": slowest["elapsed"],
        "max_observation_source": slowest["source"],
        "wall_timeout_true": sum(e["timeout"] for e in entries),
        "elapsed_at_or_above_limit": sum(e["elapsed"] >= e["limit"] for e in entries),
        "at_or_above_limit_without_flag": sum(
            e["elapsed"] >= e["limit"] and not e["timeout"] for e in entries
        ),
    }


def recount(run):
    trace_file = run / "private-validator-traces.tar.gz"
    sample_file = run / "final-sample-evidence.tar.gz"
    records = {}
    repeats = Counter()

    def register(obs, phase, source):
        cid = obs["container"]
        elapsed = obs["elapsed_seconds"]
        limit = obs["limits"]["time_seconds"]["value"]
        timed_out = obs["wall_timeout"]
        if not cid or not math.isfinite(elapsed) or elapsed < 0 or limit <= 0 or type(timed_out) is not bool:
            raise ValueError(f"invalid observation at {source}")
        reading = dict(elapsed=elapsed, limit=limit, timeout=timed_out, image_id=obs["image_id"])
        if cid in records:
            if any(records[cid][key] != value for key, value in reading.items()):
                raise ValueError(f"conflicting observations at {source}")
            repeats[phase] += 1
        else:
            records[cid] = dict(**reading, group=phase, source=source)

    with tarfile.open(trace_file) as tar:
        meta = json.load(tar.extractfile("metadata.json"))
        for member in tar:
            if member.isfile() and re.fullmatch(r"results/[^/]+/(input|output)/events\.jsonl", member.name):
                for line_no, line in enumerate(tar.extractfile(member), 1):
                    event = json.loads(line)
                    for obs in observations(event):
                        register(obs, event["name"], f"{member.name}#{line_no}")
    with tarfile.open(sample_file) as tar:
        for member in tar:
            match = re.fullmatch(
                r"(official|heldout)-evidence/[^/]+/(?:input|output)/sample-\d+(-with-output)?\.json",
                member.name,
            )
            if match and member.isfile():
                group = match[1] if match[2] is None else "official_with_output"
                register(json.load(tar.extractfile(member))["observation"], group, member.name)
    experiment = list(records.values())
    for name in ("syntax_probe_good", "syntax_probe_bad"):
        register(meta[name]["observation"], "environment_preflight", "metadata.json#" + name)

    by_group = defaultdict(list)
    for record in records.values():
        by_group[record["group"]].append(record)
    return {
        "source_revision": meta["source_git_revision"],
        "archive_sha256": {p.name: sha256(p) for p in (trace_file, sample_file)},
        "image_ids": sorted({r["image_id"] for r in records.values()}),
        "all_experiment_calls": stats(experiment),
        "per_group": {k: stats(v) for k, v in sorted(by_group.items())},
        "duplicate_mentions_by_event": dict(sorted(repeats.items())),
        "unique_calls_including_environment_preflight": len(records),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="directory containing the two .tar.gz evidence files")
    print(json.dumps(recount(parser.parse_args().run), indent=2))
