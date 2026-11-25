"""Reconcile a TrickyBugs snapshot with the two server summaries and host journals."""
import argparse
import ast
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from statistics import median

def read(p):
    return json.loads(p.read_bytes())

def events(p):
    with p.open("rb") as stream:
        return [json.loads(line) for line in stream]

def sha(data):
    return hashlib.sha256(data).hexdigest()

def save(p, data):
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

def distribution(values):
    return {"count": len(values), "min": min(values), "median": median(values), "max": max(values)}

def verdict_reason(run, journal, token_class):
    status = run["status"]
    if status == "semantic_unknown":
        return token_class
    if status == "validator_failure":
        kind = run["error"]["detail"].split()[0]
        code = [e["output"]["code"] for e in journal if e["name"] == "validator.construction" and e["input"]["kind"] == kind][-1]
        try:
            ast.parse(code)
        except SyntaxError as error:
            return f"{kind}: {error.msg}"
        return f"{kind}: fixture disagrees"
    if status == "input_rejected":
        rules = [draft["validation"]["rule"] for draft in run["drafts"]]
        return "input validator demanded stdout" if all("output is empty" in r.lower() for r in rules) else "input constraint"
    failure = next(e for e in journal if e.get("kind") == "generation" and e["output"].get("status") == status)
    out = failure["output"]
    if (out.get("response") or "").rstrip().endswith("END_RESPONSE"):
        return f"{failure['name']}: literal END_RESPONSE"
    return f"{failure['name']}: {out['error']}"

