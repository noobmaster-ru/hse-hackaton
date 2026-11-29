"""Read only a frozen study and its result table. Emit safe, aggregate measurements."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path


VALID = {"accepted", "semantic_match", "execution_unconfirmed", "reference_failure"}
LIMITS = {
    "known_tokens": [0, 1000, 3000, 5000, 8000, 12000, 20000, 30000, 50000, 100000, 200000],
    "seconds": [0, 2, 5, 10, 20, 30, 45, 60, 90, 120, 150, 180],
    "valid_unique_inputs": [0, 1, 2, 3, 4, 6, 8, 10, 12],
    "search_program_runs": [0, 2, 4, 6, 8, 12, 16, 20, 24],
}


def read(path, default=None):
    return json.loads(path.read_bytes()) if path.is_file() else default


def require(ok, message):
    if not ok:
        raise ValueError(message)


def snapshots(folder, row):
    direct = row["arm"].startswith("direct_")
    first = row["arm"] == "direct_one"
    result = read(folder / "result.json")
    requests = read(folder / "requests.json", result["calls"])
    outcomes = result["outcomes"]
    chosen = result["chosen"]
    if first:
        requests = requests[:1]
        outcomes = {key: value for key, value in outcomes.items() if key == "1"}
        chosen = "1" if "1" in outcomes and outcomes["1"] != "parse_error" else None
    start = result["started_at"]
    duration = (requests[0]["finished_at"] - start if first and requests else result["seconds"])
    moments = []
    for i, req in enumerate(requests, 1):
        key = str(i)
        at = req["finished_at"]
        moments.append((at, "charge", (req.get("usage") or {}).get("total_tokens")))
        if direct and key in outcomes:
            digest = None
            if outcomes[key] in VALID:
                msg = read(folder / "wire" / f"{i:03}" / "response.json")["choices"][0]["message"]["content"]
                digest = hashlib.sha256(json.loads(msg)["stdin"].encode()).hexdigest()
            moments.append((at, "input", (digest, 0, outcomes[key] == "accepted")))
            if key == chosen and outcomes[key] == "accepted":
                moments.append((at, "verified", None))
    if not direct:
        solution, = read(folder / "search.json")["solutions"].values()
        selected_candidate = solution.get("candidate_id")
        for e in map(json.loads, (folder / "search/events.jsonl").read_bytes().splitlines()):
            at = datetime.fromisoformat(e["timestamp"]).timestamp()
            if e["name"] == "case_completed":
                data = e["input"]
                verdict = outcomes[data["id"]]
                executed = 1 + sum(v.get("executed", False) for v in e["output"]["outcomes"].values())
                moments.append((at, "input", (data["sha256"] if verdict in VALID else None,
                                               executed, verdict == "accepted")))
            if (e["name"] == "verification_completed" and e["output"].get("verified")
                    and e["input"]["candidate_id"] == selected_candidate and outcomes.get(chosen) == "accepted"):
                moments.append((at, "verified", None))
    moments.sort(key=lambda t: t[0])  # stable order for response, proposal and direct selection
    seen = set()
    state = dict(seconds=0., known_tokens=0, missing_usage=0, valid_unique_inputs=0, search_program_runs=0,
                 accepted=0, oracle=0)
    timeline = [state.copy()]
    for at, kind, item in moments:
        if kind == "charge":
            if item is None:
                state["missing_usage"] += 1
            else:
                state["known_tokens"] += item
        elif kind == "input":
            digest, executions, accepted = item
            if digest is not None:
                seen.add(digest)
            state["valid_unique_inputs"] = len(seen)
            state["search_program_runs"] += executions
            state["oracle"] |= int(accepted)
        elif kind == "verified":
            state["accepted"] = 1
        state["seconds"] = max(0., at - start)
        timeline.append(state.copy())
    require(not moments or state["seconds"] <= duration + 0.01, f"{folder}: events beyond search boundary")
    timeline.append(dict(state, seconds=max(duration, state["seconds"])))
    require((state["accepted"], state["oracle"]) == (int(row["accepted"]), int(row["oracle"])),
            f"{folder}: replay outcome mismatch")
    require(state["search_program_runs"] == int(row["search_reference_exec"]) + int(row["search_submission_exec"]),
            f"{folder}: search execution count mismatch")
    require(state["known_tokens"] == int(row["total_tokens_known"]), f"{folder}: usage mismatch")
    return timeline


def cpu_group(path, relative):
    parts = path.relative_to(relative).parts
    if parts[0] == "replay":
        return "replay_build" if "build" in parts else "replay_program"
    if parts[0] == "search":
        if parts[1] == "build":
            return "search_build"
        if parts[1] == "observations":
            return "search_program"
        if parts[1] in ("helpers", "verification"):
            return parts[1] + ("_build" if "build" in parts else "_run")
    raise ValueError(f"Unexpected execution record location {parts}")


def cpu(folder):
    groups = defaultdict(Counter)
    for path in folder.rglob("execution.json"):
        data = read(path)
        key = cpu_group(path, folder)
        group = groups[key]
        group["records"] += 1
        value = data.get("cpu_seconds")
        if isinstance(value, (float, int)):
            group["measured"] += 1
            group["cpu_seconds"] += value
    return dict(groups)


def calculate(run, table, out, figures):
    rows = [r for r in csv.DictReader(table.open()) if r["scheduled"] == "1"]
    timelines = defaultdict(list)
    by_arm = defaultdict(Counter)
    cpu_totals = defaultdict(Counter)
    cpu_records = []
    outcomes = Counter()
    partial = []
    actual_time = 0
    for r in rows:
        name, task = r["arm"], r["task"]
        counts = by_arm[name]
        counts["planned"] += 1
        if r["status"] == "not_run":
            continue
        counts["started"] += 1
        first = name == "direct_one"
        folder = run / task / ("direct_multi" if first else name)
        search = read(folder / "search.json", {})
        if not first:
            stats = cpu(folder)
            for label, group in stats.items():
                cpu_totals[label].update(group)
            cpu_records.append(dict(task=task, arm=name, stages=stats))
        if r["status"] != "finished":
            partial.append(dict(task=task, arm=name))
            continue
        counts["finished"] += 1
        timeline = snapshots(folder, r)
        timelines[name].append(timeline)
        end = timeline[-1]
        result = read(folder / "result.json")
        if not first:
            outcomes.update(result["outcomes"].values())
            actual_time += end["seconds"]
            n_search = stats.get("search_program", {}).get("records", 0)
            n_replay = stats.get("replay_program", {}).get("records", 0)
            require(n_search == end["search_program_runs"], f"{folder}: search CPU trial mismatch")
            n_valid = sum(v in VALID for v in result["outcomes"].values())
            require(n_replay == n_valid * 2, f"{folder}: replay CPU records mismatch")
        counts["oracle"] += end["oracle"]
        counts["accepted"] += end["accepted"]
        counts["oracle_without_accepted_final"] += int(end["oracle"] and not end["accepted"])
        if name not in ("direct_one", "direct_multi"):
            counts["with_local_final"] += int(r["local"])
            counts["with_verification_attempt"] += int(int(search.get("pairs_with_verification_attempt", 0)) > 0)
            counts["candidate_check_attempts"] += search.get("counts", {}).get("candidate_checks", 0)
            counts["local_final_independently_accepted"] += int(int(r["local"]) and end["accepted"])
        counts["known_tokens"] += end["known_tokens"]
        counts["calls_without_usage"] += end["missing_usage"]
        counts["search_seconds"] += end["seconds"]
        counts["valid_unique_inputs"] += end["valid_unique_inputs"]
        counts["search_program_runs"] += end["search_program_runs"]

    curves = []
    for name, counts in by_arm.items():
        for axis, limits in LIMITS.items():
            series = timelines[name]
            max_x = max((track[-1][axis] for track in series), default=0)
            for cutoff in sorted({x for x in limits if x <= max_x} | {max_x}):
                pts = [track[bisect_right(track, cutoff, key=lambda p: p[axis]) - 1] for track in series]
                curves.append(dict(arm=name, axis=axis, cutoff=round(cutoff, 6),
                    planned=counts["planned"], started=counts["started"], finished=len(series),
                    unstarted=counts["planned"]-counts["started"], partial=counts["started"]-len(series),
                    finished_rows_still_active=sum(track[-1][axis] > cutoff for track in series),
                    accepted=sum(p["accepted"] for p in pts), oracle=sum(p["oracle"] for p in pts),
                    pairs_with_missing_usage_in_prefix=sum(p["missing_usage"] > 0 for p in pts)))
    figures.parent.mkdir(exist_ok=True, parents=True)
    with figures.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=curves[0].keys())
        writer.writeheader()
        writer.writerows(curves)
    for counts in by_arm.values():
        counts["search_seconds"] = round(counts["search_seconds"], 6)
    cpu_all = Counter()
    for group in cpu_totals.values():
        cpu_all.update(group)
    def rounded(group):
        return {**group, "cpu_seconds": round(group.get("cpu_seconds", 0), 6)}

    summary = {
        "методика": "Для каждой завершённой пары восстановлен порядок получения ответа модели, завершения проверки входа и локального подтверждения финала. Oracle засчитывается с момента появления впоследствии принятого входа, финал агента — с момента его локального подтверждения. После остановки последнее наблюдение сохраняется. Время поиска заканчивается до независимого replay. CPU поиска и replay учитывается раздельно. Direct One заимствует первый запрос Direct Multi.",
        "unit": "task and arm. Only real online runs enter CPU and all-row totals; direct_one shares direct_multi call 1.",
        "effort_axes": {
            "known_tokens":"Total reported tokens at response completion, including successful and failed responses with reported usage. After missing usage the axis is a lower bound.",
            "seconds":"From search start through each recorded model response, case completion or verification; excludes independent replay.",
            "valid_unique_inputs":"Distinct byte sequences per task/arm with an in-domain independent oracle, counted when the agent's case completes or direct response arrives.",
            "search_program_runs":"Search-time reference plus target executions for completed cases. Baseline direct arms run no program during search and can reach hits at zero executions.",
            "active":"Finished rows whose final consumption on this axis exceeds the selected cutoff. Partial or unstarted rows give no known hits.",
        },
        "verification_realization":"Per agent arm: local_final_independently_accepted / with_local_final (precision); accepted / oracle (realization of available witnesses). A zero denominator gives no estimate. Direct choices use first parseable proposal and have no local verification.",
        "cpu_scope":"One record per saved execution.json in current study arms. search_program/replay_program count individual reference and target executions; helper and verification stages are separate. CPU seconds are reported inside each sandbox. Excludes scheduler, provider, setup overhead, synthetic smoke, preflight and demo. Replay program records cross-checked against two per in-domain replay item in every finished row.",
        "per_arm":dict(by_arm), "partial_rows":partial, "cpu_by_stage":{k:rounded(v) for k,v in cpu_totals.items()},
        "cpu_all_stages":rounded(cpu_all), "cpu_by_pair":cpu_records,
        "actual_search_seconds_sum_finished":round(actual_time,6),
        "all_saved_proposals_finished_actual_arms":dict(outcomes),
    }
    out.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "results", "out", "figures"):
        p.add_argument(key, type=Path)
    args = p.parse_args()
    calculate(args.run, args.results, args.out, args.figures)
