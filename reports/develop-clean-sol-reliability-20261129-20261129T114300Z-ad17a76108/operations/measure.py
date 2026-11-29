#!/usr/bin/env python3
"""One-shot Linux launcher. Run this file in the foreground under tmux or nohup."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import tarfile
import time
import uuid
import zipfile

ARCHIVE = "308ddaa221bc36500466c684b2777c13d9c2fda9ac0b0ec286eb90b6b04f3922"
IMAGE = "sha256:f2c7b276839cfcd9d6086706d3b84b4d0dba09fc0b0fcac5defb54e800e152fd"
TAG = "hse-agent-v3:official-3.12.3-v2"
ORDER = ("5", "1", "2", "3", "4")
GIB = 1024 ** 3


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(path):
    with path.open("rb") as source:
        digest=hashlib.sha256()
        while block:=source.read(1024*1024): digest.update(block)
        return digest.hexdigest()


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def read(path):
    return json.loads(path.read_bytes())


def log(folder, kind, **fields):
    with (folder / "events.jsonl").open("a") as handle:
        handle.write(json.dumps({"utc": utc(), "event": kind, **fields}) + "\n")


def check_inputs(root, code_sha, tar_sha, floor):
    if not re.fullmatch("[a-f0-9]{40}", code_sha) or not re.fullmatch("[a-f0-9]{64}", tar_sha):
        raise ValueError("Expected full code and transfer hashes")
    if sha(root / "problems.zip") != ARCHIVE or sha(root / "code.tar") != tar_sha:
        raise ValueError("Staged archive or code transfer hash mismatch")
    with (root / "code.tar").open("rb") as code:
        embedded = subprocess.check_output(["git", "get-tar-commit-id"], stdin=code, text=True).strip()
    if embedded != code_sha:
        raise ValueError("git archive embedded commit mismatch")
    actual = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}",TAG],text=True).strip()
    if actual != IMAGE:
        raise ValueError("Expected frozen official image tag/ID pair")
    with socket.create_connection(("127.0.0.1",18443),timeout=4):
        pass
    disk = shutil.disk_usage(root)
    if disk.free < floor:
        raise ValueError("Insufficient free space at launch")
    return {"code_sha":code_sha,"code_tar_sha256":tar_sha,"dataset_sha256":ARCHIVE,
            "image":IMAGE,"image_tag":TAG,"platform":platform.platform(),"python":platform.python_version(),
            "cpu_count":os.cpu_count(),"disk_free_bytes_at_start":disk.free,
            "docker":subprocess.check_output(["docker","version","--format","{{.Server.Version}}"],text=True).strip(),
            "cgroup_controllers":Path("/sys/fs/cgroup/cgroup.controllers").read_text().split()}


def unpack(root, folder):
    # Archive is pinned by hash; reject links and unexpected object types as well.
    with tarfile.open(root / "code.tar","r:") as code:
        for m in code:
            parts = Path(m.name).parts
            if not parts or parts[0] != "hse-agent-v3" or ".." in parts or not (m.isfile() or m.isdir()):
                raise ValueError("Unexpected entry in measured code archive")
            target=folder/"code"/m.name
            if m.isdir(): target.mkdir(parents=True,exist_ok=True)
            else:
                target.parent.mkdir(parents=True,exist_ok=True)
                with code.extractfile(m) as src, target.open("xb") as dest: shutil.copyfileobj(src,dest)
                target.chmod(0o700 if m.mode & 0o111 else 0o600)
    with zipfile.ZipFile(root / "problems.zip") as archive:
        for name in archive.namelist():
            if not re.fullmatch(r"([1-5])/(statement\.md|[1-5]-(?:correct|[1-5])\.(?:py|cpp))",name):
                raise ValueError("Unexpected benchmark dataset layout")
            archive.extract(name,folder / "dataset")


def command(folder, task):
    return [str(folder / "code/hse-agent-v3/run-harness.sh"),
            "--dataset",str(folder / "dataset"),"--tasks",task,"--llm","openrouter-coder-next",
            "--config",str(folder / "run-config.json"),"--max-calls","120","--max-cases-per-task","2500",
            "--task-seconds","3600","--runs-dir",str(folder / "out" / task)]


def snapshot(folder, records):
    result = {}
    for task, row in records.items():
        batches = list((folder / "out" / task).glob("*/result.json"))
        view = dict(row)
        if batches:
            if len(batches) != 1:
                raise ValueError("Multiple sessions for a single task")
            batch = read(batches[0])
            directory = batches[0].parent / "tasks" / task
            callroot = directory / "agent/calls"
            calls = sorted(callroot.glob("*/metadata.json"))
            last = read(calls[-1]) if calls else {}
            view.update(session_id=batch["run_id"], calls=len(calls), last_kind=last.get("request_kind"),
                        last_mode=last.get("search_mode"), focused_target=last.get("focused_target"),
                        cases=len(list((directory/"observations").glob("case-*"))))
            taskresult = batch["tasks"][task]
            view.update(stop_reason=taskresult.get("stop_reason"), task_status=taskresult["status"],
                        verified=sum(v["status"]=="verified" for v in taskresult["solutions"].values()))
        result[task]=view
    data={"utc":utc(),"free_bytes":shutil.disk_usage(folder).free, "load_average":os.getloadavg(),"tasks":result}
    write(folder / "status.json",data)
    with (folder/"status.jsonl").open("a") as out:
        out.write(json.dumps(data) + "\n")
    return data


def run(root, code_sha, tar_sha, floor):
    env = check_inputs(root, code_sha, tar_sha, floor)
    folder = root / "measurement"
    # Exclusive durable claim precedes every billable operation. A crashed
    # controller keeps its claim and is never replayed by this program.
    folder.mkdir(mode=0o700)
    (folder/"logs").mkdir()
    rid = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")+"-"+uuid.uuid4().hex[:10]
    records={task:{"state":"queued"} for task in ORDER}
    active={}
    interrupted=[]
    def stop(sig, frame):
        interrupted.append(signal.Signals(sig).name)
    for sig in (signal.SIGINT, signal.SIGTERM): signal.signal(sig,stop)
    manifest={**env,"run_id":rid,"started_at":utc(),"order":ORDER,"max_parallel":3,
              "free_disk_floor_bytes":floor,"commands":{t:command(folder,t) for t in ORDER},
              "launcher_sha256":sha(Path(__file__)),"status":"initializing"}
    write(folder/"manifest.json",manifest)
    waiting=list(ORDER)
    stop_reason=None
    try:
        unpack(root,folder)
        project=folder/"code/hse-agent-v3"
        profile=project/"profiles/high-budget.json"
        override=read(profile)
        override["sandbox"]={**override.get("sandbox",{}),"image":IMAGE}
        write(folder/"run-config.json",override)
        manifest.update(profile_sha256=sha(profile),override_sha256=sha(folder/"run-config.json"),status="running")
        write(folder/"manifest.json",manifest)
        log(folder,"started",run_id=rid)
        next_status=0
        stop_start=None
        while waiting or active:
            for task, proc in list(active.items()):
                code=proc.poll()
                if code is None: continue
                records[task].update(state="finished",exit_code=code,finished_at=utc())
                del active[task]
                batch=list((folder/"out"/task).glob("*/result.json"))
                if batch:
                    ledger=read(batch[0])
                    result=ledger["tasks"][task]
                    records[task]["batch_status"]=ledger["status"]
                    records[task]["session_id"]=ledger["run_id"]
                    records[task]["finalized"]=bool(ledger.get("finished_at") and len(result["solutions"])==5)
                    config=batch[0].with_name("config.json")
                    if config.exists(): records[task]["effective_config_sha256"]=sha(config)
                    records[task]["stop_reason"]=result.get("stop_reason")
                    records[task]["task_status"]=result["status"]
                    if result.get("stop_reason")=="insufficient_quota": stop_reason="insufficient_quota"
                log(folder,"session_finished",task=task,**records[task])
            if interrupted: stop_reason=interrupted[0]
            if shutil.disk_usage(root).free < floor: stop_reason="disk_space_reserve"
            if stop_reason:
                if stop_start is None:
                    stop_start=time.monotonic()
                    for task in waiting: records[task].update(state="unstarted",reason=stop_reason)
                    waiting.clear()
                    for proc in active.values(): proc.send_signal(signal.SIGINT)
                    log(folder,"stopping",reason=stop_reason)
                elif time.monotonic()-stop_start>90:
                    for proc in active.values(): proc.kill()
            while waiting and len(active)<3:
                task=waiting.pop(0)
                with (folder/"logs"/f"task-{task}.log").open("xb") as out:
                    proc=subprocess.Popen(command(folder,task),cwd=project,stdout=out,stderr=subprocess.STDOUT,
                                          stdin=subprocess.DEVNULL,start_new_session=True)
                records[task].update(state="running",pid=proc.pid,started_at=utc())
                active[task]=proc
                log(folder,"session_started",task=task,pid=proc.pid)
            if time.monotonic()>=next_status or not active:
                snapshot(folder,records)
                next_status=time.monotonic()+30
            if active: time.sleep(1)
    except BaseException as exc:
        stop_reason=type(exc).__name__
        for proc in active.values():
            if proc.poll() is None: proc.send_signal(signal.SIGINT)
        for proc in active.values():
            try: proc.wait(timeout=90)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        raise
    finally:
        total=sum(bool(row.get("finalized")) for row in records.values())
        manifest.update(status="finished" if total==5 and not stop_reason else "partial",
                        finished_at=utc(), stop_reason=stop_reason, sessions=records)
        write(folder/"manifest.json",manifest)
        log(folder,"finished",status=manifest["status"],reason=stop_reason)
    return 0 if manifest["status"]=="finished" else 1


if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=("launch","preflight","status"))
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--code-sha")
    p.add_argument("--tar-sha256")
    p.add_argument("--reserve-gib",type=int,default=4)
    args=p.parse_args()
    root=args.root.resolve()
    if args.action=="status":
        for name in ("manifest.json","status.json"):
            f=root/"measurement"/name
            if f.is_file(): print(f.read_text())
    else:
        if not args.code_sha or not args.tar_sha256 or args.reserve_gib<=0: p.error("Provide hashes and a positive disk reserve")
        if args.action=="preflight": print(json.dumps(check_inputs(root,args.code_sha,args.tar_sha256,args.reserve_gib*GIB)))
        else: raise SystemExit(run(root,args.code_sha,args.tar_sha256,args.reserve_gib*GIB))
