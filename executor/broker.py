"""One socket-activated worker. Docker parameters are controlled by the administrator."""
import base64
import json
import os
import re
import selectors
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

MIB = 1024 * 1024
MARKER = b"CODEHACKER_READY\n"
DOCKER = "/usr/bin/docker"

def docker(*args, timeout=35):
    return subprocess.run([DOCKER,*args], capture_output=True, timeout=timeout, check=True)

def perform(job):
    compile_job = job["op"] == "compile"
    if job["op"] not in ("compile","run"):
        raise ValueError("operation")
    standards = {prefix+v for prefix in ("c++","gnu++") for v in ("11","14","17","20","23")}
    if compile_job and job.get("std","") not in standards:
        raise ValueError("standard")
    allowed = {"source"} if compile_job else {"input","program","output","answer"}
    required = {"source"} if compile_job else {"input","program"}
    if not required <= job["files"].keys() <= allowed:
        raise ValueError("files")
    for v in job["files"].values():
        base64.b64decode(v, validate=True)
    args = job.get("args",[])
    if not isinstance(args,list) or len(args)>64 or any(not isinstance(a,str) or len(a)>256 or "\0" in a for a in args):
        raise ValueError("arguments")
    timeout = 150 if compile_job else int(job.get("timeout_ms",2000))/1000
    memory = 1024 if compile_job else int(job.get("memory_mb",256))
    if not 0.05 <= timeout <= (150 if compile_job else 35) or not 32 <= memory <= 1536:
        raise ValueError("resource limits")
    cap = 12*MIB if compile_job else min(8*MIB,max(1024,int(job.get("output_limit",MIB))))
    image = Path("/opt/codehacker/app/executor/image.id").read_text().strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}",image):
        raise ValueError("image digest")
    name = "codehacker-"+uuid.uuid4().hex
    out, err = bytearray(), bytearray()
    status = "EXIT"
    proc = None
    try:
        docker("create","-i","--name",name,"--pull=never","--runtime=runsc","--network=none",
               "--read-only","--user=65534:65534","--cap-drop=ALL","--security-opt=no-new-privileges",
               "--tmpfs","/work:rw,exec,nosuid,nodev,size=96m,mode=700,uid=65534,gid=65534",
               "--tmpfs","/tmp:rw,noexec,nosuid,nodev,size=96m,mode=1777",
               "--cpus=1","--memory="+str(memory)+"m","--memory-swap="+str(memory)+"m",
               "--pids-limit=48","--ulimit","nproc=48:48","--ulimit","nofile=128:128","--ulimit","core=0:0",
               "--log-driver=none",image)
        with tempfile.TemporaryFile() as payload, selectors.DefaultSelector() as sel:
            payload.write(json.dumps(job).encode()); payload.seek(0)
            proc = subprocess.Popen([DOCKER,"start","-ai",name],stdin=payload,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            for pipe, buf in ((proc.stdout,out),(proc.stderr,err)):
                sel.register(pipe,selectors.EVENT_READ,buf)
            ready = compile_job
            deadline = time.monotonic() + (timeout if ready else 25)
            while sel.get_map():
                left = deadline-time.monotonic()
                if left <= 0:
                    status = "TLE" if ready else "INFRA"
                    break
                for event,_ in sel.select(left):
                    chunk=os.read(event.fd,65536)
                    if not chunk:
                        sel.unregister(event.fd)
                        continue
                    event.data.extend(chunk)
                    if not ready and err.startswith(MARKER):
                        ready=True
                        deadline=time.monotonic()+timeout
                    if len(out)+len(err)>cap+len(MARKER):
                        status="OLE" if ready else "INFRA"
                        break
                if status!="EXIT":
                    break
            if status=="EXIT":
                proc.wait(timeout=10)
                state=json.loads(docker("inspect","--format","{{json .State}}",name).stdout)
                code=state["ExitCode"]
                if state["Error"] or state["Status"]!="exited" or not ready:
                    status="INFRA"
                elif state["OOMKilled"]:
                    status="MLE"
                elif code==137:
                    status="INFRA"
                    err.extend(b"unattributed SIGKILL")
            else:
                code=None
        if err.startswith(MARKER):
            del err[:len(MARKER)]
        return {"status":status,"code":code,"out":base64.b64encode(bytes(out[:cap])).decode(),
                "err":bytes(err[:1024]).decode(errors="replace")}
    finally:
        # Release attach before removal; a full output pipe can otherwise stall the daemon.
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.stderr.close()
            proc.wait(timeout=5)
        docker("rm","-f",name)

def main():
    if os.getuid()==0:
        raise RuntimeError("rootless executor account required")
    os.environ["DOCKER_HOST"]=f"unix:///run/user/{os.getuid()}/docker.sock"
    try:
        raw=sys.stdin.buffer.read(48*MIB+1)
        if len(raw)>48*MIB:
            raise ValueError("request too large")
        response=perform(json.loads(raw))
    except Exception as exc:
        response={"status":"INFRA","error":type(exc).__name__}
        if isinstance(exc,subprocess.CalledProcessError):
            response["error"]=exc.stderr[:512].decode(errors="replace")
    sys.stdout.write(json.dumps(response))

if __name__=="__main__":
    main()
