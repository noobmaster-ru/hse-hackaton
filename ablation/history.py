"""Reconstruct historical effort prefixes from existing search and independent audit logs."""
import argparse
import csv
import hashlib
import json
import re
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# A prefix includes work completed under the last in-budget call.
CUTS = {
    "calls": [0, 1, 5, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200, 250, 300, 350, 400],
    "inputs": [0, 1, 5, 10, 25, 50, 100, 200, 300, 500, 750, 1000, 1500],
    "search_executions": [0, 10, 50, 100, 250, 500, 1000, 2000, 3000, 4000, 5000],
    "known_tokens": [0, 10000, 50000, 100000, 250000, 500000, 1000000, 2000000,
                     4000000, 8000000, 12000000, 16000000],
    "seconds": [0, 10, 30, 60, 120, 240, 480, 900, 1800, 2700, 3600, 5400],
}
MEASURES = ("calls", "inputs", "search_executions", "known_tokens", "unknown_token_calls",
            "accepted", "oracle", "started", "active", "unstarted")


def timestamp(value):
    return datetime.fromisoformat(value).timestamp()


def reconstruct(events, pairs_by_task, audit, start_time):
    """Count each observed candidate at its own case or confirmation event."""
    planned = set().union(*pairs_by_task.values())
    started, active, closed, confirmed, found = set(), set(), set(), set(), set()
    calls = inputs = executions = tokens = unknown = 0

    def snapshot(now):
        return dict(calls=calls, inputs=inputs, search_executions=executions, known_tokens=tokens,
                    unknown_token_calls=unknown, seconds=round(max(0, now - start_time), 6),
                    accepted=len(confirmed), oracle=len(found), started=len(started),
                    active=len(active - closed), unstarted=len(planned - started))

    points = [snapshot(start_time)]
    for moment, _, task, event in events:
        name, data = event["name"], event.get("input", {})
        if name == "llm_request_started":
            calls += 1
            started.update(pairs_by_task[task])
            active.update(pairs_by_task[task])
        elif name == "llm_request_completed":
            count = (event.get("usage") or {}).get("total_tokens")
            if count is None:
                unknown += 1
            else:
                tokens += count
        elif name == "case_completed":
            inputs += 1
            executions += 1 + sum(out.get("executed", False) for out in event["output"]["outcomes"].values())
            found.update(audit["cases"].get((task, data["id"], data["sha256"]), ()))
        elif name == "verification_completed" and event["output"].get("verified"):
            key = (task, data["candidate_id"], event["output"]["input_sha256"])
            if key in audit["finals"]:
                target, accepted = audit["finals"][key]
                closed.add(target)
                if accepted:
                    confirmed.add(target)
        elif name == "harness_finished":
            active.difference_update(pairs_by_task[task])
        else:
            continue
        points.append(snapshot(moment))
    return points


def prefix(points, axis, limit):
    # Work by index to handle several events with identical budget values.
    from bisect import bisect_right
    index = bisect_right(points, limit, key=lambda point: point[axis]) - 1
    return points[index]


