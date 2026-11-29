"""Check each frozen source once against the published samples in isolated Docker."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace

from demo import Case, judge
from study import Program, arguments, limit, study_config, write


def official_samples(statement, expected_count):
    parts = re.split(rb"^Sample (Input|Output) (\d+)\r?\n", statement, flags=re.MULTILINE)
    by_role = {"Input": {}, "Output": {}}
    for role, index, raw in zip(parts[1::3], parts[2::3], parts[3::3]):
        side = by_role[role.decode()]
        if int(index) in side:
            raise ValueError("Repeated official sample ID")
        side[int(index)] = raw.rstrip(b"\r\n") + b"\n"
    expected_ids = set(range(1, expected_count + 1))
    if any(set(side) != expected_ids for side in by_role.values()):
        raise ValueError("Official sample ID mismatch")
    return [Case(f"sample-{i}", by_role["Input"][i], by_role["Output"][i], "sample")
            for i in sorted(expected_ids)]


def run(args):
    manifest = json.loads(args.manifest.read_bytes())
    root = args.out / "preflight"
    root.mkdir(parents=True, exist_ok=False)
    cfg = study_config("full")
    result = {"basis": "Supplied public statement samples and their published outputs",
              "model_calls": 0, "image": cfg["sandbox"]["image"], "pairs": {}}
    for row in manifest["pairs"]:
        task = row["task"]
        raw = {k: (args.data / path).read_bytes() for k, path in row["paths"].items()}
        if {k: hashlib.sha256(v).hexdigest() for k, v in raw.items()} != row["sha256"]:
            raise ValueError(f"Source hash mismatch for {task}")
        statement = raw["statement"].decode()
        programs = SimpleNamespace(limits={name: limit(statement, name) for name in ("cpu", "memory")})
        suite = official_samples(raw["statement"], row["official_sample_count"])
        item = {}
        for role in ("reference", "submission"):
            folder = root / task / role
            outcomes = judge(task, programs, cfg, folder, Program(raw[role], "cpp"), suite)
            record = folder / "build" / "execution.json"
            build = json.loads(record.read_bytes())["status"] if record.is_file() else "infrastructure_error"
            counts = Counter(outcome["status"] for outcome in outcomes.values())
            item[role] = {"build_status": build, "sample_count": len(suite),
                          "sample_status_counts": dict(counts), "all_samples_pass": counts["pass"] == len(suite),
                          "evidence": f"{task}/{role}/results.json"}
        result["pairs"][task] = item
        write(root / "results.json", result)
        print(task, "preflight", {k: v["sample_status_counts"] for k, v in item.items()}, flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    run(arguments())
