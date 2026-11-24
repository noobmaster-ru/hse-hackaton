"""CodeHacker's C++ execution backend. The caller has no Docker access."""
import base64
import hashlib
import json
import os
import socket
import tempfile
import time
from pathlib import Path

class JudgeError(RuntimeError):
    pass

class CompileError(JudgeError):
    pass

TOKEN_CHECKER = """#include <fstream>
#include <string>
int main(int argc,char** argv){
    if(argc!=4) return 3;
    std::ifstream candidate(argv[2]),answer(argv[3]);
    if(!candidate || !answer) return 3;
    std::string got,want;
    while(answer>>want) if(!(candidate>>got) || got!=want) return 1;
    return (candidate>>got) ? 1 : 0;
}
"""

def call(op, files, **options):
    body={"op":op,"files":{k:base64.b64encode(v).decode() for k,v in files.items()},**options}
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(230)
        s.connect("/run/codehacker-exec.sock")
        s.sendall(json.dumps(body).encode())
        s.shutdown(socket.SHUT_WR)
        with s.makefile("rb") as response:
            data=json.load(response)
    if data["status"]=="INFRA":
        raise JudgeError(data.get("error") or data.get("err") or "container infrastructure")
    data["out"]=base64.b64decode(data["out"])
    return data

def compile_cpp(source, standard="c++17"):
    image=Path("/opt/codehacker/app/executor/image.id").read_text().strip()
    key=hashlib.sha256(json.dumps([image,standard,source]).encode()).hexdigest()
    path=Path("/var/lib/codehacker/bin")/key
    path.parent.mkdir(mode=0o700,exist_ok=True)
    if path.exists():
        return path.read_bytes()
    r=call("compile",{"source":source.encode()},std=standard)
    if r["status"]!="EXIT":
        raise JudgeError("compiler resource limit: "+r["status"])
    if r["code"]!=0:
        raise CompileError(r["err"])
    if not r["out"].startswith(b"\x7fELF"):
        raise JudgeError("compiler returned no executable")
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(r["out"])
    os.replace(f.name,path)
    return r["out"]

def run(program, input_text, args=(), extra=None, **limits):
    return call("run",{"program":program,"input":input_text.encode(),**(extra or {})},args=list(args),**limits)

def output(r):
    if r["status"]!="EXIT" or r["code"]!=0:
        raise JudgeError(f"tool execution: {r['status']} {r['code']} {r['err'][:240]}")
    return r["out"].decode("utf-8",errors="strict")

class Judge:
    def __init__(self,task, *, observe=None):
        self.task=task
        self.observe=observe
        std=task.get("standard","c++17")
        self.compile=lambda src:compile_cpp(src,std)
        self.reference=self.compile(task["reference"])
        self.validator=self.compile(task["validator"])
        self.checker=self.compile(task.get("checker") or TOKEN_CHECKER)
        self.limits={"timeout_ms":task["time_limit_ms"],"memory_mb":task["memory_limit_mb"] or 256}

    def execute(self, stage, *args, **options):
        started = time.monotonic()
        try:
            result = run(*args, **options)
        except (JudgeError, OSError, ValueError) as error:
            if self.observe is not None:
                self.observe(stage, "error", started=started, error_type=type(error).__name__)
            raise
        if self.observe is not None:
            self.observe(
                stage, result["status"], started=started, exit_code=result["code"],
                stdout=result["out"][:240].decode(errors="replace"),
                stderr=result["err"][:240],
            )
        return result

    def valid(self,text):
        r=self.execute("validator",self.validator,text,timeout_ms=5000)
        if r["status"]!="EXIT" or r["code"] not in (0,1,2,3):
            raise JudgeError("validator failure")
        # testlib validators use _fail (3) for constraint violations on inf.
        return r["code"]==0

    def accepts(self,text,actual,expected, *, stage="checker"):
        r=self.execute(stage,self.checker,text,("input","output","answer"),
              {"output":actual,"answer":expected},timeout_ms=5000)
        if r["status"]!="EXIT" or r["code"] not in (0,1,2,8):
            raise JudgeError(f"checker: {r['status']} {r['code']} {r['err'][:240]}")
        return r["code"]==0

    def check(self,program,text,official=None):
        valid=None
        ref_ok=None
        try:
            valid=self.valid(text)
            if not valid:
                return {"verdict":"INVALID","valid_input":False,"reference_ok":None}
            expected=output(self.execute("reference",self.reference,text,**self.limits)).encode()
            answer=expected if official is None else official.encode()
            ref_ok=self.accepts(text,expected,answer,stage="reference_checker")
            if not ref_ok:
                raise JudgeError("reference rejected")
            r=self.execute("submission",program,text,**self.limits)
            if r["status"]!="EXIT":
                verdict=r["status"]
            elif r["code"]!=0:
                verdict="RE"
            else:
                verdict="AC" if self.accepts(text,r["out"],answer) else "WA"
            return {"verdict":verdict,"valid_input":True,"reference_ok":True,
                    "actual_output":r["out"][:240].decode(errors="replace"),
                    "expected_output":expected[:240].decode(errors="replace")}
        except (JudgeError,OSError,ValueError) as exc:
            return {"verdict":"JUDGE_ERROR","valid_input":valid,"reference_ok":ref_ok,"detail":str(exc)[:300]}
