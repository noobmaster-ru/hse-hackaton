"""Offline auditor for the five published statements. This file never enters the model context.

Screen every raw input/output, then replay selected finals and one supported witness per
open pair in a fresh Docker sandbox. Additional supported cases retain their recorded-only
status; no such case alone earns a confirmed pair. Historical mode permits an image change.
"""
import argparse
from collections import Counter
from decimal import Decimal, InvalidOperation, localcontext
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sys
import time

import semantics  # Archived non-overlap and alternative-cover validation, offline only.


class Invalid(ValueError):
    pass


class Unsupported(ValueError):
    pass


STATEMENTS = {
    "1": "49d9a501086fda5a58434cbcdf000dd63706af1fba155a0eba836d10417358b2",
    "2": "8b0c8ca6e10ded6961cfd2687ba9208fd0377e9c89f75c10bdad0027c71247d4",
    "3": "5ac39081bc12fc3c40a35b4eb548f675302ce313f7e6140e65b707fd9ae8e771",
    "4": "acd20c3f333873fddae98913149528190e039a9bf8f4ebb2bd016bbeb5965010",
    "5": "85ade94d5fcb9872c113e582de552ab625be59924e664f7725310556a6c3d54e",
}
FINDINGS = {"wrong_answer", "time_limit", "memory_limit", "runtime_error"}
DECIMAL = re.compile(rb"[+-]?[0-9]+")
REAL = re.compile(rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def require(condition, detail):
    if not condition:
        raise Invalid(detail)


def num(token, lo, hi):
    require(DECIMAL.fullmatch(token), "decimal integer expected")
    value = token.lstrip(b"+-").lstrip(b"0") or b"0"
    require(len(value) <= len(str(max(abs(lo), abs(hi)))), "integer outside bounds")
    n = int(value) * (-1 if token.startswith(b"-") else 1)
    require(lo <= n <= hi, "integer outside bounds")
    return n


def fields(row, n):
    values = row.split()
    require(len(values) == n, "wrong field count on line")
    return values


def parse(t, data):
    data = data.replace(b"\r\n", b"\n")
    require(re.search(rb"[^\x09\x0a\x20-\x7e]", data) is None, "unexpected control or non-ASCII byte")
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    # Preserve the empty array line in task 1, including at EOF.
    while len(lines) > 2 and not lines[-1].strip():
        lines.pop()
    require(lines and lines[0].strip(), "missing header")
    if t == "1":
        n = num(fields(lines[0], 1)[0], 0, 10**6)
        require(len(lines) == 2, "expected a second line containing the array")
        return sorted(num(v, -10**9, 10**9) for v in fields(lines[1], n))
    if t == "2":
        n = num(fields(lines[0], 1)[0], 3, 1200)
        require(len(lines) == n+1, "one coordinate pair per line")
        points = [tuple(num(v, -10000, 10000) for v in fields(line, 2)) for line in lines[1:]]
        require(len(set(points)) == n, "duplicate tower")
        return points
    if t == "3":
        header = lines[0].split()
        require(len(header) in (1, 2), "tree header")
        n = num(header[0], 0, 100000)
        if not n:
            require(len(data.split()) == 1, "trailing tree data")
            return
        require(len(lines) >= 2, "missing tree")
        root = num(header[1] if len(header) == 2 else fields(lines[1], 1)[0], 1, n)
        nodes = lines[1:] if len(header) == 2 else lines[2:]
        require(len(nodes) == n, "one description per node")
        graph = {}
        for line in nodes:
            v, key, left, right, color = fields(line, 5)
            v = num(v, 1, n)
            require(v not in graph and DECIMAL.fullmatch(key) and color in (b"B", b"R"), "invalid node")
            graph[v] = [num(x, 1, n) for x in (left, right) if x != b"null"]
        seen, stack = set(), [root]
        while stack:
            v = stack.pop()
            require(v not in seen, "cycle or repeated parent")
            seen.add(v)
            stack.extend(graph[v])
        require(len(seen) == n, "disconnected tree")
        return
    if t == "4":
        tokens = data.split()
        require(len(tokens) >= 3, "missing block header")
        n = num(tokens[0], 1, 100000)
        w, length = [num(v, 1, 10000) for v in tokens[1:3]]
        require(len(tokens) == 3 + 6*n, "block count")
        bounds = (w, length, 10**9) * 2
        for i, v in enumerate(tokens[3:]):
            num(v, 0, bounds[i % 6])
        try:
            result = semantics.inputs(t, data)
        except OverflowError as exc:
            raise Unsupported("exact non-overlap check exceeds work bound") from exc
        except ValueError as exc:
            # Python's host-side decimal conversion guard can reject very long leading zeroes.
            if "limit" in str(exc):
                raise Unsupported("host integer conversion bound") from exc
            raise Invalid(str(exc)) from exc
        if len(lines) != n+1 or len(lines[0].split()) != 3 or any(len(line.split()) != 6 for line in lines[1:]):
            raise Unsupported("statement describes records per line and also allows newline separators")
        return result
    if t == "5":
        count = num(fields(lines[0], 1)[0], 1, 10000)
        require(len(lines) == 1+2*count, "expected t followed by n and array on separate lines")
        total = 0
        for i in range(count):
            n = num(fields(lines[1+2*i], 1)[0], 2, 200000)
            total += n
            require(total <= 200000, "total array size")
            for v in fields(lines[2+2*i], n):
                num(v, 0, 2**18-1)
        return count
    raise Unsupported("unknown statement")


def closest_squared(points, colors):
    # With two colors and >=3 towers at least one same-color pair exists.
    return min((x-u)**2+(y-v)**2 for i, (x,y) in enumerate(points)
               for j, (u,v) in enumerate(points[:i]) if colors[i] == colors[j])


def output(t, parsed, ref, actual):
    """Token-based scoring avoids counting presentation differences as algorithmic failures."""
    try:
        a, r = actual.split(), ref.split()
        if t == "1":
            return len(a) == len(parsed) and all(num(v,-10**9,10**9)==expected for v,expected in zip(a,parsed))
        if t == "2":
            n=len(parsed)
            if len(a)!=n+1 or len(r)!=n+1 or not REAL.fullmatch(a[0]) or not REAL.fullmatch(r[0]):
                return False
            colors=[num(v,1,2) for v in a[1:]]
            optimum_d2=closest_squared(parsed,[num(v,1,2) for v in r[1:]])
            if len(a[0])>2048:
                raise Unsupported("radius precision exceeds the offline checker bound")
            with localcontext() as ctx:
                ctx.prec=2*len(a[0])+30
                power=Decimal(a[0].decode("ascii"))
                # With distinct integer sites, an optimal same-color distance is at least 1.
                if not Decimal("0.49")<=power<=Decimal("20000"):
                    return False
                eps=Decimal("0.000001")
                lower=(2*(power-eps))**2
                return lower<=optimum_d2<=(2*(power+eps))**2 and lower<=closest_squared(parsed,colors)
        if t == "3":
            return len(r)==1 and r[0] in (b"YES",b"NO") and a==r
        if t == "4":
            if r == [b"NO"]:
                return a == r
            if not r or r[0] != b"YES" or len(r) < 2 or not a or a[0] != b"YES":
                return False
            if any(not DECIMAL.fullmatch(v) for v in a[1:]):
                return False
            return semantics.accepts(t,parsed,ref,actual)
        if t == "5":
            return len(a)==len(r)==parsed and all(num(x,0,2**18-1)==num(y,0,2**18-1) for x,y in zip(a,r))
    except Unsupported:
        raise
    except (ValueError, OverflowError, InvalidOperation):
        return False
    return False


def verdict(t, parsed, ref, actual, status, metrics, lang):
    if (not metrics.get("executed", True) or any(metrics.get(k) for k in
            ("capture_incomplete","stdout_truncated","stderr_truncated","pids_limit_hits","work_space_exhausted"))):
        return "incomplete"
    if status == "time_limit" and metrics.get("cpu_seconds",0) > metrics.get("cpu_limit_seconds",math.inf):
        return status
    if status == "memory_limit" and metrics.get("oom_kills",0)>0:
        return status
    if metrics.get("signal"):
        return "unconfirmed_signal"
    if status == "runtime_error" and lang=="py" and (metrics.get("exit_code") or 0)>0:
        return status
    if status == "success":
        try:
            return "match" if output(t,parsed,ref,actual) else "wrong_answer"
        except Unsupported:
            return "unsupported_output"
    return "unsupported_execution"


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return sha256(data).hexdigest()


def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value,indent=2,ensure_ascii=False)+"\n")
    tmp.replace(path)