def process(raw, dest):
    snap = raw / "snapshot"
    ds = snap / "datasets/trickybugs50"
    exp = snap / "experiments" / raw.name
    m = read(ds / "manifest.json")
    provenance = read(ds / "provenance.json")["pairs"]
    obs = events(exp / "observations.jsonl")
    osum = read(dest / "observations-summary.json")
    tsum = read(dest / "traces-summary.json")
    assert sha((exp / "observations.jsonl").read_bytes()) == osum["file_sha256"]
    assert not tsum["coverage_issues"]
    index = {}
    for path in (exp / "state/runs").glob("*/report.json"):
        report = read(path)
        key = tuple(report["inputs"][k]["sha256"] for k in ("statement", "submission"))
        assert key not in index
        index[key] = (report, path.parent)
    assert len(index) == len(m) == len(provenance) == len(obs) == len(osum["row_index"]) == tsum["run_count"]
    cases, containers = [], {}
    counters = defaultdict(Counter)
    users = defaultdict(set)
    durations = defaultdict(list)
    metrics = defaultdict(list)
    verify_sources = {}
    for line in (raw / "detail.txt").read_text().splitlines():
        if line.startswith("SOURCE "):
            _, name, digest = line.split()
            assert sha(Path(name).read_bytes()) == digest, name
            verify_sources[name] = digest
    starts = []
    def track(name, item, row=None):
        counters[name][item] += 1
        if row:
            users[name + "/" + item].add(row)

    def measured(task, phase, record):
        if not record or not record.get("container"):
            return
        name = record["container"]
        if name in containers:
            assert containers[name][0:2] == (task, phase)
        else:
            containers[name] = (task, phase, record)

    for pos, (entry, p, o, oi) in enumerate(zip(m, provenance, obs, osum["row_index"], strict=True), 1):
        task = p["task"]
        assert pos == p["row"] == oi["line"]
        hashes = {key: sha((ds / entry[key]).read_bytes()) for key in ("statement","submission","reference")}
        assert hashes == p["sha256"] and hashes["statement"] == oi["statement_sha256"]
        r, folder = index[(hashes["statement"], hashes["submission"])]
        assert (folder/"statement.txt").read_text() == o["statement"]
        assert sha((folder/"submission.cpp").read_bytes()) == hashes["submission"]
        assert (folder/"statement.txt").read_bytes() == (ds / entry["statement"]).read_bytes()
        assert task == Path(entry["statement"]).parent.name
        rid = r["run_id"]
        starts.append(r["created_at"])
        j = events(folder / "events.jsonl")
        assert all(e["run_id"] == rid for e in j)
        rr = read(folder/"reference/report.json") if (folder/"reference/report.json").exists() else {}
        if o["candidate_stdin"] is not None:
            stdin = (folder/"candidate.stdin").read_bytes()
            assert stdin == o["candidate_stdin"].encode() == (folder/r["drafts"][-1]["path"]).read_bytes()
            assert r["drafts"][-1]["hypothesis"] == o["hypothesis"] and r["validation"]["input"]["status"] == "accept"
            assert r["sandbox"]["status"] == rr["status"] == "normal"
            assert r["execution_count"] == rr["execution_count"] == 1
            for label, directory, sbox in [("submission", folder,r["sandbox"]),("reference",folder/"reference",rr)]:
                assert sbox["execute"]["exit_status"] == 0 and not sbox["execute"]["stdout_truncated"]
                data = (directory/"program.stdout").read_bytes()
                assert data == o[label+"_stdout"].encode()
                assert oi[label+"_sha256"] == sha(data)
            if oi["comparison"] == "whitespace_only":
                a, b = o["reference_stdout"], o["submission_stdout"]
                assert a == b+"\n" or b == a+"\n"
        else:
            assert not rr and not (folder/"candidate.stdin").is_file()
        for label,sbox in [("submission",r.get("sandbox") or {}),("reference",rr)]:
            for ph in ("compile","execute"):
                measured(task,label+"."+ph,sbox.get(ph))
        code_ok = {}
        labels = defaultdict(set)
        for e in j:
            n, inp, out = e["name"],e.get("input") or {},e.get("output") or {}
            if n == "validator.construction":
                side, it, code = inp["kind"], inp["iteration"], out["code"]
                ok = True
                try:
                    ast.parse(code)
                except SyntaxError as error:
                    ok = False
                    track("syntax", side+"/"+error.msg, task)
                    if code.rstrip().endswith("}"):
                        ast.parse(code.rstrip()[:-1])
                        track("syntax_probe","parses_after_removal_of_last_brace",task)
                code_ok[side,it] = ok
                track("constructed",side+"/"+out["construction"]+"/"+str(ok))
            if e.get("kind") == "generation":
                dur = (datetime.fromisoformat(e["end"])-datetime.fromisoformat(e["start"])).total_seconds()
                durations[e["name"]].append(dur)
                if n == "generator.generate" and out["status"] != "ok" and (out.get("response") or "").rstrip().endswith("END_RESPONSE"):
                    from v2.contracts import parse
                    from v2.provider import ResponseError
                    text = out["response"].rstrip().removesuffix("END_RESPONSE").rstrip()
                    try:
                        parse(text,"generate",o["statement"])
                        reason = "contract_ok"
                    except ResponseError as err:
                        reason = str(err)
                    track("marker_removal_probe",reason,task)
                if n == "evaluator.review" and out["status"] == "ok":
                    side,it = inp["validator_kind"],inp["iteration"]
                    track("reviewer_votes",f"syntax_ok={code_ok.get((side,it))}/accepted={json.loads(out['response'])['accepted']}")
            if n == "validator.fixture":
                side=inp["kind"]
                fix=inp["fixture"]
                res=out["observed"]
                measured(task,side+".fixture",res.get("observation"))
                labels[side,fix["stdin"],fix["stdout"]].add(fix["expected"])
                if side=="input" and fix["stdout"]:
                    track("fixture_contract","nonempty_stdout_in_input_fixture",task)
                if not out["agrees"]:
                    reason = (res.get("diagnostics") or res["status"]).strip().splitlines()[-1]
                    track("fixture_mismatch",reason,task)
            if n == "validator.fixture_label":
                measured(task,inp["kind"]+".fixture",out["observed"].get("observation"))
            if n in ("input.check","output.check"):
                measured(task,n,out.get("observation"))
                if out["status"]=="reject":
                    track("live_input_reject",out.get("rule") or "unknown",task)
        for (side,_,_), values in labels.items():
            if len(values)>1:
                track("opposed_labels_same_streams",side,task)
        reason=verdict_reason(r,j,oi["comparison"])
        track("terminal_detail",reason,task)
        duration=r["finished_at"]-r["created_at"]
        durations["disposition/"+r["status"]].append(duration)
        sample_ids = [no for no,stdin in re.findall(r"^Sample Input (\d+)[ \t]*\n(.*?)\nSample Output \1[ \t]*$",o["statement"],re.S|re.M)
                      if o["candidate_stdin"] is not None and o["candidate_stdin"].split()==stdin.split()]
        cases.append({"row":pos,"task":task,"run_id":rid,"pipeline_status":r["status"],"detail":reason,
                      "llm_calls":sum(e.get("kind")=="generation" for e in j),
                      "containers":tsum["runs"][rid]["containers_started_with_evidence"],
                      "submission_runs":r["execution_count"],"reference_status":rr.get("status",""),
                      "comparison":oi["comparison"],"official_sample_match":",".join(sample_ids),
                      "stdin":o["candidate_stdin"],"reference_stdout":o["reference_stdout"],"submission_stdout":o["submission_stdout"],
                      "hypothesis":o["hypothesis"],"input_sha256":oi["stdin_sha256"],"solution_sha256":hashes["submission"],
                      "pipeline_seconds":round(duration,3)})
    assert starts==sorted(starts) and len(set(p["task"] for p in provenance))==len(m)
    assert len(containers)==sum(v["containers_started_with_evidence"] for v in tsum["runs"].values())
    for _,phase,rec in containers.values():
        for mtr in ("peak_rss_kib","elapsed_seconds"):
            metrics[phase+"/"+mtr].append(rec[mtr])
    write_csv=dest/"cases.csv"
    with write_csv.open("w",encoding="utf-8",newline="") as stream:
        w=csv.DictWriter(stream,fieldnames=list(cases[0]))
        w.writeheader()
        w.writerows(cases)
    source_files={"observations":exp/"observations.jsonl","manifest":ds/"manifest.json","provenance":ds/"provenance.json","collector_log":exp/"collector.log"}
    report={"source_sha256":{k:sha(path.read_bytes()) for k,path in source_files.items()},"implementation_sha256":verify_sources,
            "tables":counters,"tasks_by_flag":{k:sorted(v) for k,v in users.items()},
            "time_seconds":{k:{"sum":round(sum(v),3),**distribution(v)} for k,v in durations.items()},
            "phase_metrics":{k:distribution(v) for k,v in metrics.items()},
            "containers_per_pair":distribution([c["containers"] for c in cases]),
            "containers_complete_pairs":distribution([c["containers"] for c in cases if c["submission_runs"]==1]),
            "containers_in_failed_pairs":sum(c["containers"] for c in cases if c["submission_runs"]==0)}
    save(dest/"diagnostics.json",report)
    daemon=events(raw/"daemon-journal.jsonl")
    kernel=events(raw/"kernel-journal.jsonl")
    pattern=r"\bep=(hackathon-v2-[a-f0-9]{32})\b"
    host_names=Counter(m for e in daemon for m in re.findall(pattern,e["MESSAGE"]))
    assert set(host_names)==set(containers) and set(host_names.values())=={1}
    sar=[]
    for z in read(raw/"sysstat-overlap.json")["sysstat"]["hosts"][0]["statistics"]:
        if "timestamp" not in z:
            continue
        cpu=z["cpu-load"][0]
        sar.append({"timestamp":z["timestamp"], "cpu_idle_pct":cpu["idle"],"iowait_pct":cpu["iowait"],"steal_pct":cpu["steal"],
                    "load_1m":z["queue"]["ldavg-1"],"blocked":z["queue"]["blocked"],"available_gib":round(z["memory"]["avail"]/1048576,3),
                    "disk_sda_util_pct":next(x["util-percent"] for x in z["disk"] if x["disk-device"]=="sda")})
    host={"daemon_messages":len(daemon),"daemon_priority":Counter(e["PRIORITY"] for e in daemon),
          "service_invocations":Counter((e.get("_COMM","?")+"/"+e["_SYSTEMD_INVOCATION_ID"]) for e in daemon),
          "sandbox_names_in_daemon_journal_and_traces":len(host_names),"kernel_lines":len(kernel),
          "kernel_warnings":[{"utc":datetime.fromtimestamp(int(e["__REALTIME_TIMESTAMP"])/1e6,timezone.utc).isoformat(),"message":e["MESSAGE"]}
                             for e in kernel if "WARNING:" in e["MESSAGE"]],
          "kernel_oom_or_enospc_lines":sum(bool(re.search(r"out of memory|oom.kill|no space left on device|killed process \d+",e["MESSAGE"],re.I)) for e in kernel),
          "host_samples":sar,"daemon_boot_state":(raw/"system-state.txt").read_text(),
          "source_sha256":{p:sha((raw/p).read_bytes()) for p in ("daemon-journal.jsonl","kernel-journal.jsonl","sysstat-overlap.json","system-state.txt")}}
    save(dest/"host-evidence.json",host)
    print(f"Checked {len(cases)} tasks, {len(containers)} distinct containers, {len(daemon)} service messages; wrote cases, diagnostics and host evidence.")

if __name__ == "__main__":
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw",type=Path,help="audit directory with snapshot/ and system logs")
    parser.add_argument("dest",type=Path)
    args=parser.parse_args()
    process(args.raw,args.dest)
