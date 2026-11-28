"""Read an archived native run and replay stagnation policies without model or judge.

Run on the private host: python calibrate.py RUN --harness PATH_TO_hse-agent-v3
Output contains totals, task-local call coordinates and digests. No problem text,
model prose, model arguments, candidate inputs, program sources or credentials.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def stored_cases(task):
    observations = defaultdict(dict)
    for directory in sorted((task / "observations").glob("case-*")):
        origin = read(directory / "origin.json")["call_origin"]
        row = read(directory / "comparison.json")
        observations[origin["tool_artifact"]][row["id"]] = row
    return observations


def first_visible_state(request):
    for message in reversed(request["messages"]):
        if message["role"] not in {"tool", "user"}:
            continue
        try:
            value = json.loads(message["content"])
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict) and "state" in value:
            state = value["state"]
            if isinstance(state, dict) and "open_targets" in state:
                return state
    return None


def wire_chain(request, previous_ids):
    tools = [m for m in request["messages"] if m["role"] == "tool"]
    ids = {m.get("tool_call_id") for m in tools}
    return {"previous_tools_in_wire": len(previous_ids & ids),
            "previous_tool_count": len(previous_ids),
            "tools_in_wire": len(tools),
            "pending_visible": bool((first_visible_state(request) or {}).get("pending_count"))}


def extract_task(task, action_facts):
    manifest = read(task / "task.json")
    observations = stored_cases(task)
    outcome = read(task / "result.json")
    state = {"open_targets": [f"variant-{i + 1}" for i in range(len(manifest["solutions"]))],
             "verified_targets": [], "pending_by_target": {}}
    seen, previous_ids, turns = set(), set(), []
    totals = Counter()
    for folder in sorted((task / "agent/calls").iterdir()):
        if not folder.is_dir() or not folder.name.isdigit():
            continue
        call = int(folder.name)
        meta = read(folder / "metadata.json")
        req = read(folder / "request.json")
        wire = wire_chain(req, previous_ids)
        before = dict(state)
        facts, ids = [], set()
        response = read(folder / "response.json") if (folder / "response.json").is_file() else {}
        try:
            response_ids = {v["id"] for v in response["choices"][0]["message"].get("tool_calls", [])}
        except (KeyError, IndexError, TypeError):
            response_ids = set()
        for path in sorted(folder.glob("tool-*.json")):
            record = read(path)
            name, raw, result = record["name"], record["arguments"], record["result"]
            ids.add(record["tool_call_id"])
            state = {**state, **result.get("state", {k: result[k] for k in
                      ("verified_targets", "open_targets", "remaining_cases") if k in result})}
            cases = observations.get(path.relative_to(task).as_posix(), {})
            if name in {"test_input", "run_generator"}:
                totals["search_actions"] += 1
                signature = (name, raw)
                totals["exact_argument_repeats"] += int(signature in seen)
                seen.add(signature)
                totals["zero_new_input_actions"] += int(not cases)
                totals["successful_zero_new_input_actions"] += int(result.get("status") == "ok" and not cases)
                if name == "run_generator" and result.get("status") == "ok":
                    totals["ok_generators"] += 1
                    totals["ok_generators_with_no_new_inputs"] += int(not cases)
                if result.get("tested", 0) != len(cases) and not (record.get("replayed") or result.get("replayed")):
                    raise ValueError(f"Provenance mismatch in {task.name}/{path.relative_to(task)}")
            if name == "verify_candidate":
                # Old generation's single-candidate verifier did not log target in result.
                # Only derive an alias when unique closure or manifest proves it.
                candidate = task / "candidates" / (str(result.get("candidate_id", "")) + ".json")
                target = None
                if candidate.is_file():
                    real = read(candidate)["target"]
                    if real in manifest["solutions"]:
                        target = f"variant-{manifest['solutions'].index(real) + 1}"
                closures = set(state["verified_targets"]) - set(before["verified_targets"])
                if target is None and len(closures) == 1:
                    target = next(iter(closures))
                result = {"status": result.get("status"), "results": [{**result, "target": target}]}
                name = "verify_candidates"
            engine = SimpleNamespace(cases=cases, task=SimpleNamespace(limits=manifest["limits"]))
            fact = action_facts(SimpleNamespace(engine=engine), name, raw, result, 0)
            facts.append(fact)
        verified = sorted(set(state["verified_targets"]) - set(before["verified_targets"]))
        if ids:
            totals["native_actions"] += len(facts)
            previous_ids = ids
        turns.append({"call": call, "meta": meta["status"], "retry": meta.get("retry_of") is not None,
                      "wire": wire, "response_tool_matches": len(response_ids & ids),
                      "tool_count": len(ids), "facts": facts, "before": before, "after": dict(state),
                      "closed": verified})
    return turns, outcome["max_calls"], totals


def brief(turn):
    return {"call":turn["call"], "transport":turn["meta"], "retry":turn["retry"],
            "new_inputs":sum(a["tested"] for a in turn["facts"]),
            "actions":[[a["tool"], a["status"]] for a in turn["facts"]],
            "new_local_finals":turn["closed"], **turn["wire"],
            "response_tools_matched":turn["response_tool_matches"]}


def replay(turns, budget, tracker_type, hard, soft):
    tracker = tracker_type({"hard_turns":hard, "soft_turns":soft, "min_episode_turns":4})
    events = []
    signal_calls = []
    for turn in turns:
        if not turn["facts"]:
            continue
        trigger = tracker.observe(turn["call"], turn["facts"], turn["before"], turn["after"],
                                  turn["after"]["open_targets"])
        if tracker.turns[-1]["signal_targets"]:
            signal_calls.append(turn["call"])
        if trigger and not events:
            # Later outcomes still belong to the real old dialogue. Do not reset
            # the tracker and pretend a new model would reproduce this path.
            events.append({"call":turn["call"], "reason":trigger["reason"], "targets":sorted(trigger["targets"]),
                           "pending":turn["after"].get("pending_count"),
                           "remaining_task_cases":turn["after"].get("remaining_cases"),
                           "available_call_slots":budget-turn["call"],
                           "remaining_seconds":turn["after"].get("remaining_task_seconds")})
    if not events:
        return None
    event=events[0]
    n=event["call"]
    future=[t for t in turns if t["call"]>n]
    event["subsequent_historical_calls"]=len(future)
    event["subsequent_historical_search_inputs"]=sum(a["tested"] for t in future for a in t["facts"])
    event["until_next_actual_signal"]=next((c-n for c in signal_calls if c>n),None)
    event["until_next_actual_local_final"]=next((t["call"]-n for t in future if t["closed"]),None)
    return event


def longest_idle(turns):
    longest, current = [], []
    for t in turns:
        if t["closed"] or any(a["tested"] for a in t["facts"]):
            current = []
        else:
            current.append(t["call"])
            if len(current) > len(longest):
                longest = current[:]
    return {"calls":len(longest), "range":[longest[0],longest[-1]] if longest else None}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--harness",required=True,type=Path)
    args=parser.parse_args()
    sys.path.insert(0,str(args.harness.resolve()))
    from harness.episodes import ProgressTracker, action_facts
    path=args.run / "result.json"
    run=read(path)
    report={"run_id":run["run_id"],"source_sha256":run["source_sha256"],
            "result_sha256":sha256(path.read_bytes()).hexdigest(),"basis":"recorded native turns; first trigger only",
            "detector_sha256":sha256((args.harness/"harness/episodes.py").read_bytes()).hexdigest(),
            "definitions":"First eligible detection on unchanged historical trajectory. Pending gets verification grace in production; reported available slots do not imply extra findings. The legacy verifier omits pending queue and sometimes rejection target.",
            "budgets":run["budgets"],"processed_pairs":run["processed_pairs"],"executed_pairs":run["executed_pairs"],
            "locally_verified_pairs":run["locally_verified_pairs"],"elapsed_seconds":run["elapsed_seconds"],
            "tasks":{}, "policies":{}}
    counts=Counter()
    policies=((2,5),(3,7),(4,9))
    for task in sorted((args.run/"tasks").iterdir()):
        turns,budget,totals=extract_task(task,action_facts)
        counts.update(totals)
        report["tasks"][task.name]={"calls":len(turns),"counts":totals,"longest_idle":longest_idle(turns),
                                    "sequence":[brief(t) for t in turns],
                                    "first_signals":{f"{h}/{s}":replay(turns,budget,ProgressTracker,h,s) for h,s in policies}}
    for h,s in policies:
        name=f"{h}/{s}"
        by_task={key:t["first_signals"][name] for key,t in report["tasks"].items() if t["first_signals"][name]}
        eligible={k:v for k,v in by_task.items() if v["available_call_slots"]>=3 and
                  v["remaining_task_cases"] and (v["remaining_seconds"] is None or v["remaining_seconds"]>=15)}
        report["policies"][name]={"detected_tasks":len(by_task),"eligible_tasks":len(eligible),
                                 "eligible_ids":list(eligible),
                                 "eligible_future_actual_calls":sum(v["subsequent_historical_calls"] for v in eligible.values()),
                                 "nearby_signal_3":sum(v["until_next_actual_signal"] is not None and v["until_next_actual_signal"]<=3 for v in eligible.values()),
                                 "nearby_final_3":sum(v["until_next_actual_local_final"] is not None and v["until_next_actual_local_final"]<=3 for v in eligible.values())}
    report["counts"]=counts
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
