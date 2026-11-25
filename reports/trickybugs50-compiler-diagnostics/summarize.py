"""Summarize paired compiler diagnostics from the four-field JSONL export."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path


WARNING = re.compile(r"^(?P<file>[^:\n]+):\d+(?::\d+)?:\s+warning:\s+(?P<message>.*)$")
OPTION = re.compile(r"\[([^\[\]]+)\]\s*$")
SIDES = ("reference", "incorrect")


def source_warnings(log):
    """Count primary warnings located in the input translation unit."""
    inputs = {Path(arg).name for arg in log["argv"] if arg.endswith(".cpp")}
    groups = Counter()
    for stream in (log["stderr"], log["stdout"]):
        for line in stream.splitlines():
            warning = WARNING.match(line)
            if warning and Path(warning["file"]).name in inputs:
                group = OPTION.search(warning["message"])
                groups[group[1] if group else "(unnamed)"] += 1
    return groups


def summarize(path):
    statuses, warnings, coverage, overlap = {}, {}, {}, {}
    silent, identical_streams = {}, Counter()
    rows = 0
    with path.open(encoding="utf-8") as stream:
        for rows, line in enumerate(stream, 1):
            record = json.loads(line)
            logs = {
                side: {log["profile"]: log for log in record[f"{side}_compile_logs"]}
                for side in SIDES
            }
            if logs["reference"].keys() != logs["incorrect"].keys():
                raise ValueError(f"unpaired profiles on row {rows}")
            for profile in logs["reference"]:
                if profile not in statuses:
                    statuses[profile] = {side: Counter() for side in SIDES}
                    warnings[profile] = {side: Counter() for side in SIDES}
                    coverage[profile] = {side: Counter() for side in SIDES}
                    overlap[profile] = Counter()
                    silent[profile] = Counter()
                counts = {}
                for side in SIDES:
                    log = logs[side][profile]
                    statuses[profile][side][log["status"]] += 1
                    counts[side] = source_warnings(log)
                    warnings[profile][side].update(counts[side])
                    coverage[profile][side].update(counts[side].keys())
                    if log["status"] == "ok" and not (log["stdout"] or log["stderr"]):
                        silent[profile][side] += 1
                if any(logs[side][profile]["status"] != "ok" for side in SIDES):
                    overlap[profile]["incomplete_pair"] += 1
                    continue
                pattern = tuple(side for side in SIDES if counts[side])
                overlap[profile]["+".join(pattern) or "neither"] += 1
                if all(logs["reference"][profile][s] == logs["incorrect"][profile][s]
                       for s in ("stdout", "stderr")):
                    identical_streams[profile] += 1
    return {
        "pairs": rows,
        "profiles": {
            p: {
                "status": statuses[p],
                "successful_with_empty_stdout_and_stderr": silent[p],
                "successful_pairs_with_identical_stdout_and_stderr": identical_streams[p],
                "paired_source_warnings_on_success": overlap[p],
                "source_warning_events": warnings[p],
                "sources_by_warning_group": coverage[p],
            }
            for p in statuses
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jsonl", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.jsonl), ensure_ascii=False, indent=2))
