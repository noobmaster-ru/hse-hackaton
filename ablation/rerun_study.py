"""Measured sessions for a pinned, full-domain mathematical TrickyBugs cohort."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing, contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import sqlite3
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch

from study import (Artifacts, ExperimentEngine, HSE, IMAGE, Program, ProviderError, ROOT,
                   TaskSet, Trace, agent, batch, configuration, handoff, limit, parse_stdin,
                   profile, write)
from harness.runtime.requests import rate_limit_delay, retry_delay
from harness.target_search import TargetSearch
from harness.execution import prepare, perform, usable
from harness.runtime.sandbox import Docker
from rerun_dataset import admissible

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / "rerun_plan.json").read_bytes())
MANIFEST = json.loads((HERE / "rerun_sample.json").read_bytes())
ROWS = {row["task"]: row for row in MANIFEST["pairs"]}
CALLS, CASES, SECONDS = PLAN["calls"], PLAN["cases"], PLAN["seconds"]
DIRECT = """Find one valid contest input on which the submission prints a mathematically incorrect answer and the reference prints a correct answer. Check your reasoning against the statement. A public example on which they agree does not meet the goal. Return exactly one JSON object with one string field "stdin", containing the complete input. Do not add commentary."""


def load_programs(root, task, translations, arm):
    row = ROWS[task]
    raw = {key: (root / path).read_bytes() for key, path in row["paths"].items()}
    if {k: hashlib.sha256(v).hexdigest() for k, v in raw.items()} != row["sha256"]:
        raise ValueError("Frozen source mismatch")
    statement = raw["statement"]
    if arm == "ru_translation":
        statement = (translations / (task + ".txt")).read_bytes()
        if hashlib.sha256(statement).hexdigest() != PLAN["translations"][task]:
            raise ValueError("Frozen translation mismatch")
    limits = {k: limit(raw["statement"].decode(), k) for k in ("cpu", "memory")}
    return TaskSet(task, statement, Program(raw["reference"], "cpp"),
                   {task+"-one": Program(raw["submission"], "cpp")}, limits)


def config(arm):
    cfg = configuration(ROOT / "config.json", harness=True, llm="hse-coder-next")
    cfg["sandbox"]["image"] = IMAGE
    cfg["model"].update(max_tokens=8192, temperature=0.3)
    cfg["restart"].update(enabled=arm not in ("basic_agent", "no_restart"), max_context_bytes=524288)
    cfg["target_search"].update(enabled=arm not in ("basic_agent", "no_target", "no_restart"),
                                max_calls=CALLS, max_cases_per_task=CASES, task_seconds=SECONDS)
    return cfg


def messages_for(arm):
    if arm not in ("basic_agent", "no_fewshot"):
        return profile.initial_messages
    def make(ctx, state):
        messages = profile.initial_messages(ctx, state)
        guide = profile.PROMPT.read_text().strip()
        if arm == "basic_agent":
            paragraphs = guide.split("\n\n")
            guide = "\n\n".join((paragraphs[0], "Use test_input or run_generator for a legal trial.", paragraphs[-1]))
        messages[0]["content"] = guide
        return messages
    return make


def parse_direct(content):
    if isinstance(content, str):
        stripped = content.strip()
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[0].strip() in ("```", "```json") and lines[-1].strip() == "```":
            content = "\n".join(lines[1:-1])
    return parse_stdin(content)


def reserve(db_path, task, arm):
    with closing(sqlite3.connect(db_path, timeout=30)) as db, db:
        db.execute("begin immediate")
        db.execute("create table if not exists calls(task text, arm text, at real)")
        total, n = db.execute("select count(*), coalesce(sum(task=? and arm=?),0) from calls", (task,arm)).fetchone()
        if total >= PLAN["model_budget"]-PLAN["pilot_calls"] or n >= CALLS:
            raise RuntimeError("Physical budget exhausted")
        db.execute("insert into calls values(?,?,?)", (task,arm,time.time()))
        return n+1


@contextmanager
def slot(out):
    """Limit shared model concurrency while other workers execute Docker trials."""
    while True:
        for i in range(PLAN["model_concurrency"]):
            file = (out / f"provider-{i}.lock").open("a")
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                file.close()
                continue
            try:
                yield
            finally:
                file.close()
            return
        time.sleep(0.1)


def enforce_target_budget(target, used_calls, used_cases, seconds_left):
    target.config.update(max_calls=max(0,CALLS-used_calls), max_cases_per_task=max(0,CASES-used_cases),
                         task_seconds=max(0,seconds_left))
    return all(target.config[k] > 0 for k in ("max_calls","max_cases_per_task","task_seconds"))


class DirectJudge:
    def __init__(self, stack, cfg, programs, task, folder, deadline):
        self.stack, self.cfg, self.programs = stack, cfg, programs
        self.task, self.files, self.deadline = task, Artifacts(folder), deadline
        self.boxes = {}

    def differs(self, stdin, index):
        if not isinstance(stdin, str):
            return "parse_error", 0
        raw = stdin.encode()
        if len(raw) > self.cfg["sandbox"]["max_input_bytes"] or not admissible(self.task, raw):
            return "invalid_input", 0
        outputs = []
        for role, prog in (("reference", self.programs.reference),
                           ("submission", next(iter(self.programs.submissions.values())))):
            if role not in self.boxes:
                box = self.stack.enter_context(Docker(self.cfg["sandbox"], self.programs.limits, self.deadline))
                prepare(box, role, prog, self.files, Path("build")/role)
                self.boxes[role] = box
            obs = perform(self.boxes[role], "run", role, prog, raw, self.files, Path(str(index))/role)
            if obs.status != "success" or not usable(obs):
                return "non_wa_unconfirmed", len(outputs)+1
            outputs.append(obs.stdout.split())
        return ("token_mismatch" if outputs[0] != outputs[1] else "semantic_match"), 2


def run_job(opts, task, arm, cap):
    out, data, translations, cutoff = opts
    folder = out / task / arm
    folder.mkdir(parents=True,exist_ok=True)
    previous = json.loads((folder/"run.json").read_bytes()) if (folder/"run.json").is_file() else {}
    if previous and (arm != "direct_multi" or previous.get("local_pick") or previous.get("physical",0) >= cap):
        return
    if (out/"provider-stop.json").exists() or time.time() >= cutoff:
        return
    cfg = config(arm)
    programs = load_programs(data, task, translations, arm)
    start = time.time()
    prior_seconds = previous.get("search_seconds",0)
    available = min(SECONDS-prior_seconds,cutoff-start)
    deadline = time.monotonic()+max(0,available)
    if available < 1:
        return
    write(folder/"effective.json", dict(config=cfg, ceiling=CALLS, max_cases=CASES, seconds=SECONDS,
                                       task=task, arm=arm, stock_sha=PLAN["stock_sha"]))
    seen = len(list((folder/"wire").glob("*/request.json")))
    chosen = previous.get("chosen")
    local_pick = previous.get("local_pick")
    initial_physical = seen
    original = HSE.complete
    def send(provider,payload):
        nonlocal seen
        with slot(out):
            if (out/"provider-stop.json").exists() or time.monotonic() >= deadline:
                raise RuntimeError("Shared endpoint stop or deadline")
            index = reserve(out/"ledger.sqlite",task,arm)
            seen = index
            dest = folder/"wire"/f"{index:03}"
            write(dest/"request.json",payload)
            meta = dict(start=time.time(),http=None,usage=None,finish_reason=None)
            try:
                reply = original(provider,payload)
                meta.update(http=reply.http_status,usage=reply.usage,finish_reason=reply.finish_reason)
                write(dest/"response.json",reply.envelope)
                return reply
            except ProviderError as exc:
                meta.update(http=exc.http_status,error=agent.provider_failure(exc))
                write(dest/"response.json",{"error_detail":exc.response})
                if exc.http_status in (401,403) or meta["error"]=="insufficient_quota":
                    write(out/"provider-stop.json",dict(task=task,arm=arm,index=index,error=meta["error"]))
                raise
            finally:
                meta["end"]=time.time()
                write(dest/"meta.json",meta)
    try:
        with patch.object(HSE,"complete",send), ExitStack() as stack:
            if arm == "direct_multi":
                payload = dict(model=HSE.model,temperature=.3,max_tokens=8192,messages=[
                    {"role":"system","content":DIRECT},{"role":"user","content":json.dumps({
                        "statement":programs.statement.decode(),"reference":programs.reference.source.decode(),
                        "submission":next(iter(programs.submissions.values())).source.decode()},ensure_ascii=False)}])
                judge = DirectJudge(stack,cfg,programs,task,folder/"local"/f"tranche-{cap}",deadline)
                while seen < cap and time.monotonic() < deadline and not (out/"provider-stop.json").exists():
                    if seen:
                        time.sleep(min(2,max(0,deadline-time.monotonic())))
                    number=seen+1
                    value=None
                    try:
                        reply=HSE({"timeout_seconds":max(1,min(120,deadline-time.monotonic()))}).complete(payload)
                        value=parse_direct(reply.text)
                    except ProviderError as exc:
                        if exc.http_status==429:
                            delay=max(retry_delay(exc.retry_after),rate_limit_delay(0,exc.rate_limit_reset_ms))
                            time.sleep(min(delay,max(0,deadline-time.monotonic())))
                    status, executions = judge.differs(value,number)
                    write(folder/"proposals"/f"{number:03}.json",dict(stdin=value,local_status=status,
                          local_executions=executions,local_completed_at=time.time()))
                    if status=="token_mismatch":
                        chosen=local_pick=str(number)
                        break
                    if chosen is None and value is not None:
                        chosen=str(number)
                stop = "local_disagreement" if local_pick else ("direct_tranche" if seen < CALLS else "llm_call_budget")
                if not local_pick and time.monotonic() >= deadline:
                    stop="wall_budget"
            else:
                files=Artifacts(folder/"search")
                files.root.mkdir(exist_ok=False)
                trace=Trace(out.name+"-"+task+"-"+arm, files.root,cfg)
                instances=[]
                class StudyEngine(ExperimentEngine):
                    def __enter__(self):
                        instances.append(self)
                        return super().__enter__()
                    @property
                    def context(self):
                        ctx=super().context
                        if arm=="black_box":
                            ctx["submissions"]["variant-1"]["source"]="[withheld]"
                        elif arm=="hidden_reference":
                            ctx["reference"]["source"]="[withheld]"
                        return ctx
                    def test_inputs(self, inputs, *, detailed=False):
                        kept=[]
                        for value in inputs:
                            raw=value.encode("utf-8") if isinstance(value,str) else b""
                            if len(raw)<=cfg["sandbox"]["max_input_bytes"] and admissible(task,raw):
                                kept.append(value)
                            else:
                                self.counts["inadmissible"]+=1
                                i=self.counts["inadmissible"]
                                self.files.json(f"inadmissible/{i:05}.json",dict(stdin=value,origin=self.call_origin))
                        result=super().test_inputs(kept,detailed=detailed)
                        if len(inputs)>len(kept):
                            result["inadmissible_inputs"]=len(inputs)-len(kept)
                        return result
                stock_eligible=TargetSearch.eligible
                def eligible(target,*args):
                    if not stock_eligible(target,*args):
                        return False
                    return enforce_target_budget(target, seen,len(instances[0].cases),deadline-time.monotonic())
                make=messages_for(arm)
                args=SimpleNamespace(task_seconds=available,max_cases_per_task=CASES,target_allowance=CALLS)
                with patch.object(batch,"ExperimentEngine",StudyEngine), patch.object(agent,"initial_messages",make), \
                     patch.object(handoff,"initial_messages",make), patch.object(TargetSearch,"eligible",eligible):
                    report=batch.search(programs,cfg,files,trace,CALLS,args)
                write(folder/"search.json",report)
                trace.finish(report["status"])
                selected,=report["solutions"].values()
                chosen=selected.get("case_id")
                stop=report["stop_reason"]
        status="finished"
    except Exception:
        write(folder/"failure.json",dict(traceback=traceback.format_exc()))
        stop="infrastructure_error"
        status="interrupted"
    finish=time.time()
    write(folder/"run.json",dict(task=task,arm=arm,status=status,chosen=chosen,stop=stop,
          started_at=previous.get("started_at",start),finished_at=finish,search_seconds=prior_seconds+finish-start,
          physical=seen,tranche=cap,local_pick=local_pick,
          tranches=previous.get("tranches",[])+[dict(start=start,end=finish,cap=cap,
              physical_before=initial_physical,physical_after=seen)]))
    print(task,arm,seen,stop,flush=True)


def launch(data,translations,out,end):
    out.mkdir(parents=True,exist_ok=True)
    opts=(out,data,translations,end)
    for stage in PLAN["schedule"]:
        if time.time()>=end or (out/"provider-stop.json").exists():
            break
        with ProcessPoolExecutor(PLAN["workers"]) as executor:
            futures=[executor.submit(run_job,opts,t,a,n) for t,a,n in stage]
            for future in as_completed(futures):
                future.result()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for k in ("data","translations","out"):
        p.add_argument("--"+k,type=Path,required=True)
    p.add_argument("--end",type=float,required=True,help="absolute UNIX timestamp for search cutoff")
    args=p.parse_args()
    os.umask(0o077)
    launch(args.data,args.translations,args.out,args.end)
