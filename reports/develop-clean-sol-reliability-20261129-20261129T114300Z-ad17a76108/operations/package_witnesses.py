#!/usr/bin/env python3
"""Export one independently replayed test per confirmed pair from the frozen full logs."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
import zipfile


def require(ok, detail):
    if not ok: raise ValueError(detail)


def digest(data):
    return sha256(data).hexdigest()


def file_sha(path):
    h=sha256()
    with path.open("rb") as source:
        while block:=source.read(2**20): h.update(block)
    return h.hexdigest()


class Evidence:
    def __init__(self,archive):
        self.archive=archive
        names=archive.namelist()
        require(len(names)==len(set(names)),"Duplicate file in evidence ZIP")
        self.index={}
        with archive.open("integrity/files.sha256.jsonl") as f:
            for line in f:
                row=json.loads(line)
                name=row["name"]
                require(name not in self.index,"Duplicate file in package checksum ledger")
                self.index[name]=row

    def data(self,name):
        row=self.index[name]
        data=self.archive.read(name)
        require(digest(data)==row["sha256"] and len(data)==row["bytes"],"File integrity mismatch: "+name)
        return data

    def record(self,name):
        return json.loads(self.data(name))


def witness(evidence, target, solution, info, row, base, image, auditor, language):
    selected=info["confirmed_selected"]
    case,cid,kind=row["case"],row["id"],row["recorded"]
    require(re.fullmatch(r"case-\d+",case) and re.fullmatch(r"candidate-\d+",cid),"Invalid case or candidate ID")
    require(row["outcome"]=="confirmed" and kind in {"wrong_answer","time_limit","memory_limit","runtime_error"},
            "Candidate has no supported independent verdict")
    n=3 if kind in ("time_limit","memory_limit") else 1
    require(row["observed"]==[kind]*n,"Incomplete or inconsistent independent repetitions")
    if selected:
        require(cid==info["selected"] and row["selected"] and row["previous_failure"]==kind,
                "Independent selected class or candidate mismatch")
    taskroot=base+"/tasks/"+target
    candidate=evidence.record(f"{taskroot}/candidates/{cid}.json")
    source=evidence.record(f"{taskroot}/observations/{case}/origin.json")
    origin=row["call_origin"]
    require(candidate["candidate_id"]==cid and candidate["target"]==solution and candidate["case_id"]==case
            and candidate["sha256"]==row["sha256"]==source["sha256"] and source["id"]==case
            and candidate["call_origin"]==origin==source["call_origin"],"Search provenance mismatch")
    call=origin["call_id"]
    require(type(call) is int and call>0,"Missing originating search call")
    meta_path=f"{taskroot}/agent/calls/{call:03d}/metadata.json"
    meta=evidence.record(meta_path)
    phase=meta.get("search_mode","general")
    require(meta["call_id"]==call and phase==origin.get("search_mode",phase) and meta["request_kind"]=="search",
            "Source physical call mismatch")
    rel=f"tasks/{target}/{solution}/{cid}"
    require(row["replay"]==rel,"Unexpected independent replay path")
    fresh=f"audit/{target}/{rel}"
    inp=evidence.data(fresh+"/input.in")
    require(digest(inp)==row["sha256"] and source["size"]==len(inp)
            and evidence.data(f"{taskroot}/observations/{case}/input.txt")==inp,"Fresh input mismatch")
    runs=[]
    answer=None
    answer_path=None
    for i in range(1,n+1):
        folder=f"{fresh}/{i}"
        env_path=folder+"/environment.json"
        require(evidence.record(env_path)["image_id"]==image,"Replay image mismatch")
        ref_path=folder+"/reference/run/execution.json"
        sub_path=folder+"/submission/run/execution.json"
        ref=evidence.record(ref_path)
        sub=evidence.record(sub_path)
        require(ref["status"]=="success" and ref.get("executed",True) and not ref.get("capture_incomplete")
                and not ref.get("stdout_truncated") and not ref.get("stderr_truncated"),"Reference capture contradicts audit")
        require(sub.get("executed",True) and not any(sub.get(k) for k in
                ("capture_incomplete","stdout_truncated","stderr_truncated","pids_limit_hits","work_space_exhausted")),
                "Incomplete submission capture contradicts audit")
        if kind=="wrong_answer":
            require(sub["status"]=="success" and not sub.get("signal"),"Fresh wrong-answer class mismatch")
        elif kind=="time_limit":
            require(sub["status"]==kind and sub["cpu_seconds"]>sub["cpu_limit_seconds"],"Fresh CPU limit mismatch")
        elif kind=="memory_limit":
            require(sub["status"]==kind and sub["oom_kills"]>0,"Fresh memory limit mismatch")
        else:
            require(language=="py" and sub["status"]=="runtime_error" and not sub.get("signal") and (sub.get("exit_code") or 0)>0,"Fresh exit code mismatch")
        stdout=folder+"/reference/run/stdout.txt"
        if stdout in evidence.index and ref.get("stdout_sha256"):
            data=evidence.data(stdout)
            require(digest(data)==ref["stdout_sha256"],"Fresh answer SHA256 mismatch")
            if answer is None and ref.get("stdout_truncated") is False:
                answer,answer_path=data,stdout
        runs.append({"repeat":i,"class":kind,"environment":env_path,"reference_execution":ref_path,
                     "submission_execution":sub_path,"submission_stdout":folder+"/submission/run/stdout.txt",
                     "reference_stdout_sha256":ref.get("stdout_sha256")})
    group="selected" if selected else "recovered"
    reason=("matched_selected" if selected else "reclassified_selected" if cid==info.get("selected")
            else "alternative_to_selected" if info.get("selected") else "no_local_final")
    name=f"{group}/{target}/{solution}"
    item={"task":target,"solution":solution,"candidate_id":cid,"case_id":case,"group":group,"selection_reason":reason,
          "local_selected":info.get("selected"),"local_status":info["local_status"],"local_claimed_class":row["previous_failure"],
          "independent_class":kind,"audit_result":f"audit/{target}/result.json","auditor_sha256":auditor,
          "source_call":call,"source_phase":phase,"focused_target":meta.get("focused_target"),
          "source_call_metadata":meta_path,"tool":origin.get("name"),"tool_call_id":origin.get("tool_call_id"),
          "fresh_input":fresh+"/input.in","input_file":name+".in","input_bytes":len(inp),"input_sha256":digest(inp),
          "repetition_count":n,"repetitions":runs}
    if answer is not None:
        item.update(answer_file=name+".ans",fresh_reference_answer=answer_path,answer_sha256=digest(answer),
                    answer_bytes=len(answer))
    return item,inp,answer


def export(logs,receipt_path,output):
    receipt=json.loads(receipt_path.read_bytes())
    require(receipt["bytes"]==logs.stat().st_size and receipt["sha256"]==file_sha(logs),"Full ZIP receipt mismatch")
    output.parent.mkdir(parents=True,exist_ok=True)
    manifest_path=output.with_name(output.name+".manifest.json")
    require(not output.exists() and not manifest_path.exists(),"Output already exists")
    with zipfile.ZipFile(logs) as archive, tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        evidence=Evidence(archive)
        measurement=evidence.record("measurement/manifest.json")
        require(receipt["run_id"]==measurement["run_id"],"Measurement identity mismatch")
        auditor=digest(evidence.data("offline/reliability.py")); semantics=digest(evidence.data("offline/semantics.py"))
        manifest={"run_id":measurement["run_id"],"code_sha":measurement["code_sha"],"image":measurement["image"],
                  "full_logs_sha256":receipt["sha256"],"auditor_sha256":auditor,"semantics_sha256":semantics,
                  "audits":{},"witnesses":[],"unavailable_tasks":[]}
        staged=Path(tmp)/"witnesses.zip"
        with zipfile.ZipFile(staged,"x",zipfile.ZIP_DEFLATED) as out:
            for t in ("1","2","3","4","5"):
                report_path=f"audit/{t}/result.json"
                if report_path not in evidence.index:
                    manifest["unavailable_tasks"].append({"task":t,"reason":"missing_audit"})
                    continue
                audit=evidence.record(report_path)
                if audit["status"]!="completed":
                    manifest["unavailable_tasks"].append({"task":t,"reason":"incomplete_audit"})
                    continue
                sid=audit["run_id"]
                require(re.fullmatch(r"[0-9a-f]{32}",sid) and sid==measurement["sessions"][t]["session_id"]
                        and audit["replay_image"]==measurement["image"] and not audit["historical"] and audit["model_calls"]==0
                        and audit["auditor_sha256"]==auditor and audit["semantics_sha256"]==semantics,
                        "Independent audit identity mismatch")
                base=f"measurement/out/{t}/{sid}"
                batch=evidence.data(base+"/result.json")
                require(digest(batch)==audit["run_result_sha256"] and json.loads(batch)["run_id"]==sid,
                        "Audit references a different search result")
                search=json.loads(batch)
                solutions=audit["tasks"][t]["solutions"]
                require(set(solutions)=={f"{t}-{i}" for i in range(1,6)},"Expected five audited solutions")
                seen=Counter()
                for sol,info in sorted(solutions.items()):
                    local=search["tasks"][t]["solutions"][sol]
                    require(info["selected"]==(local.get("candidate_id") if local["status"]=="verified" else None),
                            "Local final differs from the audited selection")
                    confirmed=[row for row in info["candidates"] if row["outcome"]=="confirmed"]
                    require(bool(confirmed)==info["confirmed_corpus"] and not(info["confirmed_selected"] and not confirmed),
                            "Audit row and pair counts disagree")
                    if not confirmed: continue
                    choices=[r for r in confirmed if r["id"]==info.get("selected")] if info["confirmed_selected"] else confirmed
                    require(len(choices)>0,"Selected witness absent from confirmed rows")
                    item,inp,answer=witness(evidence,t,sol,info,choices[0],base,measurement["image"],auditor,
                                             search["inventory"][t]["submissions"][sol]["language"])
                    out.writestr(item["input_file"],inp)
                    if answer is not None: out.writestr(item["answer_file"],answer)
                    manifest["witnesses"].append(item)
                    seen[item["group"]]+=1
                require(seen["selected"]==audit["confirmed_selected"] and sum(seen.values())==audit["confirmed_corpus"],
                        "Exported witness counts disagree with audit totals")
                manifest["audits"][t]={"session_id":sid,"audited_pairs":len(solutions),"selected":seen["selected"],
                                       "recovered":seen["recovered"],"confirmed_corpus":sum(seen.values())}
            require(manifest["audits"],"No completed independent audits are available")
            manifest["totals"]={k:sum(a[k] for a in manifest["audits"].values()) for k in
                                ("audited_pairs","selected","recovered","confirmed_corpus")}
            raw=(json.dumps(manifest,indent=2,ensure_ascii=False)+"\n").encode()
            out.writestr("manifest.json",raw)
        with zipfile.ZipFile(staged) as z:
            require(z.testzip() is None and z.read("manifest.json")==raw,"Witness ZIP integrity check failed")
        sidecar=Path(tmp)/"manifest.json";sidecar.write_bytes(raw)
        os.link(staged,output)
        os.link(sidecar,manifest_path)
    return {"archive":str(output),"manifest":str(manifest_path),"sha256":file_sha(output),**manifest["totals"]}


if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--logs",type=Path,required=True)
    p.add_argument("--receipt",type=Path)
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    print(json.dumps(export(a.logs,a.receipt or a.logs.with_name(a.logs.name+".sha256.json"),a.output)))
