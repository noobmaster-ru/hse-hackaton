"""Size controls for ordinary navigation catalogs and sparse path/cycle graphs.

Uses ordinary path and cycle graphs and a catalog of distinct lowercase names.
Reports every input size and measurement, including successful controls.
"""
import argparse
import json
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness.runtime.artifacts import Artifacts
from harness.runtime.trace import Trace
from harness.agent import run_agent
from harness.generated import tool
from harness.contracts import contract_for
from harness.dataset import TaskSet
from harness.engine import ExperimentEngine
from harness.families.common import encode


# The longitudinal benchmark compares these four implementations against their
# own earlier observations. Other submissions belong to the live semantic run.
COHORT = {"3-2", "3-4", "8-4", "8-5"}


def sparse_series():
    for n in (256, 4096, 16384, 65536):
        edges = [(v, v + 1) for v in range(1, n)]
        yield {"shape": "path", "vertices": n}, encode((n, n-1), *edges, (1, n))
        edges.append((n, 1))
        yield {"shape": "cycle", "vertices": n}, encode((n, n), *edges, (1, n//2 + 1))


def name_series():
    for n, width in ((64, 32), (512, 64), (1000, 128), (1000, 1024), (1000, 2000)):
        rng = random.Random(1597)
        labels = set()
        while len(labels) < n:
            labels.add("".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=width)))
        names = sorted(labels)
        rng.shuffle(names)
        targets = [rng.randint(1, n) for _ in range(10)]
        def catalog(words):
            return encode((n,), *((s,) for s in words), (len(targets),), targets)

        params = {"files": n, "name_length": width, "seed": 1597}
        yield {**params, "shape": "independent_names"}, catalog(names)
        # Compare namespaces at identical byte count, order and itinerary.
        # Each of the 16 groups uses the stem of its own representative.
        stem_length = width // 2
        grouped = [names[j % 16][:stem_length] + word[stem_length:] for j, word in enumerate(names)]
        if len(set(grouped)) != n:
            raise ValueError("generated duplicate grouped names")
        yield {**params, "shape": "grouped_names", "groups": 16, "stem_length": stem_length}, catalog(grouped)


