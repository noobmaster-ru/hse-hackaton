"""Audit paired study results from the frozen plan, captured wire and independent replay."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from datetime import datetime
import json
from math import comb, sqrt
from pathlib import Path
import sqlite3


CUTS = {
    "physical": [0, 1, 5, 10, 20, 40, 60, 100],
    "tokens": [0, 5000, 10000, 25000, 50000, 100000, 250000, 500000, 1000000],
    "seconds": [0, 10, 30, 60, 120, 240, 480, 900, 1800],
    "program_runs": [0, 2, 10, 20, 50, 100, 200, 400, 800],
    "unique_inputs": [0, 1, 5, 10, 20, 50, 100, 200, 400],
}
EMPTY = dict(physical=0, tokens=0, unknown_usage=0, seconds=0.0, program_runs=0,
             unique_inputs=0, final=0, oracle=0)


def load(path, default=None):
    return json.loads(path.read_bytes()) if path.is_file() else default


def seconds(value):
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    return value


def write_csv(path, rows):
    if not rows:
        path.write_text("")
        return
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def wilson(hits, n):
    if not n:
        return None
    z = 1.959963984540054
    p = hits/n
    spread = z * sqrt(p*(1-p)/n + z*z/(4*n*n))
    center = p + z*z/(2*n)
    return [round(max(0, (center - spread)/(1 + z*z/n)), 6),
            round(min(1, (center + spread)/(1 + z*z/n)), 6)]


def binomial_lower(x, n, alpha):
    if x == 0:
        return 0.0
    lo, hi = 0.0, 1.0
    for _ in range(55):
        p = (lo + hi)/2
        tail = sum(comb(n, k)*p**k*(1-p)**(n-k) for k in range(x, n+1))
        if tail < alpha:
            lo = p
        else:
            hi = p
    return (lo + hi)/2


def paired_stats(differences):
    """One independent task per contrast; exact simultaneous bounds for p_win - p_loss."""
    n = len(differences)
    w, l = differences.count(1), differences.count(-1)
    if not n:
        return dict(n=0, wins=0, losses=0, ties=0, delta_pp=None, ci95_pp=None, sign_test_p=None)
    alpha = .05/4  # two exact, two-sided component intervals with Bonferroni correction
    lower = binomial_lower(w, n, alpha) - (1 - binomial_lower(n-l, n, alpha))
    upper = (1-binomial_lower(n-w, n, alpha)) - binomial_lower(l, n, alpha)
    m = w+l
    p = min(1, 2*sum(comb(m, k) for k in range(min(w,l)+1))/2**m) if m else None
    return dict(n=n, wins=w, losses=l, ties=n-w-l, delta_pp=round(100*(w-l)/n, 3),
                ci95_pp=[round(100*lower, 3), round(100*upper, 3)], sign_test_p=p)


def get_events(folder):
    path = folder / "search/events.jsonl"
    if not path.is_file():
        return []
    raw = path.read_bytes()
    lines = raw.splitlines()
    found = []
    for i, line in enumerate(lines):
        try:
            found.append(json.loads(line))
        except ValueError:
            if i != len(lines)-1 or raw.endswith(b"\n"):
                raise
    return found


def timeline(events, start):
    states = [EMPTY.copy()]
    current = EMPTY.copy()
    for moment, _, updates in sorted(events, key=lambda e: (e[0], e[1])):
        for key, value in updates.items():
            if key in ("final", "oracle"):
                current[key] = max(current[key], value)
            else:
                current[key] += value
        current["seconds"] = max(0, moment - start)
        states.append(current.copy())
    return states


def first_point(track, key):
    return next((p for p in track if p[key]), None)


def get_plan(plan):
    rows = [(r["task"],r["arm"]) for r in plan["rows"]]
    if len(rows) != len(set(rows)):
        raise ValueError("Ambiguous repeated task/arm in plan (analyze seeds separately)")
    return rows


def read_row(root, task, arm, direct_cap=None, reserved=None):
    first = arm == "direct_one"
    direct = first or arm == "direct_multi"
    folder = root / task / ("direct_multi" if first else arm)
    run = load(folder / "run.json", {})
    result = load(folder / "search.json", {})
    audit = load(folder / "audit.json", {})
    generated = load(folder / "generated_audit.json", {})
    chosen = "1" if first else run.get("chosen")
    if chosen is not None:
        chosen = str(chosen)
    outcomes = {str(k): v for k, v in audit.get("outcomes", {}).items() if not first or str(k) == "1"}
    origin = audit.get("expanded", {})
    sel = outcomes.get(chosen)
    state = run.get("status")
    stamps = []
    changes = []
    calls = []
    errors = Counter()
    prompt = output = charged = length = native = 0
    unknown = 0
    reservations = reserved or {}
    first_corpus = []
    final_events = []
    signature = set()
    focus = set()
    for wire in sorted((folder / "wire").glob("[0-9]*")):
        i = int(wire.name)
        if first and i != 1:
            continue
        request_file = wire / "request.json"
        if not request_file.is_file():
            continue
        m = load(wire / "meta.json", {})
        reply = load(wire / "response.json", {})
        err = load(wire / "error.json", {})
        usage = m.get("usage") or reply.get("usage") or {}
        choice = (reply.get("choices") or [{}])[0]
        http = m.get("http", err.get("http", 200 if reply else None))
        if http != 200:
            errors[str(http)] += 1
        fin = m.get("finish_reason") or choice.get("finish_reason")
        charged += 1
        length += int(fin == "length")
        native += bool((choice.get("message") or {}).get("tool_calls"))
        prompt += usage.get("prompt_tokens", 0)
        output += usage.get("completion_tokens", 0)
        unknown += int("total_tokens" not in usage)
        t0 = seconds(m.get("start", m.get("started_at")))
        if t0 is None:
            t0 = reservations.get(i)
        t1 = seconds(m.get("end", m.get("finished_at")))
        calls.append(dict(i=i, t0=t0, t1=t1, http=http))
        if t0 is not None:
            changes.append((t0, 0, {"physical":1}))
            stamps.append(t0)
        if t1 is not None:
            stamps.append(t1)
            changes.append((t1, 1, {"tokens":usage.get("total_tokens",0),
                                     "unknown_usage":int("total_tokens" not in usage)}))
            if direct:
                key = str(i)
                item = origin.get(key, {})
                digest = item.get("sha256") if isinstance(item, dict) else None
                if digest and digest not in signature:
                    signature.add(digest)
                    changes.append((t1, 2, {"unique_inputs":1}))
                decision = load(folder / "proposals" / f"{i:03}.json", {})
                when = t1 if first else seconds(decision.get("local_completed_at")) or t1
                if not first and decision.get("local_executions"):
                    changes.append((when, 2, {"program_runs":int(decision["local_executions"])}))
                if outcomes.get(key) == "accepted":
                    changes.append((when, 3, {"oracle":1}))
                    first_corpus.append((when, i, key))
                    if key == chosen:
                        select_at = None
                        if first or str(run.get("local_pick")) == chosen:
                            select_at = when
                        elif run.get("stop") != "direct_tranche" or direct_cap and int(run.get("physical", 0)) >= direct_cap:
                            select_at = seconds(run.get("finished_at"))
                        if select_at is not None:
                            final_events.append((select_at, i if first or str(run.get("local_pick")) == chosen
                                                else int(run.get("physical",i)), key))
                            changes.append((select_at, 4, {"final":1}))
    # The scheduler reserves before saving the request. Preserve those calls after interruption.
    recorded = {c["i"] for c in calls}
    for i, at in reservations.items():
        if i in recorded or first and i != 1:
            continue
        charged += 1
        unknown += 1
        changes.append((at,0,{"physical":1,"unknown_usage":1}))
        stamps.append(at)
        calls.append(dict(i=i,t0=at,t1=None,http=None))
    calls.sort(key=lambda c:c["i"])
    logs = [] if direct else get_events(folder)
    local_case = local_candidate = None
    sols = result.get("solutions", {})
    if len(sols) == 1:
        solution, = sols.values()
        local_candidate = solution.get("candidate_id")
        cert = solution.get("verification")
        if cert:
            local_case = load(folder / "search" / cert, {}).get("case_id")
    verified = False
    verify_calls = attempted = search_kind = summaries = retries = target_calls = 0
    tools = Counter()
    episodes = set()
    last_call = 0
    for e in logs:
        kind = e["name"]
        p, v = e.get("input") or {}, e.get("output") or {}
        at = seconds(e["timestamp"])
        if kind == "llm_request_started":
            last_call = p["call_id"]
            search_kind += int(p.get("request_kind") == "search")
            summaries += int(p.get("request_kind") == "episode_summary")
            retries += int(p.get("retry_of") is not None)
            target_calls += int(p.get("search_mode") == "target")
            if p.get("request_kind") == "search":
                episodes.add(p.get("episode_id"))
            if p.get("focused_target"):
                focus.add(p["focused_target"])
        elif kind == "tool_completed":
            tools[p["name"]] += 1
            verify_calls += int(p["name"] == "verify_candidates")
        elif kind == "case_completed":
            key = p["id"]
            delta = {"unique_inputs":1, "program_runs":1+sum(bool(o.get("executed")) for o in v["outcomes"].values())}
            if outcomes.get(key) == "accepted":
                delta["oracle"] = 1
                first_corpus.append((at,(p.get("call_origin") or {}).get("call_id",last_call),key))
            changes.append((at, 3, delta))
        elif kind == "verification_completed":
            attempted += 1
            if v.get("verified"):
                verified = True
                if sel == "accepted" and p["candidate_id"] == local_candidate and local_case == chosen:
                    final_events.append((at,last_call,chosen))
                    changes.append((at,4,{"final":1}))
    available = bool(run or calls or logs)
    terminal = (bool(run.get("finished_at")) or state in {"finished","completed","complete","done","ok"})
    interrupted = state in {"partial","interrupted","running","failed","error","infrastructure_error","incomplete"}
    if not first and direct and run.get("stop") == "direct_tranche" and direct_cap and charged < direct_cap:
        interrupted = True
    if first:
        terminal = bool(calls and calls[0]["t1"] is not None)
        interrupted = False
    status = "finished" if terminal and not interrupted else "partial" if available else "not_run"
    audited = audit.get("status") == "complete"
    if first:
        audited = (terminal and "1" in outcomes) or (audited and terminal)
    full_audit = status == "finished" and audited
    if status == "finished" and full_audit:
        if not direct and verified and chosen is None:
            raise ValueError(f"{task}/{arm}: verified candidate missing from run selection")
        if (sel == "accepted") != bool(final_events):
            raise ValueError(f"{task}/{arm}: accepted final without corresponding timed proof")
        if any(v == "accepted" for v in outcomes.values()) != bool(first_corpus):
            raise ValueError(f"{task}/{arm}: accepted primary input without originating event")
    start = seconds(run.get("started_at")) or (min(stamps) if stamps else 0)
    ended = seconds(run.get("finished_at")) if not first else (calls[0]["t1"] if calls else None)
    if ended is not None:
        changes.append((ended, 5, {}))
    # For a resumed Direct Multi, remove idle gaps between scheduled tranches.
    ranges = run.get("tranches", [])
    if direct and ranges and not first:
        windows = [(seconds(v.get("started_at",v.get("start"))),seconds(v.get("finished_at",v.get("end"))))
                   for v in ranges]
        if all(a is not None and b is not None for a,b in windows):
            def active(at):
                return sum(max(0,min(at,b)-a) for a,b in windows)
            changes=[(active(t),priority,delta) for t,priority,delta in changes]
            start=0
    track = timeline(changes, start)
    final = bool(final_events)
    oracle = bool(first_corpus)
    final_info = min(final_events, default=(None,None,None))
    oracle_info = min(first_corpus, default=(None,None,None))
    success_known = int(final) if full_audit or final else None
    oracle_known = int(oracle) if full_audit or oracle else None
    stats = result.get("agent", {})
    stop = run.get("stop", result.get("stop_reason"))
    cts = result.get("counts", {})
    solutions = list(result.get("solutions", {}).values())
    raw_candidates = sum(s.get("raw_candidates",0) for s in solutions)
    n_exec = track[-1]["program_runs"]
    taxonomy = ("not_started" if not available else "incomplete_search" if not terminal or interrupted else
                "independent_audit_pending" if not audited else "accepted" if final else
                "unrealized_accepted_candidate" if oracle else "local_final_rejected" if verified else
                "infrastructure_or_transport" if stop in {"provider_error","insufficient_quota","rate_limit","context_budget","compile_error","reference_failure"} else
                "invalid_or_unparsed_only" if outcomes and set(outcomes.values()) <= {"invalid_input","parse_error"} else
                "candidates_without_independent_confirmation" if raw_candidates else
                "no_online_program_execution" if not direct and not n_exec else "no_accepted_executed_candidate")
    origin_counts = Counter(outcomes.values())
    record = dict(task=task,arm=arm,status=status,audit=audit.get("status") or "not_run",
                  finished_audited=int(full_audit),stop=stop,physical=charged,
                  request_timing_missing=sum(c["t0"] is None or c["t1"] is None for c in calls),
                  http_429=errors["429"],http_errors=sum(errors.values()),prompt_tokens=prompt,completion_tokens=output,
                  known_total_tokens=track[-1]["tokens"],unknown_usage=unknown,length_finishes=length,native_replies=native,
                  search_calls=search_kind if not direct else charged,summary_calls=summaries,retry_calls=retries,
                  target_calls=target_calls,target_focus_count=len(focus),restarts=stats.get("restarts",max(0,len(episodes)-1)),
                  restart_attempts=stats.get("restart_attempts"),generator_tools=tools["run_generator"],
                  direct_input_tools=tools["test_input"],verification_tools=verify_calls,
                  verification_events=attempted,raw_candidates=raw_candidates if not direct else None,
                  duplicate_inputs=cts.get("duplicates",0),inadmissible=cts.get("inadmissible",0),
                  local=(int(bool(run.get("local_pick"))) if arm=="direct_multi" and available else
                         None if direct or not available else int(verified)),
                  final=success_known,oracle=oracle_known,first_oracle_call=oracle_info[1],first_oracle_key=oracle_info[2],
                  final_call=final_info[1],final_key=final_info[2],classified=len(outcomes),
                  verdicts=json.dumps(dict(sorted(origin_counts.items())),separators=(",",":")),
                  unique_inputs_timed=track[-1]["unique_inputs"],search_program_runs=track[-1]["program_runs"],
                  elapsed_seconds=round(track[-1]["seconds"],3),failure_class=taxonomy,
                  generated_audit=generated.get("status"),
                  generated_oracle=(int(bool(generated.get("all_generated_oracle"))) if generated.get("status")=="complete"
                                    else oracle_known if direct else None),
                  chosen=chosen,chosen_outcome=sel)
    if charged != track[-1]["physical"] and full_audit:
        raise ValueError(f"{task}/{arm}: physical request timestamp missing; check wire metadata")
    return record, track


def aggregate(rows, n_manifest):
    by_arm = defaultdict(dict)
    for row in rows:
        by_arm[row["arm"]][row["task"]] = row
    arms = {}
    for name, tasks in by_arm.items():
        rs = list(tasks.values())
        done = [r for r in rs if r["finished_audited"]]
        counts = dict(planned=len(rs), started=sum(r["status"]!="not_run" for r in rs),
                      finished=sum(r["status"]=="finished" for r in rs),partial=sum(r["status"]=="partial" for r in rs),
                      finished_audited=len(done), original_manifest=n_manifest)
        for key in ("final","oracle","generated_oracle"):
            hits = sum(r[key] or 0 for r in rs)
            unknown = sum(r[key] is None for r in rs)
            evaluated = [r for r in done if r[key] is not None]
            matched_hits = sum(r[key] for r in evaluated)
            counts[key] = dict(known_hits=hits,unknown=unknown,
                planned_yield=hits/len(rs),planned_identification_bounds=[hits/len(rs),(hits+unknown)/len(rs)],
                manifest_yield=hits/n_manifest,finished_audited_hits=matched_hits,
                finished_and_evaluated=len(evaluated),finished_audited_rate=matched_hits/len(evaluated) if evaluated else None,
                finished_audited_wilson95=wilson(matched_hits,len(evaluated)))
        arms[name]=counts
    contrasts = [("full",arm) for arm in by_arm if arm!="full"]
    contrasts += [(a,b) for a,b in (("no_target","no_restart"),("direct_multi","direct_one"),
                       ("basic_agent","direct_one")) if a in by_arm and b in by_arm]
    pairs = []
    for a,b in contrasts:
        common = sorted(by_arm[a].keys() & by_arm[b].keys())
        matched = [k for k in common if by_arm[a][k]["finished_audited"] and by_arm[b][k]["finished_audited"]]
        pair = dict(left=a,right=b,planned_common=len(common),matched_tasks=matched)
        for key in ("final","oracle"):
            pair[key] = paired_stats([by_arm[a][k][key]-by_arm[b][k][key] for k in matched])
        pairs.append(pair)
    actual = [r for r in rows if r["arm"]!="direct_one"]
    return dict(arms=arms,paired=pairs,physical_resource_totals={key:sum(r[key] for r in actual) for key in (
        "physical","http_429","prompt_tokens","completion_tokens","known_total_tokens","unknown_usage","search_program_runs")},
        uncertainty="Wilson 95% for the finished/audited binary task outcomes. Paired difference uses a conservative simultaneous exact interval for within-task wins and losses. Exact conditional sign test excludes tied tasks. Single runs, curated sample.",
        accounting="Direct One shares the first physical attempt of Direct Multi. Planned and original-manifest yields are lower bounds where observations are missing; missing audits do not count as measured negatives.")


def curves(rows, tracks):
    output=[]
    for arm in sorted({r["arm"] for r in rows}):
        group=[r for r in rows if r["arm"]==arm]
        seq=[tracks[r["task"],arm] for r in group]
        for axis, thresholds in CUTS.items():
            limit=max(t[-1][axis] for t in seq)
            for cut in sorted({n for n in thresholds if n<=limit}|{limit}):
                points=[t[bisect_right(t,cut,key=lambda p:p[axis])-1] for t in seq]
                start=[int(r["status"]!="not_run" and p["physical"]>0) for r,p in zip(group,points)]
                output.append(dict(arm=arm,axis=axis,cutoff=round(cut,6),planned=len(group),started=sum(start),
                    unstarted=len(group)-sum(start),active=sum(bool(s) and (t[-1][axis]>cut or r["status"]=="partial")
                        for s,t,r in zip(start,seq,group)),
                    reached_cutoff=sum(r["status"]!="not_run" and t[-1][axis]>=cut for t,r in zip(seq,group)),
                    audit_pending=sum(not r["finished_audited"] for r in group),
                    final=sum(p["final"] for p in points),oracle=sum(p["oracle"] for p in points),
                    missing_usage=sum(p["unknown_usage"] for p in points)))
    return output


def trace_inventory(folder):
    """Keep evidence references and event totals without exporting prompts or input bytes."""
    result=[]
    by_call={}
    for event in get_events(folder):
        kind=event["name"]
        data=event.get("input") or {}
        out=event.get("output") or {}
        if kind=="llm_request_started":
            number=data["call_id"]
            record=dict(call=number,phase=data.get("search_mode"),kind=data.get("request_kind"),
                        episode=data.get("episode_id"),targets=[],cases=0,role_runs=0,verification_events=[],
                        tools=[])
            by_call[number]=record
            result.append(record)
        elif kind=="llm_request_completed" and data.get("call_id") in by_call:
            by_call[data["call_id"]].update(finish_reason=data.get("finish_reason"),status=data.get("status"))
        elif kind=="tool_completed" and data.get("call_id") in by_call:
            by_call[data["call_id"]]["tools"].append(dict(tool=data.get("name"),status=out.get("status"),
                tested=out.get("tested"),duplicates=out.get("duplicates"),
                inadmissible=out.get("inadmissible_inputs",0)))
        elif kind=="case_completed":
            ci=(data.get("call_origin") or {}).get("call_id")
            if ci in by_call:
                by_call[ci]["cases"]+=1
                by_call[ci]["role_runs"]+=1+sum(o.get("executed",False) for o in out["outcomes"].values())
                if any(o.get("candidate_id") for o in out["outcomes"].values()):
                    by_call[ci]["targets"].append(dict(case=data["id"],candidates=[
                        o["candidate_id"] for o in out["outcomes"].values() if o.get("candidate_id")]))
        elif kind=="verification_completed" and result:
            result[-1]["verification_events"].append(dict(candidate=data.get("candidate_id"),
                verified=bool(out.get("verified")),status=out.get("status")))
    return result


def analyze(run, plan, destination, n_manifest):
    records, tracks = [], {}
    ledger = defaultdict(dict)
    if (run / "ledger.sqlite").is_file():
        uri = (run / "ledger.sqlite").resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri,uri=True) as db:
            for task, arm, at in db.execute("select task,arm,at from calls order by rowid"):
                bucket=ledger[task,arm]
                bucket[len(bucket)+1]=at
    caps = {}
    for stage in plan.get("schedule",[]):
        for task,arm,n in stage:
            caps[task,arm] = max(n,caps.get((task,arm),0))
    for task,arm in get_plan(plan):
        actual="direct_multi" if arm=="direct_one" else arm
        row,track=read_row(run,task,arm,caps.get((task,actual)),ledger.get((task,actual)))
        records.append(row)
        tracks[task,arm]=track
    destination.mkdir(parents=True,exist_ok=True)
    figs=destination/"figures"
    figs.mkdir(exist_ok=True)
    write_csv(destination/"results.csv",records)
    points=curves(records,tracks)
    write_csv(figs/"anytime.csv",points)
    (destination/"full_traces.json").write_text(json.dumps({r["task"]:trace_inventory(run/r["task"]/"full")
        for r in records if r["arm"]=="full"},indent=2)+"\n")
    write_csv(destination/"activation.csv",[{k:r[k] for k in ("task","arm","status","physical","restarts",
        "restart_attempts","target_calls","target_focus_count","generator_tools","direct_input_tools",
        "verification_tools","verification_events")} for r in records])
    (destination/"summary.json").write_text(json.dumps(aggregate(records,n_manifest),indent=2,ensure_ascii=False)+"\n")
    return records


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for k in ("run","plan","destination"):
        parser.add_argument(k,type=Path)
    parser.add_argument("--manifest-size",type=int,default=15)
    args=parser.parse_args()
    analyze(args.run,load(args.plan),args.destination,args.manifest_size)