def materialize(label, path):
    with zipfile.ZipFile(path) as z:
        name, = (n for n in z.namelist() if re.fullmatch(r"full/[^/]+/result.json", n))
        run = json.loads(z.read(name))
        corpus, final = [json.loads(z.read(f"independent-{mode}/result.json")) for mode in ("corpus", "final")]
        if not run["run_id"] == corpus["run_id"] == final["run_id"]:
            raise ValueError("Search and audits must refer to the same run")
        audit = dict(cases=defaultdict(set), finals={})
        for task, candidates in corpus["tasks"].items():
            for v in candidates.values():
                if v["outcome"] == "accepted":
                    audit["cases"][task, v["case_id"], v["input_sha256"]].add(v["target"])
        for task, candidates in final["tasks"].items():
            for candidate, v in candidates.items():
                audit["finals"][task, candidate, v["input_sha256"]] = (v["target"], v["outcome"] == "accepted")
        pairs = {task: set(row["submissions"]) for task, row in run["inventory"].items()}
        if sum(map(len, pairs.values())) != run["planned_pairs"]:
            raise ValueError("Incomplete inventory")
        by_task = {}
        for task in pairs:
            event_file = f"full/{run['run_id']}/tasks/{task}/events.jsonl"
            events = []
            if event_file in z.NameToInfo:
                with z.open(event_file) as stream:
                    for e in map(json.loads, stream):
                        if e["name"] in ("llm_request_started", "llm_request_completed", "case_completed",
                                         "verification_completed", "harness_finished"):
                            events.append((timestamp(e["timestamp"]), e["sequence"], task, e))
            by_task[task] = events
    merged = sorted(event for sequence in by_task.values() for event in sequence)
    points = reconstruct(merged, pairs, audit, timestamp(run["started_at"]))
    end = dict(points[-1], seconds=round(timestamp(run["finished_at"]) - timestamp(run["started_at"]), 6))
    points.append(end)
    expected = {"calls": run["llm_calls"], "inputs": run["unique_inputs"],
                "search_executions": run["reference_executions"] + run["submission_executions"],
                "known_tokens": run["token_usage"]["total_tokens"]["known_sum"],
                "unknown_token_calls": run["token_usage"]["total_tokens"]["unknown_calls"],
                "accepted": final["accepted_pairs"], "oracle": corpus["accepted_pairs"]}
    for key, value in expected.items():
        if end[key] != value:
            raise ValueError(f"{label}: {key}: timeline {end[key]} vs source {value}")

    rows = []
    for axis, cuts in CUTS.items():
        for value in sorted({x for x in cuts if x <= end[axis]} | {end[axis]}):
            rows.append(dict(series=label, scope="batch", axis=axis, cutoff=value, planned=run["planned_pairs"],
                             **prefix(points, axis, value)))
    task_points = {task: reconstruct(events, {task: pairs[task]}, audit, events[0][0] if events else 0)
                   for task, events in by_task.items()}
    for count in (1, 5, 10, 15, 20, 30, 40):
        values = [prefix(timeline, "calls", count) for timeline in task_points.values()]
        combined = {key: sum(v[key] for v in values) for key in MEASURES}
        rows.append(dict(series=label, scope="per_task", axis="calls", cutoff=count,
                         planned=run["planned_pairs"], **combined, seconds=""))
    meta = dict(series=label, route=run.get("route", run["provider"]), model=run["model"], run_id=run["run_id"],
                archive=path.name, archive_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                evaluator=final["evaluator_commit"], image=final["image_id"], planned=run["planned_pairs"],
                local=run["locally_verified_pairs"], corpus_outcomes=corpus["counts"],
                final_outcomes=final["counts"], stop_reason=run["stop_reason"], **end)
    return rows, meta


def plot(rows, series, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4.8), sharey=True)
    for ax, key, title in zip(axes, ("accepted", "oracle"), ("Подтверждённый финал", "Принятый кандидат в поиске")):
        for name in series:
            points = [r for r in rows if r["series"] == name and r["scope"] == "per_task"]
            ax.plot([p["cutoff"] for p in points], [100*p[key]/p["planned"] for p in points],
                    marker="o", markersize=3.8, label=name)
        ax.set_title(title)
        ax.set_xlabel("Физические запросы на задачу")
        ax.set_xticks([1, 5, 10, 15, 20, 30, 40])
        ax.grid(axis="y", alpha=.2)
    axes[0].set_ylabel("Доля от всех 50 пар, %")
    axes[0].set_ylim(0, 80)
    axes[1].legend(loc="lower right", frameon=False, fontsize=8)
    fig.suptitle("Исторические серии на очном наборе")
    fig.tight_layout()
    fig.savefig(path, dpi=180)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--series", action="append", nargs=2, metavar=("LABEL", "ZIP"), required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rows, meta = [], []
    for label, archive in args.series:
        series_rows, info = materialize(label, Path(archive))
        rows.extend(series_rows)
        meta.append(info)
    with (args.out / "historical_prefixes.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    (args.out / "historical_runs.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    plot(rows, [item["series"] for item in meta], args.out / "historical_hsr.png")


if __name__ == "__main__":
    main()