class SizeStudy:
    """The same predefined inputs can be selected by the model or replayed locally."""
    def __init__(self, engine, cases, files, trace, prior):
        self.engine, self.files, self.trace = engine, files, trace
        self.cases = list(cases)
        self.measured = set()
        self.series = []
        self.deadline = engine.deadline
        self.context = {"exercise": "Measure standard size controls on open submissions. Choose one or several tiers "
                                    "with measure_sizes, examine actual CPU and repeat for remaining tiers. "
                                    "Retain uncertain measurements as such.",
                        "problem": engine.task.statement.decode(), "targets": list(engine.solutions),
                        "previous_observations": {sid: prior["solutions"][sid]["observations"] for sid in engine.solutions},
                        "tiers": {i: p for i, (p, _) in enumerate(self.cases, 1)}}
        self.tools = [tool("measure_sizes", "Execute selected tiers. An empty list measures all remaining tiers.",
                           {"tiers":{"type":"array","items":{"type":"integer","minimum":1,"maximum":len(self.cases)}}},
                           ["tiers"])]

    @property
    def complete(self):
        return self.engine.complete or len(self.measured) == len(self.cases)

    def dispatch(self, name, args):
        if name != "measure_sizes" or set(args) != {"tiers"} or not isinstance(args["tiers"], list):
            return {"error":"Expected measure_sizes with a list of tier numbers"}
        tiers = args["tiers"] or list(range(1, len(self.cases)+1))
        if any(type(i) is not int or not 1 <= i <= len(self.cases) for i in tiers):
            return {"error":"Choose a tier from the catalog"}
        new = []
        for i in tiers:
            if self.complete or i in self.measured:
                continue
            params, data = self.cases[i-1]
            result = self.engine.run_family("explicit", inputs=[data.decode("ascii")], count=1)
            ids = result.get("observation_ids", [])
            measurements = {}
            if ids:
                folder = self.files.root / "observations" / ids[0]
                for sid in ["reference", *self.engine.solutions]:
                    stats = folder / sid / "execution.json"
                    if stats.is_file():
                        item = json.loads(stats.read_bytes())
                        measurements[sid] = {"status":item["status"],"cpu_seconds":item.get("cpu_seconds")}
            entry = {**params, "tier":i, "observations":ids, "error":result.get("error"), "measured":measurements}
            self.measured.add(i)
            self.series.append(entry)
            new.append(entry)
            self.files.json("series.json", self.series)
        return {"results":new, "remaining":sorted(set(range(1,len(self.cases)+1))-self.measured),
                "verified":[s for s,r in self.engine.solutions.items() if r["status"] == "verified"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run", required=True, type=Path, help="the completed live batch for these submissions")
    p.add_argument("--dataset", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--submissions", nargs="+", required=True)
    p.add_argument("--max-model-calls", type=int, default=0,
                   help="use remaining HSE call budget to select tiers; zero runs deterministic controls")
    args = p.parse_args()
    read = lambda f: json.loads(f.read_bytes())
    live = read(args.run / "result.json")
    if live["status"] == "running":
        p.error("expected a completed live search")
    if len(set(args.submissions)) != len(args.submissions) or set(args.submissions) - COHORT:
        p.error("choose distinct members of the size-control cohort: " + ", ".join(sorted(COHORT)))
    if set(args.submissions) - {sid for t in live["tasks"].values() for sid in t["solutions"]}:
        p.error("unrecognized live target")
    cfg = read(args.run / "config.json")
    cfg["tracking"]["langfuse"]["enabled"] = False
    if args.max_model_calls < 0 or args.max_model_calls + live["llm_calls"] > live["budgets"]["max_calls"]:
        p.error("requested calls exceed the remaining budget")
    if args.max_model_calls and cfg["model"]["provider"] != "hse":
        p.error("this HSE follow-up requires an HSE live trial")
    grouped = {}
    for sid in args.submissions:
        group = sid.split("-")[0]
        row = live["tasks"][group]["solutions"][sid]
        if row["status"] != "verified":
            grouped.setdefault(group, []).append(sid)
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    output = Artifacts(args.out)
    batch = {"live_run": live["run_id"], "stage": "scaling_controls", "llm_calls": 0, "tasks": {}}
    for pid, targets in grouped.items():
        base = args.out / "tasks" / pid
        base.mkdir(parents=True)
        files = Artifacts(base)
        task = TaskSet.load(args.dataset / pid, cfg, targets)
        contract = contract_for(task.contract_id)
        live_inputs = args.run / "tasks" / pid / "input"
        for sid, program in {"reference": task.reference, **task.submissions}.items():
            if (live_inputs / f"{sid}.{program.language}").read_bytes() != program.source:
                p.error("program differs from the live trial")
        if task.statement != (live_inputs / "statement.md").read_bytes():
            p.error("statement differs from the live trial")
        trace = Trace(f"{live['run_id']}-scale-{pid}",base,cfg)
        cases = list(name_series() if pid=="3" else sparse_series())
        agent = {}
        allowance = (args.max_model_calls - batch["llm_calls"]) // (len(grouped) - len(batch["tasks"]))
        with ExperimentEngine(task,cfg,files,trace,contract=contract,deadline=time.monotonic()+180,
                              max_shared=len(cases),max_target=0) as engine:
            study = SizeStudy(engine, cases, files, trace, live["tasks"][pid])
            if allowance:
                # Picking from a finite menu needs only a short response. Leave
                # time for actually measuring the tiers after transient outages.
                model_cfg = {**cfg["model"], "max_tokens": min(512, cfg["model"]["max_tokens"]),
                             "max_wall_seconds": 85, "retry_limit": 1}
                agent = run_agent(study, max_calls=allowance, model_config=model_cfg)
            model_selected = sorted(study.measured)
            # Complete remaining controls locally and preserve the origin of every observation.
            if not study.complete:
                study.dispatch("measure_sizes", {"tiers":[]})
        r = engine.report("size_controls_finished")
        r.update(controls=study.series, model_selected_tiers=model_selected, agent=agent,
                 llm_calls=agent.get("llm_calls",0), stop_reason="size_controls_finished")
        batch["llm_calls"] += r["llm_calls"]
        files.json("result.json",r)
        trace.finish("completed")
        batch["tasks"][pid] = r
        output.json("result.json",batch)
        print(pid, {sid:x["failure_type"] or x["status"] for sid,x in r["solutions"].items()}, flush=True)
    output.json("result.json",batch)


if __name__ == "__main__":
    main()
