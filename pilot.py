"""Frozen cohort baseline, targeted generation, and paired rejudging."""
import argparse
import fcntl
import hashlib
import json
import os
import time
from dataclasses import asdict
from pathlib import Path

from data_pilot.loader import MANIFEST, REVISION, iter_bundle, load_custom
from data_pilot.metrics import summarize
from generation import BudgetStop, CalibrationError, Engine, Ledger, Limits, OpenRouter, Probe
from generation.ledger import digest, dump
from generation.transport import MODEL, ModelError
from judge import CompileError, Judge, JudgeError, output, run

FAILURES={"RE","WA","TLE","MLE","OLE"}
STATE=Path("/var/lib/codehacker")

def calibrate(engine,j,ctx):
    task=j.task
    official={v["input"]:v["output"] for v in task["tests"]}
    for kind in ("validator","checker"):
        if not task.get(kind):
            continue
        custom=task.get("calibration",{}).get(kind)
        if custom:
            def probes(rows):
                return [Probe(tuple(p["args"]),p["expected"],p["label"],p["provenance"]) for p in rows]
            training,holdout=probes(custom["training"]),probes(custom["holdout"])
        else:
            probes=[]
            for text,answer in list(official.items())[:2]:
                args=(text,) if kind=="validator" else (text,answer)
                probes.append(Probe(args,True,digest(args),"stored official test"))
            if len(probes)<2:
                raise CalibrationError("supply distinct training and holdout probes")
            training,holdout=probes[:1],probes[1:]
            supplemental=task.get("negative_probes",{}).get(kind,{})
            for split,target in (("training",training),("holdout",holdout)):
                for p in supplemental.get(split,[]):
                    args=tuple(task["tests"][a["test_index"]]["input"] if isinstance(a,dict) else a
                               for a in p["args"])
                    target.append(Probe(args,p["expected"],p["label"],p["provenance"]))
        def build(src):
            setattr(j,kind,j.compile(src))
            if kind=="validator":
                return j.valid
            def check(text,answer):
                expected=official.get(text)
                if expected is None:
                    expected=output(run(j.reference,text,**j.limits))
                return j.accepts(text,answer.encode(),expected.encode())
            return check
        result=engine.calibrate(kind=kind,problem_id=task["id"],context_id=ctx,
            statement=task["description"],source=task[kind],build=build,training=training,holdout=holdout)
        ctx=digest([ctx,kind,result.source])
    return ctx

def suite(ledger,ctx,j,sol,tests,augmented=False):
    try:
        program=j.compile(sol["code"])
    except CompileError as e:
        return "fail",{"verdict":"CE","detail":str(e)[:300]}
    for test in tests:
        text=test["input"]
        key=digest(["suite",ctx,sol["id"],test,augmented])
        result=ledger.saved(key)
        if not result:
            result=j.check(program,text,test.get("output"))
            if augmented and result["verdict"] in FAILURES:
                repeat=j.check(program,text)
                if repeat["verdict"]!=result["verdict"]:
                    result={"verdict":"JUDGE_ERROR","detail":"unreproduced failure","runs":[result,repeat]}
            if result["verdict"] not in ("JUDGE_ERROR","INVALID"):
                ledger.save(key,result)
        if result["verdict"]!="AC":
            return ("fail" if result["verdict"] in FAILURES else "infra"),result
    return "pass",{}

