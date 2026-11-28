"""Offline, predefined mathematical controls for the open navigation, graph and polygon pairs."""
import argparse
from pathlib import Path
import time
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import configuration
from harness.runtime.trace import Trace
from harness.contracts import contract_for
from harness.dataset import TaskSet
from harness.engine import ExperimentEngine
from harness.families.constructive import PAIR_SWEEP_CASES
from harness.families.graphs import TINY_PERIOD


# Each complete block uses a single fixed seed, preserving the relations
# between base cases and their isomorphic or neighboring controls.
SWEEPS = {
    "3": [("rotated_pair_sweep", PAIR_SWEEP_CASES, 15), ("prefix_cost_crossover", 18, 1),
          ("prefix_cost_crossover", 18, 26)],
    "8": [("tiny_multigraphs", TINY_PERIOD, 1)],
    "10": [("lattice_slivers", 24, 1), ("lattice_slivers", 24, 100), ("vertex_neighborhoods", 25, 10)],
}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--submissions", nargs="+", required=True)
    args = p.parse_args()
    cfg = configuration(ROOT/"config.json")
    grouped = {}
    for sid in args.submissions:
        pid = sid.partition("-")[0]
        if pid not in SWEEPS or sid in grouped.setdefault(pid, []):
            p.error("select distinct IDs for the supported domains")
        grouped[pid].append(sid)
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    result = {"llm_calls":0, "mode":"offline_semantic_controls","tasks":{}}
    top = Artifacts(args.out)
    for pid, ids in grouped.items():
        task = TaskSet.load(args.dataset / pid, cfg, ids)
        contract = contract_for(task.contract_id)
        files = Artifacts(args.out / "tasks" / pid)
        task.save(files)
        trace = Trace("sweep-"+pid,files.root,cfg)
        with ExperimentEngine(task, cfg, files, trace, contract=contract, max_shared=200, max_target=0,
                              deadline=time.monotonic()+300) as engine:
            batches = []
            for name, count, scale in SWEEPS[pid]:
                if engine.complete:
                    break
                outcome = engine.run_family(name, count=count, scale=scale, seed=19)
                if "error" in outcome:
                    raise ValueError(outcome["error"])
                batches.append({"name":name,"scale":scale,"requested":count,"tested":outcome["tested"],
                                "duplicates":outcome["duplicates"],"rejected":outcome["invalid"]})
        report = engine.report("control_domains_tested")
        report.update(batches=batches, llm_calls=0)
        trace.finish("completed")
        files.json("result.json",report)
        result["tasks"][pid]=report
        top.json("result.json",result)
        print(pid, report["unique_inputs"], {s:v["status"] for s,v in report["solutions"].items()}, flush=True)


if __name__ == "__main__":
    main()