def integrity(condition,detail):
    if not condition:
        raise ValueError("integrity: "+detail)


def stream(folder):
    meta=read(folder/"execution.json")
    for channel in ("stdout","stderr"):
        path=folder/(channel+".txt")
        captured=b"" if not meta.get("executed",True) and not path.exists() else path.read_bytes()
        record=meta["streams"][channel]
        integrity(digest(captured)==record["sha256"] and len(captured)==record["captured_bytes"],str(folder/channel))
    stdout=folder/"stdout.txt"
    return meta, stdout.read_bytes() if stdout.exists() else b""


def replay(task, sid, data, parsed, cfg, artifact, expected):
    from harness.runtime.sandbox import Docker
    observed=[]
    for index in range(3 if expected in ("time_limit","memory_limit") else 1):
        d=artifact/str(index+1)
        with Docker(cfg["sandbox"],task.limits,time.monotonic()+180) as box:
            integrity(box.metadata["image_id"]==cfg["sandbox"]["image"],"replay image differs")
            save(d/"environment.json",box.metadata)
            results={}
            for role,prog in (("reference",task.reference),("submission",task.submissions[sid])):
                for phase,payload in (("build",prog.source),("run",data)):
                    e=box.perform(phase,role,prog.language,payload)
                    dest=d/role/phase
                    save(dest/"execution.json",dict(e.metrics,status=e.status,
                         stdout_sha256=digest(e.stdout),stderr_sha256=digest(e.stderr)))
                    (dest/"stdout.txt").write_bytes(e.stdout)
                    (dest/"stderr.txt").write_bytes(e.stderr)
                    if phase=="build" and e.status!="success":
                        return observed+["compile_error" if e.status=="runtime_error" else e.status]
                results[role]=e
                if role=="reference" and (e.status!="success" or verdict(task.problem_id,parsed,e.stdout,e.stdout,e.status,e.metrics,prog.language)!="match"):
                    return observed+["reference_failure"]
            got=results["submission"]
            v=verdict(task.problem_id,parsed,results["reference"].stdout,got.stdout,got.status,got.metrics,task.submissions[sid].language)
            observed.append(v)
            if v!=expected:
                break
    return observed