def benchmark(tasks,engine,directory,identity):
    ledger=engine.ledger
    started=time.monotonic()
    judges={}; contexts={}; rows={}; errors=[]; stop=None
    attempts={}; augmented={}; valid_counts=[]
    suite_context=digest(identity)
    for t in tasks:
        for label in ("correct","incorrect"):
            for s in t[label]:
                rows[t["id"],s["id"]]={"problem_id":t["id"],"id":s["id"],"label":label,
                    "before":"pending","after":"pending","targeted":False,"confirmed":False}
    def report():
        report={"identity":identity,"invocation_seconds":round(time.monotonic()-started,2),
                "first_started_unix":first["at"],"elapsed_since_first_seconds":round(time.time()-first["at"],2),
                "usage":ledger.totals(),"stop":stop,"errors":errors,"metrics":summarize(rows.values(),valid_counts),
                "solutions":list(rows.values()),"counterexamples":{k:list(v) for k,v in augmented.items()}}
        path=directory/"report.json"
        temp=path.with_suffix(".tmp")
        temp.write_text(json.dumps(report,ensure_ascii=False,indent=2)); temp.replace(path)
    first=ledger.save("start",{"at":time.time(),"identity":identity})
    if first["identity"]!=identity:
        raise ValueError("checkpoint identity mismatch")
    for t in tasks:
        pid=t["id"]
        try:
            ctx=digest([suite_context,t])
            j=Judge(t)
            contexts[pid]=calibrate(engine,j,ctx)
            judges[pid]=j
        except (BudgetStop,ModelError) as e:
            stop=str(e)
            errors.append({"task":pid,"phase":"calibration","detail":stop})
            break
        except (JudgeError,OSError,CalibrationError,ValueError) as e:
            errors.append({"task":pid,"phase":"prepare","detail":str(e)[:500]})
            for r in rows.values():
                if r["problem_id"]==pid:
                    r["before"]=r["after"]="infra"
            continue
        for sol in t["correct"]+t["incorrect"]:
            r=rows[pid,sol["id"]]
            try:
                status,detail=suite(ledger,contexts[pid],j,sol,t["tests"])
            except (OSError,ValueError,JudgeError) as e:
                status,detail="infra",{"detail":str(e)[:300]}
            r["before"]=status
            if status!="pass":
                r["after"]=status
                r["baseline_detail"]=detail
        report()
    for t in tasks:
        pid=t["id"]
        if pid not in judges:
            continue
        j=judges[pid]
        for sol in t["incorrect"]:
            sid=sol["id"]; r=rows[pid,sid]
            if r["before"]!="pass" or stop:
                continue
            try:
                target=j.compile(sol["code"])
                engine.run(problem_id=pid,solution_id=sid,context_id=contexts[pid],statement=t["description"],
                    source=sol["code"],evaluate=lambda text:j.check(target,text),
                    run_generator=lambda src:output(run(j.compile(src),"")))
            except (BudgetStop,ModelError) as e:
                stop=str(e)
            except (JudgeError,OSError,ValueError) as e:
                errors.append({"task":pid,"id":sid,"phase":"generation","detail":str(e)[:300]})
        # Reconstruct from committed assessments even after a crash or budget stop.
        for sol in t["incorrect"]:
            sid=sol["id"]; r=rows[pid,sid]
            scope=dump([contexts[pid],pid,sid,digest([sol["code"],t["description"]]),engine.transport.name])
            r["targeted"]=bool(ledger.db.execute("SELECT 1 FROM requests WHERE scope=? LIMIT 1",(scope,)).fetchone())
            proposals=[]
            validations={}
            for entry, in ledger.db.execute("SELECT record FROM assessments WHERE json_extract(record,'$.scope')=?",(scope,)):
                record=json.loads(entry)
                if "input" not in record:
                    proposals.extend(record.get("proposal_hashes",[]))
                    if record.get("issues"):
                        errors.append({"task":pid,"id":sid,"phase":"generation","issues":record["issues"]})
                    continue
                validations[digest(record["input"])]=("valid" if record["valid_input"] is True else
                                    "invalid" if record["valid_input"] is False else "infra")
                if record["verdict"] in ("JUDGE_ERROR","UNSTABLE"):
                    errors.append({"task":pid,"id":sid,"phase":"assessment","detail":record["runs"]})
                if record["confirmed"]:
                    r["confirmed"]=True; r["after"]="fail"
                    augmented.setdefault(pid,{})[record["input"]]=True
                if record["verdict"]=="AC" or record["confirmed"]:
                    attempts.setdefault(pid,{})[record["input"]]=True
            valid_counts.extend(validations.get(h,"pending") for h in proposals)
        for sol in t["correct"]+t["incorrect"]:
            r=rows[pid,sol["id"]]
            if r["before"]=="pass" and not r["confirmed"]:
                try:
                    r["after"],detail=suite(ledger,contexts[pid],j,sol,
                        ({"input":text} for text in attempts.get(pid,{})),augmented=True)
                    if detail:r["after_detail"]=detail
                except (OSError,ValueError,JudgeError) as e:
                    r["after"]="infra"; errors.append({"task":pid,"id":sol["id"],"detail":str(e)[:300]})
        report()
    report()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--approved",action="store_true",required=True)
    parser.add_argument("--custom",type=Path)
    args=parser.parse_args()
    tasks=[load_custom(args.custom)] if args.custom else list(iter_bundle())
    root=Path(__file__).resolve().parent
    supplements=root/"data_pilot/calibration.json"
    if not args.custom and supplements.exists():
        labelled=json.loads(supplements.read_text())
        for t in tasks:
            t["negative_probes"]=labelled.get(t["id"],{})
    files=[root/"judge.py",root/"pilot.py",root/"executor/broker.py",root/"executor/scoped-runsc.py",
           *sorted((root/"generation").glob("*.py"))]
    identity={"revision":REVISION if not args.custom else "custom","manifest":digest(tasks) if args.custom else
        hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),"upstream":"0e6b42ce56348dbbb2dc237b9a0c6d7d0d5544cc",
        "image":(root/"executor/image.id").read_text().strip(),"model":MODEL,"temperature":0,"reasoning":"none",
        "limits":asdict(Limits()),"max_rounds":2,"code":digest([p.read_text() for p in files]),
        "calibration":digest([t.get("negative_probes") for t in tasks])}
    directory=STATE/("pilot-"+digest(identity)[:20]); directory.mkdir(exist_ok=True)
    with (directory/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        benchmark(tasks,Engine(Ledger(directory/"state.sqlite"),OpenRouter()),directory,identity)

if __name__=="__main__":
    main()
