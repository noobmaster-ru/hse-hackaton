"""Post-search audit of every grid triple in the already frozen abc127_e subdomain."""
import argparse
from collections import Counter
from pathlib import Path
import json
import sys

parser = argparse.ArgumentParser()
parser.add_argument("frozen", type=Path)
parser.add_argument("dataset", type=Path)
parser.add_argument("manifest", type=Path)
parser.add_argument("destination", type=Path)
args = parser.parse_args()
sys.path.insert(0, str(args.frozen.resolve() / "ablation"))
from study import replay, study_config, taskset, write

task = "abc127_e"
programs = taskset(args.dataset, json.loads(args.manifest.read_bytes()), task, Path("."), "full")
inputs = {}
for height in range(1, 17):
    for width in range(1, 16 // height + 1):
        for k in range(2, height * width + 1):
            key = f"{height}x{width}-{k}"
            inputs[key] = f"{height} {width} {k}\n".encode()
results = replay(programs, study_config("full"), args.destination, inputs)
write(args.destination / "outcomes.json", results)
write(args.destination / "counts.json", dict(task=task, eligible=len(inputs), outcomes=Counter(results.values()),
      domain="All positive N,M, 2 <= K <= N*M <= 16, one canonical whitespace representation per triple",
      accounting="Post-search independent audit, excluded from all arms and Oracle HSR", llm_calls=0))