def audit(args):
    from harness.dataset import TaskSet
    from harness.runtime.config import configuration
    run, out = args.run.resolve(), args.out.resolve()
    batch=read(run/"result.json")
    integrity(batch["status"]!="running","batch still running")
    integrity(not out.is_relative_to(run) and not out.is_relative_to(args.dataset.resolve()),"output overlaps inputs")
    out.mkdir(parents=True,exist_ok=False)
    cfg=configuration(run/"config.json")
    integrity(digest((run/"config.json").read_bytes())==batch["config_sha256"],"effective config hash")
    integrity(re.fullmatch(r"sha256:[a-f0-9]{64}",args.image),"exact image ID required")
    cfg["sandbox"]["image"]=args.image
    report={"status":"running","run_id":batch["run_id"],"run_result_sha256":digest((run/"result.json").read_bytes()),
            "search_revision":batch.get("source_sha256"), "auditor_sha256":digest(Path(__file__).read_bytes()),
            "semantics_sha256":digest(Path(semantics.__file__).read_bytes()),"replay_image":args.image,
            "historical":args.historical,"model_calls":0,"planned_pairs":batch["planned_pairs"],"tasks":{}}
    save(out/"result.json",report)
    for t in batch["planned_tasks"]:
        task=TaskSet.load(args.dataset/t,cfg,selected=batch["inventory"][t]["solutions"])
        td=run/"tasks"/t
        inv=batch["inventory"][t]
        integrity(task.identity()==inv and STATEMENTS.get(t)==inv["statement_sha256"],"unexpected dataset "+t)
        if not (td/"result.json").exists():
            integrity(batch["tasks"][t]["status"]=="unprocessed","missing task report "+t)
            report["tasks"][t]={"status":"unprocessed","solutions":{}}
            continue
        integrity(read(td/"task.json")==inv,"task snapshot "+t)
        for name,p in {"reference":task.reference,**task.submissions}.items():
            integrity((td/"input"/(name+"."+p.language)).read_bytes()==p.source,"source snapshot "+name)
        integrity((td/"input/statement.md").read_bytes()==task.statement,"statement snapshot")
        result=read(td/"result.json")
        integrity(result["solutions"]==batch["tasks"][t]["solutions"],"task summaries differ")
        candidates={}
        for file in sorted((td/"candidates").glob("*.json")):
            c=read(file)
            integrity(c["candidate_id"]==file.stem and re.fullmatch(r"candidate-\d+",file.stem)
                      and re.fullmatch(r"case-\d+",c["case_id"]) and c["target"] in task.submissions,"candidate identity")
            candidates[file.stem]=c

        @lru_cache(maxsize=3)
        def checked(case):
            folder=td/"observations"/case
            data=(folder/"input.txt").read_bytes()
            source=read(folder/"origin.json")
            integrity(digest(data)==source["sha256"] and source["id"]==case and source["size"]==len(data),"origin "+case)
            try:
                parsed=parse(t,data)
            except (Invalid,Unsupported) as exc:
                return data,source,None,"invalid_input" if isinstance(exc,Invalid) else "unsupported_input",str(exc),None
            meta,ref=stream(folder/"reference")
            if meta["status"]!="success" or verdict(t,parsed,ref,ref,meta["status"],meta,task.reference.language)!="match":
                return data,source,None,"reference_failure",None,None
            return data,source,parsed,None,None,ref

        rows={}
        report["tasks"][t]={"solutions":rows,"limits":task.limits}
        for sid,prog in task.submissions.items():
            local=result["solutions"][sid]
            selected=local.get("candidate_id") if local["status"]=="verified" else None
            raw=[cid for cid,c in candidates.items() if c["target"]==sid]
            if selected:
                integrity(selected in raw,"selected candidate missing")
            ordered=([selected] if selected else [])+[c for c in raw if c!=selected]
            info=rows[sid]={"local_status":local["status"],"stop_reason":local.get("stop_reason"),"selected":selected,
                            "confirmed_selected":False,"confirmed_corpus":False,"candidates":[]}
            for cid in ordered:
                c=candidates[cid]
                case=c["case_id"]
                obs=td/"observations"/case
                data,orig,parsed,problem,detail,ref=checked(case)
                integrity(c["sha256"]==orig["sha256"] and c["call_origin"]==orig["call_origin"]
                          and c["artifact"]==str((obs/"input.txt").relative_to(td)),"candidate source "+cid)
                if cid==selected:
                    summ=read(td/local["verification"])
                    integrity(local["case_id"]==case and local["failure_type"]==c["failure_type"]
                              and (td/local["artifact"]).read_bytes()==data and summ["verified"]
                              and summ["input_sha256"]==c["sha256"] and summ["candidate_id"]==cid
                              and summ["target"]==sid and summ["case_id"]==case
                              and summ["expected"]==c["failure_type"],"selected final "+cid)
                row={"id":cid,"case":case,"sha256":c["sha256"],"call_origin":c["call_origin"],"selected":cid==selected,
                     "previous_failure":c["failure_type"]}
                info["candidates"].append(row)
                if problem:
                    row.update(outcome=problem,detail=detail)
                    continue
                for role in ("reference",sid):
                    env=read(td/"build"/role/"environment.json")
                    integrity(args.historical or env["image_id"]==args.image,"search image differs "+cid)
                meta,actual=stream(obs/sid)
                screen=verdict(t,parsed,ref,actual,meta["status"],meta,prog.language)
                row["recorded"]=screen
                if screen not in FINDINGS:
                    row["outcome"]=screen
                    continue
                if info["confirmed_corpus"] and cid!=selected:
                    row["outcome"]="supported_recorded_only"
                    continue
                artifact=out/"tasks"/t/sid/cid
                artifact.mkdir(parents=True)
                (artifact/"input.in").write_bytes(data)
                observed=replay(task,sid,data,parsed,cfg,artifact,screen)
                row.update(observed=observed,replay=str(artifact.relative_to(out)))
                if all(v==screen for v in observed) and len(observed)==(3 if screen in {"time_limit","memory_limit"} else 1):
                    row["outcome"]="confirmed"
                    info["confirmed_corpus"]=True
                    if cid==selected:
                        info["confirmed_selected"]=(screen==c["failure_type"])
                        info["selected_observed_class"]=screen
                else:
                    row["outcome"]="did_not_repeat"
                save(out/"result.json",report)
            print(t,sid,len(raw),info["confirmed_selected"],info["confirmed_corpus"],flush=True)
            save(out/"result.json",report)
    solutions=[s for item in report["tasks"].values() for s in item["solutions"].values()]
    report.update(status="completed",confirmed_selected=sum(s["confirmed_selected"] for s in solutions),
                  confirmed_corpus=sum(s["confirmed_corpus"] for s in solutions),
                  outcomes=dict(Counter(r["outcome"] for s in solutions for r in s["candidates"])))
    save(out/"result.json",report)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    for key in ("run","dataset","harness","out"):
        cli.add_argument("--"+key,type=Path,required=True)
    cli.add_argument("--image",required=True)
    cli.add_argument("--historical",action="store_true")
    args=cli.parse_args()
    sys.path.insert(0,str(args.harness.resolve()))
    audit(args)
