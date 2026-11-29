"""Join frozen native artifacts to post-run verdicts. No model or evaluation calls.

    python analyze_run.py RUN [--replay DIR] [--final DIR] [--corpus DIR] > analysis.json
    python analyze_run.py --render analysis.json --out report-tables

The only published strings come from controller status fields, scoped IDs and hashes.
Prompt, source, stream and model interpretation text are inspected in memory only.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def audit_doc(path, run_id):
    if path is None:
        return None
    data = read(path / "result.json" if path.is_dir() else path)
    if data["run_id"] != run_id:
        raise ValueError("audit run ID differs from search")
    if data["status"] not in {"completed", "reproduced", "no_witnesses", "failed", "inconclusive"}:
        raise ValueError(f"unexpected audit status {data['status']}")
    return data


def selected_final_audit(path, run, batch):
    if path is None:
        return None
    path = path / "result.json" if path.is_dir() else path
    doc = read(path)
    if "run_id" in doc:
        return audit_doc(path, batch["run_id"])
    # Historical v1 stored run identity next to the evaluator's output. Match
    # manifests and hashes before exposing a legacy result on the time axis.
    identity = read(path.parent.parent / "independent-manifest.json")
    if identity["run_id"] != batch["run_id"] or doc["status"] != "completed":
        raise ValueError("legacy independent audit identity or completion mismatch")
    if set(identity["pairs"]) != set(doc["solutions"]):
        raise ValueError("legacy independent manifest and results disagree")
    tasks, counts = {}, Counter()
    for pid, inventory in batch["inventory"].items():
        finals = {}
        for sid, sol in batch["tasks"][pid]["solutions"].items():
            if sol.get("status") != "verified":
                continue
            cid = sol["candidate_id"]
            candidate = read(run / "tasks" / pid / "candidates" / (cid+".json"))
            old = doc["solutions"][sid]
            digest = candidate["sha256"]
            if (identity["pairs"][sid]["sha256"] != digest or old["input_sha256"] != digest or
                    old["solution_sha256"] != inventory["submissions"][sid]["sha256"]):
                raise ValueError(f"legacy independent mismatched digest {pid}/{sid}")
            status = {"verified":"accepted","input_rejected":"invalid_input"}.get(old["status"],old["status"])
            counts[status] += 1
            finals[cid] = {"case_id":sol["case_id"], "target":sid, "input_sha256":digest, "outcome":status}
        tasks[pid] = finals
    return {"run_id":batch["run_id"],"tasks":tasks,"counts":counts,"accepted_pairs":counts["accepted"]}


def at(doc, task):
    return doc.get("tasks", {}).get(task, {}) if doc else {}


def seconds(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def key_order(key):
    return (0, int(key)) if key.isdigit() else (1, key)


def first_payload(request):
    for message in request["messages"]:
        if message["role"] != "user":
            continue
        try:
            data = json.loads(message["content"])
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and "statement" in data:
            return data
    return {}


def episode_wire(request, initial, journals, budget, number):
    data = first_payload(request)
    expected = [e["episode_id"] for e in journals]
    actual = data.get("episode_memory", {}).get("episodes", [])
    saved = {e["episode_id"]: e for e in journals}
    notes_match = all(e.get("episode") in saved and
                      e.get("model_interpretation") == saved[e["episode"]].get("model_interpretation")
                      for e in actual)
    checker = (data.get("task_checker") or {}).get("sha256")
    fields = ("statement", "limits", "output_comparison", "reference", "submissions")
    state = data.get("state", {})
    last_state = journals[-1]["state_at_close"]
    return {"roles": [m["role"] for m in request["messages"]], "open_tools": sorted(
            t["function"]["name"] for t in request.get("tools", [])),
            "no_old_dialogue": [m["role"] for m in request["messages"]] == ["system", "user"],
            "task_sources_and_limits_exact": bool(initial) and all(k in data and data[k] == initial.get(k) for k in fields),
            "expected_journals": expected, "wire_journals": [e.get("episode") for e in actual],
            "journal_complete": [e.get("episode") for e in actual] == expected,
            "model_interpretations_exact": notes_match,
            "checker_sha_matches_boundary": checker == journals[-1].get("checker_sha256"),
            "open_pending_and_verified_match_boundary": all(state.get(k) == last_state.get(k)
                for k in ("open_targets", "verified_targets", "pending_count", "remaining_cases")),
            # Wire state is constructed before this physical request is charged.
            "remaining_physical_exact": state.get("remaining_physical_requests") == budget - number + 1,
            "handoff_mode": data.get("episode_memory", {}).get("view"),
            "hypotheses_visible": sum(len((e.get("model_interpretation") or {}).get("hypotheses", [])) for e in actual)}


def fresh_episode(number):
    return {"episode": number, "search_calls": [], "summary_calls": [], "new_inputs": 0,
            "new_raw_candidates": 0, "new_raw_pairs": [], "new_local_pairs": [],
            "new_accepted_final_pairs": [], "selected_accepted_inputs_generated": [],
            "local_confirms_on_prior_episode_input": [], "raw_candidates_accepted_by_evaluator": 0,
            "new_oracle_pairs": [], "first_signal_call": None,
            "new_raw_classes": Counter(), "generator_actions": 0, "resource_signals": 0}


def collect_task(task, solution_ids, result, replay, final, corpus):
    pid = task.name
    aliases = {f"variant-{i}": sid for i, sid in enumerate(solution_ids, 1)}
    cases, candidates, calls = {}, {}, {}
    episodes, referenced, tested = {}, defaultdict(set), defaultdict(set)
    raw_by_pair, oracle_events, local_events, accepted_events = {}, {}, {}, {}
    totals, kinds, counts, longest = Counter(), defaultdict(Counter), Counter(), []
    for f in sorted(task.glob("observations/case-*/origin.json")):
        o = read(f)
        cases[o["id"]] = (o["call_origin"]["call_id"], o["sha256"])
    for f in sorted(task.glob("candidates/candidate-*.json")):
        c = read(f)
        candidate_id, case, sid = c["candidate_id"], c["case_id"], c["target"]
        if case not in cases or c["sha256"] != cases[case][1]:
            raise ValueError(f"{pid}/{candidate_id}: input digest or case differs")
        call = cases[case][0]
        candidates[candidate_id] = (call, sid, case, c["sha256"], c["failure_type"])
        raw_by_pair[sid] = min(call, raw_by_pair.get(sid, call))
    initial = {}
    duplicate_signatures = set()
    task_start, task_finish = None, None
    for folder in sorted((task/"agent/calls").glob("[0-9]*")):
        if not folder.is_dir(): continue
        meta, req = read(folder/"metadata.json"), read(folder/"request.json")
        call, eid, kind = meta["call_id"], meta.get("episode_id", 1), meta.get("request_kind", "search")
        ep = episodes.setdefault(eid, fresh_episode(eid))
        ep["summary_calls" if kind == "episode_summary" else "search_calls"].append(call)
        ep.setdefault("start", meta["started_at"])
        ep["finish"] = meta.get("finished_at",meta["started_at"])
        task_start = task_start or ep["start"]
        task_finish = ep["finish"]
        if call == 1: initial = first_payload(req)
        cost = None
        response_file = folder/"response.json"
        if response_file.is_file():
            response = read(response_file)
            if isinstance(response, dict): cost = (response.get("usage") or {}).get("cost")
        duration = meta.get("duration_seconds")
        rec = {"task":pid, "call":call, "episode":eid, "kind":kind, "time":meta["started_at"],
               "retry":meta.get("retry_of") is not None, "status":meta["status"],
               "http_status":meta.get("http_status"), "finish_reason":meta.get("finish_reason"),
               "cause":meta.get("failure_kind"), "bytes":meta.get("request_bytes"),
               "usage":{k:(meta.get("usage") or {}).get(k) for k in ("prompt_tokens","completion_tokens","total_tokens")},
               "cost":cost, "seconds":duration, "tested":0, "action_count":0}
        calls[call]=rec
        if kind == "episode_summary":
            rec["wire_tools_absent"] = not req.get("tools") and not req.get("tool_choice")
        elif meta.get("first_search_in_episode") and eid>1:
            journal_paths = sorted((task/"agent/episodes").glob("*/handoff.json"))
            past = [read(j) for j in journal_paths if int(j.parent.name)<eid]
            if not past: raise ValueError("fresh request with missing journal")
            ep["wire"] = episode_wire(req, initial, past, result["max_calls"], call)
        for ff in sorted(folder.glob("tool-*.json")):
            data = read(ff); name = data["name"]; res = data["result"]
            counts[name+":"+str(res.get("status"))] += 1
            rec["action_count"] += 1
            if name in {"run_generator","test_input"}:
                for alias in res.get("outcome_counts",{}):
                    if alias in aliases: tested[aliases[alias]].add(eid)
                totals["search_actions"] += 1
                sig=(name,data["arguments"])
                totals["identical_search_argument_repeats"] += int(sig in duplicate_signatures)
                duplicate_signatures.add(sig)
                n = 0 if res.get("replayed") else res.get("tested",0)
                totals["search_actions_no_new_input"] += int(n==0)
                totals["successful_search_actions_no_new_input"] += int(n==0 and res.get("status")=="ok")
                rec["tested"] += n
            if name=="run_generator":
                ep["generator_actions"]+=1
                totals["generator_actions"]+=1
                for field in ("requested","returned","tested"):
                    if field in res and not res.get("replayed"):
                        totals["generator_"+field+"_known_sum"]+=res[field]
                    else:
                        totals["generator_"+field+"_unknown_actions"]+=1
            verification_rows = [res] if name == "verify_candidate" else res.get("results",[])
            for row in verification_rows:
                cid=row.get("candidate_id")
                if name in {"verify_candidate","verify_candidates"} and cid in candidates:
                    sid=candidates[cid][1]
                    referenced[sid].add(eid)
                    if row.get("verified") and result["solutions"][sid].get("candidate_id")==cid:
                        local_events.setdefault(sid,call)
        stat=kinds[kind]
        stat["calls"]+=1;stat["retries"]+=int(rec["retry"])
        stat["http_429"]+=int(rec["http_status"]==429)
        for field,val in {**rec["usage"],"cost":cost,"bytes":rec["bytes"],"seconds":duration}.items():
            if val is None: stat[field+"_unknown"]+=1
            else: stat[field+"_known_sum"]+=val
    for n,_ in cases.values():
        episodes[calls[n]["episode"]]["new_inputs"]+=1
    for c,sid,_,_,kind in candidates.values():
        e=episodes[calls[c]["episode"]]; e["new_raw_candidates"]+=1; e["new_raw_classes"][kind]+=1
    transitions=[]
    for folder in sorted((task/"agent/episodes").glob("[0-9]*")):
        end=read(folder/"episode.json");eid=end["episode_id"]
        if eid not in episodes: continue
        ep=episodes[eid];ep["status"]=end["status"]
        for t in end["transitions"]:
            trig=t.get("trigger") or {}
            if not trig and t["decision"]=="prepared":
                trig=end.get("trigger") or {}
            transitions.append({"episode":eid,"decision":t["decision"],"reason":t.get("reason"),
                                "at_call":t.get("at_call"),"summary_call":t.get("summary_call"),
                                "trigger":trig.get("reason"),"trigger_window":trig.get("window"),
                                "targets":trig.get("targets"),"next_episode":t.get("next_episode")})
        progress=read(folder/"progress.json")
        for turn in progress:
            ep["resource_signals"]+=turn["signals"].get("resource_growth",0)
            if turn["signal_targets"] and ep["first_signal_call"] is None:
                ep["first_signal_call"]=turn["call_id"]
            for action in turn["actions"]:
                for a in action["tested_targets"]:
                    if a in aliases: tested[aliases[a]].add(eid)
                for row in action["verification"]:
                    if row.get("target") in aliases:referenced[aliases[row["target"]]].add(eid)
        handoff=folder/"handoff.json"
        if handoff.is_file():
            journal=read(handoff)
            hyp=(journal.get("model_interpretation") or {}).get("hypotheses",[])
            ep["handoff"]={"trigger":journal["trigger"]["reason"],"window":journal["trigger"]["window"],
                "targets":journal["trigger"]["targets"],"fallback":journal["fallback"],"hypotheses":len(hyp),
                "unique_mechanism_text_hashes":sorted({sha256(h["mechanism"].encode()).hexdigest() for h in hyp}),
                "evidence_ref_counts":[len(h.get("evidence_refs",[])) for h in hyp],
                "summary_call":journal["summary_call"]}
            for h in hyp:
                for a in h.get("targets",[]):
                    if a in aliases:referenced[aliases[a]].add(eid)
    corpus_by_pair=defaultdict(Counter)
    data_finals,data_corpus=at(final,pid),at(corpus,pid)
    for name,audit in [("final",data_finals),("corpus",data_corpus)]:
        for cid,row in audit.items():
            if cid not in candidates: raise ValueError(f"unknown audit candidate {pid}/{cid}")
            n,sid,case,digest,_=candidates[cid]
            if (sid,case,digest)!=(row["target"],row["case_id"],row["input_sha256"]):
                raise ValueError(f"audit join differs at {pid}/{cid}")
            if name=="final" and result["solutions"][sid].get("candidate_id")!=cid:
                raise ValueError(f"{pid}/{cid} is not the retained final")
            if name=="corpus":
                corpus_by_pair[sid][row["outcome"]]+=1
                if row["outcome"]=="accepted":
                    oracle_events[sid]=min(n,oracle_events.get(sid,n))
                    episodes[calls[n]["episode"]]["raw_candidates_accepted_by_evaluator"]+=1
            elif row["outcome"]=="accepted":
                accepted_events[sid]=local_events[sid]
                episodes[calls[n]["episode"]]["selected_accepted_inputs_generated"].append(sid)
    if corpus and set(data_corpus) != set(candidates): raise ValueError(f"{pid}: incomplete corpus audit")
    rows=[]
    for sid in solution_ids:
        sol=result["solutions"].get(sid,{})
        cid=sol.get("candidate_id")
        if sol.get("status")=="verified" and sid not in local_events:
            raise ValueError(f"{pid}/{sid}: verified final missing native verifying action")
        recheck=at(replay,pid).get(sid,{})
        if recheck and recheck.get("input_sha256") != candidates[cid][3]:
            raise ValueError(f"{pid}/{sid}: replayed bytes differ")
        final_outcome=data_finals.get(cid,{}).get("outcome")
        if final and cid and final_outcome is None:raise ValueError(f"{pid}/{sid}: missing final audit")
        pending=sol.get("pending_candidates")
        if final_outcome=="accepted": bottleneck="accepted"
        elif final_outcome: bottleneck="external_"+final_outcome
        elif sid in oracle_events: bottleneck="corpus_witness_not_retained"
        elif pending: bottleneck="pending_verification"
        elif sol.get("raw_candidates",0): bottleneck="raw_without_accepted_final"
        elif sol.get("observations",0): bottleneck="no_raw_witness_observed"
        else: bottleneck="no_execution_recorded"
        source_episode=calls[candidates[cid][0]]["episode"] if cid else None
        confirmed_episode=calls[local_events[sid]]["episode"] if sid in local_events else None
        if source_episode is not None and confirmed_episode!=source_episode:
            episodes[confirmed_episode]["local_confirms_on_prior_episode_input"].append(sid)
        rows.append({"task":pid,"solution":sid,"raw":sol.get("raw_candidates"),"attempts":sol.get("verification_attempts"),
                     "observations":sol.get("observations"),"pending":pending,"local_status":sol.get("status"),
                     "kind":sol.get("failure_type"), "candidate":cid,"case":sol.get("case_id"),
                     "replay":recheck.get("status"),"final":final_outcome,
                     "corpus":dict(corpus_by_pair[sid]) if corpus else None,
                     "first_raw":raw_by_pair.get(sid),"selected_input_generated":candidates[cid][0] if cid else None,
                     "selected_input_episode":source_episode,"verification_episode":confirmed_episode,
                     "local_confirmed":local_events.get(sid),"accepted_final_confirmed":accepted_events.get(sid),
                     "oracle_first_input":oracle_events.get(sid),"explicit_focus_episodes":sorted(referenced[sid]),
                     "tested_in_episodes":sorted(tested[sid]),"bottleneck_observation":bottleneck})
    mappings=[(raw_by_pair,"new_raw_pairs"),(local_events,"new_local_pairs"),
              (accepted_events,"new_accepted_final_pairs"),(oracle_events,"new_oracle_pairs")]
    for events,metric in mappings:
        for sid,number in sorted(events.items()):
            episodes[calls[number]["episode"]][metric].append(sid)
    for e in episodes.values():
        calls_in_ep=e["search_calls"]
        e["wall_span_seconds"]=round(seconds(e["finish"])-seconds(e["start"]),3)
        n=e["first_signal_call"]
        e["physical_calls_to_first_signal"]=n-calls_in_ep[0]+1 if n is not None and calls_in_ep else None
        if not final:
            e["new_accepted_final_pairs"]=None
            e["selected_accepted_inputs_generated"]=None
        if not corpus:
            e["new_oracle_pairs"]=None
            e["raw_candidates_accepted_by_evaluator"]=None
    timeline=sorted(calls)
    current=[]
    for number in timeline:
        if calls[number]["tested"] or number in local_events.values():
            current=[]
        else:
            current.append(number)
            if len(current)>len(longest):longest=list(current)
    stats=result["agent"]
    kept=["model","provider","stop_reason","max_calls","llm_calls","tool_calls","search_calls","summary_calls",
          "restart_attempts","fresh_search_episodes","restart_contexts_prepared","restart_skips","summary_fallbacks",
          "pending_verification_graces","provider_failure_counts","protocol_errors","argument_errors"]
    return {"local":{k:result.get(k) for k in ("unique_inputs","raw_candidate_pairs","pending_count","verification_pairs",
                   "locally_verified_pairs","elapsed_seconds","milestones","helper_executions","stop_reason")},
            "agent":{k:stats.get(k) for k in kept},"kinds":dict(kinds),"search_counts":totals,"tool_statuses":counts,
            "longest_idle":{"length":len(longest),"first":longest[0] if longest else None,"last":longest[-1] if longest else None},
            "transitions":transitions,"episodes":list(episodes.values()),"calls":list(calls.values()),"pairs":rows}


def scopes(corpus):
    if not corpus:return None
    by_input=defaultdict(set)
    classes=Counter()
    for task,rows in corpus["tasks"].items():
        for row in rows.values():
            by_input[(task,row["input_sha256"])].add(row["outcome"])
            if row["outcome"]=="accepted":
                classes.update(row.get("observed",[]))
    categories=Counter()
    for outcomes in by_input.values():
        if "invalid_input" in outcomes:
            if outcomes & {"accepted","semantic_match"}:
                raise ValueError("input both invalid and independently accepted as valid")
            categories["invalid"]+=1
        elif outcomes & {"accepted","semantic_match"}:categories["supported_valid"]+=1
        else:categories["undetermined"]+=1
    return {"input_digest_key":"task + exact input sha256", "candidate_target_outcomes":corpus["counts"],
            "candidate_input_validity":categories,"accepted_candidate_observed_classes":classes}


def validate_all_inputs(run, batch, evaluator, dataset):
    """Replay just the archived input-domain checks on every exact saved stdin."""
    sys.path.insert(0, str(evaluator.resolve()))
    from harness.contracts import contract_for
    from harness.dataset import TaskSet
    from harness.families.common import Ambiguous
    from harness.runtime.config import configuration
    config=configuration(evaluator/"config.json")
    files = [evaluator/"harness/contracts.py",evaluator/"harness/dataset.py",
             evaluator/"harness/runtime/config.py",evaluator/"config.json",
             *sorted((evaluator/"harness/families").glob("*.py"))]
    hashes = {p.relative_to(evaluator).as_posix():sha256(p.read_bytes()).hexdigest() for p in files}
    rows,totals,by_task=[],Counter(),{}
    for pid,inv in batch["inventory"].items():
        task=TaskSet.load(dataset/pid,config)
        sha=lambda b:sha256(b).hexdigest()
        if (sha(task.statement)!=inv["statement_sha256"] or sha(task.reference.source)!=inv["reference"]["sha256"]
            or {sid:sha(program.source) for sid,program in task.submissions.items()}
            !={sid:prog["sha256"] for sid,prog in inv["submissions"].items()}):
            raise ValueError(f"archive dataset revision mismatch for {pid}")
        contract=contract_for(task.contract_id) if task.contract_id else None
        counts,seen=Counter(),set()
        for f in sorted((run/"tasks"/pid/"observations").glob("case-*/origin.json")):
            origin=read(f)
            data=(f.parent/"input.txt").read_bytes()
            digest=sha(data)
            if digest!=origin["sha256"] or origin["id"]!=f.parent.name or digest in seen:
                raise ValueError(f"archive stdin digest, identity or dedup mismatch at {pid}/{f.parent.name}")
            seen.add(digest)
            status="unsupported"
            if contract:
                try:
                    contract.validate(data)
                    status="valid"
                except Ambiguous:
                    status="ambiguous"
                except ValueError:
                    status="invalid"
            counts[status]+=1
            rows.append({"task":pid,"case":origin["id"],"sha256":digest,"status":status,
                          "call":origin["call_origin"]["call_id"]})
        by_task[pid]=dict(counts)
        totals.update(counts)
    if sum(totals.values())!=batch["unique_inputs"]:
        raise ValueError("validated archive input count differs from search manifest")
    return {"model_calls":0,"rule_file_sha256":hashes,"cases":rows,"counts":totals,"by_task":by_task}


def already_accepted(doc):
    return doc.get("accepted_pairs") if doc else None


def anytime(tasks,pairs,available):
    sequence=sorted((row for t in tasks.values() for row in t["calls"]),key=lambda r:(r["time"],r["task"],r["call"]))
    indexes={(r["task"],r["call"]):i for i,r in enumerate(sequence,1)}
    metrics={"raw_candidate":"first_raw","locally_confirmed":"local_confirmed",
             "retained_accepted_at_first_input":"selected_input_generated","independently_accepted_at_confirmation":"accepted_final_confirmed",
             "oracle_accepted_input":"oracle_first_input"}
    marks={k:[] for k in metrics}
    for p in pairs:
        for k,field in metrics.items():
            n=p[field]
            if k=="retained_accepted_at_first_input" and p["final"]!="accepted":
                continue
            if n is not None:
                marks[k].append((indexes[(p["task"],n)],n))
    def counts(position,local_axis):
        return {k:sum(v[local_axis]<=position for v in rows) if available[k] else None for k,rows in marks.items()}
    global_curve=[{"physical":i,"task":r["task"],"call":r["call"],"kind":r["kind"],**counts(i,0)}
                  for i,r in enumerate(sequence,1)]
    max_local=max((r["call"] for r in sequence),default=0)
    by_n=[{"per_task_call_limit":n,"actual_physical_calls":sum(r["call"]<=n for r in sequence),**counts(n,1)}
          for n in range(1,max_local+1)]
    return {"global_by_physical_start":global_curve,"first_n_physical_calls_per_task":by_n}


def analyze(args):
    root=args.run
    batch=read(root/"result.json")
    if batch["status"]=="running":raise ValueError("incomplete run")
    rid=batch["run_id"]
    replay,corpus=(audit_doc(p,rid) for p in (args.replay,args.corpus))
    final=selected_final_audit(args.final,root,batch)
    config=read(root/"config.json")
    dataset_identity = {
        pid: {"statement": spec["statement_sha256"], "reference": spec["reference"]["sha256"],
              "submissions": {sid: program["sha256"] for sid, program in spec["submissions"].items()}}
        for pid, spec in batch["inventory"].items()
    }
    dataset_digest = sha256(json.dumps(dataset_identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    report={"run_id":rid,"format":batch["format"],"source_sha256":batch["source_sha256"],
            "dataset_content_sha256":dataset_digest,
            "config_sha256":batch["config_sha256"],"search_result_sha256":sha256((root/"result.json").read_bytes()).hexdigest(),
            "model":batch["model"],"provider":batch["provider"],"budgets":batch["budgets"],
            "model_settings":{k:config["model"].get(k) for k in ("temperature","max_tokens","timeout_seconds","retry_limit")},
            "restart_settings":config.get("restart"),"tasks":{},"pairs":[]}
    for pid,task in sorted(batch["inventory"].items(), key=lambda x:key_order(x[0])):
        if pid not in batch["tasks"] or not (root/"tasks"/pid/"result.json").is_file():
            raise ValueError(f"incomplete search task {pid}")
        res=read(root/"tasks"/pid/"result.json")
        data=collect_task(root/"tasks"/pid,task["solutions"],res,replay,final,corpus)
        report["pairs"].extend(data.pop("pairs"))
        report["tasks"][pid]=data
    tasks=report["tasks"];pairs=report["pairs"]
    assert len(pairs)==batch["planned_pairs"]
    curve=anytime(tasks,pairs,{"raw_candidate":True,"locally_confirmed":True,
        "retained_accepted_at_first_input":bool(final),"independently_accepted_at_confirmation":bool(final),
        "oracle_accepted_input":bool(corpus)})
    report["anytime"]=curve
    last=curve["global_by_physical_start"][-1]
    if not (last["physical"]==batch["llm_calls"] and last["raw_candidate"]==batch["raw_candidate_pairs"] and
            last["locally_confirmed"]==batch["locally_verified_pairs"] and
            last["independently_accepted_at_confirmation"]==already_accepted(final) and
            last["oracle_accepted_input"]==already_accepted(corpus)):
        raise ValueError("native chronology disagrees with search/audit aggregate")
    sums=defaultdict(Counter)
    for t in tasks.values():
        for k,group in t["kinds"].items():sums[k].update(group)
    all_eps=[e for t in tasks.values() for e in t["episodes"]]
    new_eps=[e for e in all_eps if e["episode"]>1 and e["search_calls"]]
    effect={}
    for key in ["new_inputs","new_raw_candidates","new_raw_pairs","new_local_pairs","new_accepted_final_pairs",
                "selected_accepted_inputs_generated","raw_candidates_accepted_by_evaluator",
                "local_confirms_on_prior_episode_input","new_oracle_pairs"]:
        values=[e[key] for e in new_eps]
        effect[key]={"fresh_episodes_with_gain":sum(bool(v) for v in values),
                     "total":sum(len(v) if isinstance(v,list) else v for v in values)} if all(v is not None for v in values) else None
    transitions=[v for t in tasks.values() for v in t["transitions"]]
    recorded_triggers={(pid,v["episode"],v["trigger"],tuple(v["trigger_window"] or ()))
                       for pid,t in tasks.items() for v in t["transitions"] if v["trigger"]}
    for pid,t in tasks.items():
        for ep in t["episodes"]:
            if "handoff" in ep:
                handoff=ep["handoff"]
                recorded_triggers.add((pid,ep["episode"],handoff["trigger"],tuple(handoff["window"])))
    report["coverage"]={k:batch.get(k) for k in ("planned_pairs","processed_pairs","executed_pairs","unique_inputs","raw_candidate_pairs",
                          "locally_verified_pairs","verification_pairs","pending_count","llm_calls","elapsed_seconds",
                          "reference_executions","submission_executions","helper_executions","milestones")}
    report["summary"]={"request_kinds":dict(sums),"physical":last["physical"],"local":last["locally_confirmed"],
        "replayed":sum(p["replay"]=="reproduced" for p in pairs) if replay else None,
        "accepted_final":already_accepted(final),"oracle":already_accepted(corpus),"corpus_scope":scopes(corpus),
        "accepted_final_classes":Counter(p["kind"] for p in pairs if p["final"]=="accepted") if final else None,
        "final_outcomes":final.get("counts") if final else None,"fresh_episodes":len(new_eps),"restart_outcomes":effect,
        "without_new_local_pair":sum(not e["new_local_pairs"] for e in new_eps),
        "without_any_new_input_or_raw_candidate":sum(not e["new_inputs"] and not e["new_raw_candidates"] for e in new_eps),
        "transition_decisions":Counter(t["decision"] for t in transitions),
        "distinct_recorded_detector_signals":Counter(v[2] for v in recorded_triggers),
        "completed_handoff_triggers":Counter(e["handoff"]["trigger"] for e in all_eps if "handoff" in e),
        "model_interpreted_handoffs":sum(not e["handoff"]["fallback"] for e in all_eps if "handoff" in e),
        "fallback_handoffs":sum(e["handoff"]["fallback"] for e in all_eps if "handoff" in e),
        "search_actions":dict(sum((Counter(t["search_counts"]) for t in tasks.values()),Counter())),
        "known_to_evaluator":"raw candidate-target pairs emitted by the harness; unflagged inputs have no independent verdict"}
    if args.evaluator and args.dataset:
        if not (final and corpus):
            raise ValueError("complete external final and corpus audits before domain-only postcheck")
        report["all_inputs_validity"]=validate_all_inputs(root,batch,args.evaluator,args.dataset)
        report["all_inputs_validity"]["evaluator_commit"]=corpus["evaluator_commit"]
        groups=defaultdict(Counter)
        call_episodes={(pid,r["call"]):r["episode"] for pid,t in tasks.items() for r in t["calls"]}
        for case in report["all_inputs_validity"]["cases"]:
            groups[case["task"],call_episodes[case["task"],case["call"]]][case["status"]]+=1
        for pid,t in tasks.items():
            for e in t["episodes"]:
                e["all_input_validity"]=dict(groups[pid,e["episode"]])
    return report


def md_table(names,rows):
    def fmt(v):
        if v is None:return "—"
        if isinstance(v,list):return ", ".join(map(str,v)) or "∅"
        return str(v).replace("|","\\|").replace("\n"," ")
    return "\n".join(["| "+" | ".join(names)+" |","|"+"---|"*len(names),
                      *["| "+" | ".join(map(fmt,r))+" |" for r in rows]])+"\n"


def write_tables(data,out):
    out.mkdir(mode=0o700, parents=True,exist_ok=True)
    pairs=data["pairs"];tasks=data["tasks"]
    rows=[]
    for p in pairs:
        ev=[f"agent/calls/{n:03}/" for n in sorted({n for n in [p["first_raw"],p["selected_input_generated"],p["local_confirmed"],p["oracle_first_input"]] if n})]
        if p["candidate"]: ev.extend((f"candidates/{p['candidate']}.json",f"observations/{p['case']}/origin.json"))
        if not ev:ev=["result.json"]
        counts = p["corpus"]
        outcomes = ", ".join(f"{status} × {n}" for status,n in sorted(counts.items())) or "∅" if counts is not None else None
        rows.append((p["solution"],p["tested_in_episodes"],len(p["explicit_focus_episodes"]),p["explicit_focus_episodes"],p["observations"],p["raw"],p["attempts"],p["pending"],
                     p["local_status"],p["kind"],p["replay"],p["final"],outcomes,p["oracle_first_input"],p["bottleneck_observation"],ev))
    (out/"pairs.md").write_text("# Результаты всех вариантов\n\nЯвный фокус означает адресную проверку или ссылку в гипотезе суммаризатора. Общий тест может исполниться на всех открытых вариантах. Колонка Oracle содержит первый локальный номер физического запроса с позднее принятым корпусным входом. Для отсутствующих находок указана непосредственно наблюдаемая граница поиска. ID файлов и вызовов локальны для задачи.\n\n"+
        md_table(["Вариант","Эпизоды с исполнением","Эпизодов с явным фокусом","Их номера","Исполнений","Сырые","Проверки","В очереди","Локально","Класс локального финала","Replay","Внешний финал","Исходы оценки всего корпуса","Oracle","Наблюдение","Артефакты внутри tasks/ID/"],rows))
    rows=[];restarts=[];transitions=[]
    for pid,t in tasks.items():
        for tr in t["transitions"]:
            transitions.append((pid,tr["episode"],tr["decision"],tr["at_call"],tr["reason"],
                                tr["trigger"],tr["trigger_window"],tr["targets"],tr["summary_call"],tr["next_episode"]))
        for e in t["episodes"]:
            validity = e.get("all_input_validity")
            rows.append((pid,e["episode"],call_ranges(e["search_calls"]),e["summary_calls"],e["new_inputs"],
                         validity.get("valid",0) if validity is not None else None,e["new_raw_candidates"],
                         e["new_local_pairs"],e["new_accepted_final_pairs"],e["new_oracle_pairs"],e["first_signal_call"],
                         e["wall_span_seconds"],e.get("handoff",{}).get("hypotheses")))
            if e["episode"]>1 and e["search_calls"]:
                w=e.get("wire",{})
                restarts.append((pid,e["episode"],e["search_calls"][0],e["physical_calls_to_first_signal"],
                                 e["new_inputs"],e["new_raw_pairs"],e["raw_candidates_accepted_by_evaluator"],e["new_local_pairs"],
                                 e["local_confirms_on_prior_episode_input"],e["new_accepted_final_pairs"],e["new_oracle_pairs"],
                                 w.get("wire_journals"),w.get("model_interpretations_exact"),w.get("checker_sha_matches_boundary")))
    (out/"episodes.md").write_text("# Эпизоды поиска\n\nВремя отражает интервал между началом первого и завершением последнего модельного обращения эпизода. Внешняя оценка наложена после заморозки.\n\n"+
         md_table(["Задача","Эпизод","Search calls","Summary calls","Новые входы","Из них допустимых","Новые кандидаты","Новые локальные пары","Новые принятые финалы","Новые Oracle-пары","Первый сигнал","Интервал, с","Модельных гипотез"],rows))
    (out/"restarts.md").write_text("# Фактические переходы в новый диалог\n\nОдин ряд соответствует эпизоду с реальным новым поисковым запросом. Каждое решение детектора приведено в [таблице переходов](transitions.md).\n\n"+
         md_table(["Задача","Эпизод","Первый search","Запросов до сигнала включительно","Новые входы","Новые сырые пары","Принятые корпусные кандидаты на новых входах","Новые локальные пары","Из них на старом входе","Принятые финалы по вызову подтверждения","Новые Oracle-пары","Старые журналы в wire","Совпадение записей гипотез","Хеш checker"],restarts))
    (out/"transitions.md").write_text("# Все зарегистрированные решения о рестарте\n\nОкно содержит номера физических запросов внутри задачи. Несколько решений могут ссылаться на один и тот же сигнал детектора.\n\n"+
        md_table(["Задача","Эпизод","Решение","Вызов","Причина решения","Тип сигнала","Окно","Цели","Summary call","Следующий эпизод"],transitions))
    (out/"anytime.json").write_text(json.dumps(data["anytime"],indent=2)+"\n")


def call_ranges(numbers):
    groups = []
    for number in numbers:
        if groups and groups[-1][1] + 1 == number:
            groups[-1][1] = number
        else:
            groups.append([number, number])
    return ", ".join(f"{a}–{b}" if a != b else str(a) for a,b in groups) or "∅"


def plot_comparison(files, runs, out):
    """Render the underlying retrospective curves using an optional plotting dependency."""
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    plt.rcParams.update({"svg.fonttype":"none", "font.size":10, "svg.hashsalt":"hse-search-restart-20261129"})
    figure, axes = plt.subplots(2, 2, figsize=(12, 7.4), sharey=True)
    axes[0,0].set_title("Порядок физических запросов в пакете", loc="left")
    axes[0,1].set_title("Первые N физических запросов каждой задачи", loc="left")
    metrics = [("independently_accepted_at_confirmation", "Принятые финалы, % пар"),
               ("oracle_accepted_input", "Oracle, % пар")]
    timelines = [("global_by_physical_start", "physical"), ("first_n_physical_calls_per_task", "per_task_call_limit")]
    labels = {"old":"Baseline", "improved":"Improved", "control":"Restart off", "restart":"Restart on"}
    for i,(metric,title) in enumerate(metrics):
        axes[i,0].set_ylabel(title)
        for j,(timeline,field) in enumerate(timelines):
            ax = axes[i,j]
            for file,run in zip(files,runs):
                curve = run["anytime"][timeline]
                denominator = run["coverage"]["planned_pairs"]
                if not curve or curve[-1][metric] is None:
                    continue
                name = file.stem.removeprefix("analysis-")
                xs = [0] + [row[field] for row in curve]
                ys = [0] + [100*row[metric]/denominator for row in curve]
                ax.step(xs, ys, where="post", linewidth=1.7, label=labels.get(name,run["run_id"][:8]))
            ax.set_xlim(left=0)
            ax.set_ylim(0,100)
            ax.xaxis.set_major_locator(MaxNLocator(nbins=7, integer=True))
            ax.grid(axis="y", alpha=.23)
            ax.spines[["top","right"]].set_visible(False)
    axes[1,0].set_xlabel("Физические запросы")
    axes[1,1].set_xlabel("N")
    handles,names = axes[0,0].get_legend_handles_labels()
    figure.legend(handles,names,loc="upper center",ncol=len(names))
    figure.tight_layout(rect=(0,0,1,.94))
    figure.savefig(out/"anytime.svg",metadata={"Date":None},bbox_inches="tight")
    plt.close(figure)


def write_comparison(files, out, plot=False):
    """Paired terminal outcomes and observed prefixes for independently run batches."""
    if len(files) < 2:
        raise ValueError("comparison needs two or more analyzed runs")
    runs = [read(path) for path in files]
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    measures = ["local", "replayed", "accepted_final", "oracle"]
    run_rows = [(r["run_id"], r["model"], r["summary"]["physical"], r["coverage"]["unique_inputs"],
                 *[r["summary"][key] for key in measures]) for r in runs]
    blocks = ["# Сопоставление запусков", "", md_table(
        ["Run ID", "Модель", "Физические запросы", "Уникальные входы", "Локально", "Replay", "Независимо", "Oracle"], run_rows)]
    paired = []
    prefixes = []
    global_rows = []
    for data in runs:
        for row in data["anytime"]["global_by_physical_start"]:
            if row["physical"] in (50, 100, 200, 300, 400) or row["physical"] == data["summary"]["physical"]:
                global_rows.append((data["run_id"],row["physical"],row["task"],row["call"],
                                    row["locally_confirmed"],row["independently_accepted_at_confirmation"],row["oracle_accepted_input"]))
        for n in (5, 10, 20, 40):
            row = next((r for r in data["anytime"]["first_n_physical_calls_per_task"]
                        if r["per_task_call_limit"] == n), None)
            if row:
                prefixes.append((data["run_id"], n, row["actual_physical_calls"], row["locally_confirmed"],
                    row["retained_accepted_at_first_input"], row["independently_accepted_at_confirmation"], row["oracle_accepted_input"]))
    blocks += ["## Ретроспективный срез первых N физических запросов на задачу","",
               "Столбцы финалов используют входы, выбранные на полном прогоне. Две временные привязки показывают их генерацию и локальное подтверждение; независимые вердикты получены позднее. Активная модель не получала внешних исходов.","",
               md_table(["Run ID","N","Фактически запросов","Локально","Принятый финал сгенерирован",
                         "Принятый финал подтверждён локально","Oracle"],prefixes)]
    blocks += ["## Ретроспективный срез пакета по глобальному бюджету", "",
               "Порядок задан временем начала физических запросов. Каждая серия последовательно обрабатывала задачи. Накопленное значение включает результат действия данного вызова, даже если выполнение инструмента закончилось после ответа модели.", "",
               md_table(["Run ID","Общих запросов","Текущая задача","Вызов в задаче","Локально",
                         "Принятый финал подтверждён локально","Oracle"],global_rows)]
    for prev, cur in zip(runs, runs[1:]):
        if prev["dataset_content_sha256"] != cur["dataset_content_sha256"]:
            raise ValueError("paired source or statement content differs between runs")
        by_target = [{(r["task"], r["solution"]): r for r in d["pairs"]} for d in (prev,cur)]
        if set(by_target[0]) != set(by_target[1]):
            raise ValueError("comparison datasets have different named pairs")
        for metric in ("final", "oracle"):
            def accepted(row):
                if metric == "final": return row["final"] == "accepted"
                return row["oracle_first_input"] is not None
            if any(d["summary"]["accepted_final" if metric=="final" else "oracle"] is None for d in (prev,cur)):
                continue
            before,after=({k for k,v in group.items() if accepted(v)} for group in by_target)
            paired.append((prev["run_id"],cur["run_id"],metric,len(before & after),
                [k[1] for k in sorted(before - after)], [k[1] for k in sorted(after - before)],
                len(set(by_target[0]) - (before|after))))
    blocks += ["## Исходы на одних и тех же парах","","Один запуск на конфигурацию. Смена результата пары сама по себе не устанавливает причину.","",
               md_table(["Предыдущий","Следующий","Метрика","В обоих","Только в предыдущем",
                         "Только в следующем","Ни в одном"],paired)]
    (out/"comparison.md").write_text("\n".join(blocks))
    if plot:
        plot_comparison(files,runs,out)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("run",type=Path,nargs="?")
    for opt in ("replay","final","corpus","render","out","evaluator","dataset"):p.add_argument("--"+opt,type=Path)
    p.add_argument("--compare",nargs="+",type=Path,metavar="ANALYSIS_JSON")
    p.add_argument("--plot",action="store_true",help="produce anytime.svg for --compare (requires matplotlib)")
    args=p.parse_args()
    if bool(args.evaluator)!=bool(args.dataset):
        p.error("--evaluator and --dataset are used together")
    if args.compare:
        if not args.out:p.error("--compare requires --out")
        write_comparison(args.compare,args.out,args.plot)
    elif args.render:
        if not args.out:p.error("--render requires --out")
        write_tables(read(args.render),args.out)
    else:
        if not args.run:p.error("run directory required")
        report=analyze(args)
        print(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False))


if __name__=="__main__":
    main()
