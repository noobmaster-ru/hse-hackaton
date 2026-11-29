"""Frozen paired HSE study on three allowlisted, bounded AtCoder math tasks."""
import argparse
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import random
import sqlite3
import sys
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "hse-agent-v3"
sys.path.insert(0, str(ROOT))
from harness import agent, batch, handoff, profile
from harness.dataset import Program, TaskSet
from harness.engine import ExperimentEngine
from harness.execution import perform, prepare, usable
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import configuration
from harness.runtime.limits import limit
from harness.runtime.openrouter import ProviderError
from harness.runtime.providers import HSE
from harness.runtime.sandbox import Docker
from harness.runtime.trace import Trace
from dataset_eval import evaluate, validate_small

TASKS = ("agc034_a", "abc156_c", "abc127_e")
BOUNDS = dict(agc034_a="N <= 20", abc156_c="N <= 100", abc127_e="N*M <= 16")
ARMS = ("direct_multi", "basic_agent", "full", "no_fewshot", "no_restart", "no_target")
INFORMATION = ("ru_translation", "black_box", "hidden_reference")
CAP = 4
MAX_CASES = 12
SECONDS = 150
MODEL = {"temperature": 0.3, "max_tokens": 1800}
IMAGE = "sha256:783bde5b9df7e95f807a7d29656685d15445f890e46b4fc4db10b555b7d66d44"


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def plan():
    rng = random.Random(20261129)
    rows = []
    for task in TASKS:
        arms = list(ARMS) + (list(INFORMATION) if task in TASKS[:2] else [])
        rng.shuffle(arms)
        rows.extend((task, arm) for arm in arms)
    return rows


def context_policy(task):
    return ("Study only mathematical wrong answers on valid small contest inputs. "
            "Use ordinary arithmetic or combinatorial reasoning. Experimental subdomain: "
            + BOUNDS[task] + ". Keep each input under 4096 bytes.")


def initial(arm, task):
    original = profile.PROMPT.read_text().strip()
    examples = profile.PROMPT.with_name("search-few-shots.md").read_text()
    paragraphs = original.split("\n\n")
    def make(context, state):
        guide = original
        if arm == "basic_agent":
            guide = "\n\n".join((paragraphs[0], "Use test_input or run_generator to test a legal input.", paragraphs[-1]))
        if arm not in {"no_fewshot", "basic_agent"}:
            guide += "\n\n" + examples
        return [{"role": "system", "content": guide + "\n\n" + context_policy(task)},
                {"role": "user", "content": json.dumps({**context, "state": state}, ensure_ascii=False)}]
    return make


def taskset(data, manifest, task, translations, arm):
    if task not in TASKS:
        raise ValueError("Task outside fixed study")
    row = next(r for r in manifest["pairs"] if r["task"] == task)
    source = {}
    for key, path in row["paths"].items():
        raw = (data / path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["sha256"][key]:
            raise ValueError("source hash mismatch")
        source[key] = raw
    text = source["statement"]
    if arm == "ru_translation":
        text = (translations / (task + ".txt")).read_bytes()
    limits = {k: limit(source["statement"].decode(), k) for k in ("cpu", "memory")}
    return TaskSet(task, text, Program(source["reference"], "cpp"),
                   {task + "-one": Program(source["submission"], "cpp")}, limits)


def study_config(arm):
    cfg = configuration(ROOT / "config.json", harness=True, llm="hse-coder-next")
    cfg["model"].update(**MODEL, retry_limit=0, timeout_seconds=35)
    cfg["sandbox"]["image"] = IMAGE
    cfg["restart"]["enabled"] = arm not in {"basic_agent", "no_restart"}
    cfg["target_search"].update(enabled=arm not in {"basic_agent", "no_restart", "no_target"},
                                max_calls=1, max_cases_per_task=1, task_seconds=1)
    return cfg


def parse_stdin(reply):
    try:
        item = json.loads(reply)
    except (TypeError, ValueError):
        return None
    if isinstance(item, dict) and set(item) == {"stdin"} and isinstance(item["stdin"], str):
        return item["stdin"]
    return None


class Ledger:
    """Charge before network I/O. One scheduler, crash-safe reservations and no retry."""
    def __init__(self, path):
        self.path = path

    def reserve(self, task, arm):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("begin immediate")
            db.execute("create table if not exists calls(task text, arm text, at real)")
            used, = db.execute("select count(*) from calls").fetchone()
            row_used, = db.execute("select count(*) from calls where task=? and arm=?", (task, arm)).fetchone()
            if used >= 99 or row_used >= CAP:
                raise RuntimeError("research call ceiling")
            db.execute("insert into calls values(?,?,?)", (task, arm, time.time()))


def make_engine(arm, task):
    class StudyEngine(ExperimentEngine):
        @property
        def context(self):
            ctx = super().context
            if arm == "black_box":
                ctx["submissions"]["variant-1"]["source"] = "[source withheld]"
            if arm == "hidden_reference":
                ctx["reference"]["source"] = "[source withheld]"
            return ctx

        def test_inputs(self, inputs, *, detailed=False):
            kept = []
            for value in inputs:
                if isinstance(value, str) and len(value.encode()) <= 4096 and validate_small(task, value.encode()):
                    kept.append(value)
                else:
                    n = self.counts["domain_rejections"] + 1
                    self.counts["domain_rejections"] = n
                    self.files.json(f"domain_rejected/{n:04}.json", {"stdin": value, "origin": self.call_origin})
            result = super().test_inputs(kept, detailed=detailed)
            if len(kept) < len(inputs):
                result["domain_rejections"] = len(inputs) - len(kept)
            return result
    return StudyEngine


def replay(programs, cfg, directory, proposals):
    """Use fresh reference and submission jails. Never execute outside the declared domain."""
    results = {}
    target, = programs.submissions
    files = Artifacts(directory)
    deadline = time.monotonic() + 180
    with ExitStack() as stack:
        boxes = {}
        for index, (key, data) in enumerate(proposals.items(), 1):
            if data is None:
                results[key] = "parse_error"
                continue
            if len(data) > 4096:
                results[key] = "unsupported"
                continue
            if not validate_small(programs.problem_id, data):
                results[key] = evaluate(programs.problem_id, data, b"", b"")
                continue
            observations = []
            for role, program in (("reference", programs.reference), ("submission", programs.submissions[target])):
                if role not in boxes:
                    box = stack.enter_context(Docker(cfg["sandbox"], programs.limits, deadline))
                    boxes[role] = box
                    files.json(f"build/{role}/environment.json", box.metadata)
                    prepare(box, role, program, files, Path("build") / role)
                obs = perform(boxes[role], "run", role, program, data, files, Path(str(index)) / role)
                observations.append(obs)
            ref, sub = observations
            if ref.status == sub.status == "success" and usable(ref) and usable(sub):
                results[key] = evaluate(programs.problem_id, data, ref.stdout, sub.stdout)
            else:
                results[key] = "execution_unconfirmed"
            files.bytes(f"{index}/stdin", data)
    return results


def run_arm(args, task, arm):
    out = args.out / task / arm
    out.mkdir(parents=True, exist_ok=False)
    cfg = study_config(arm)
    manifest = json.loads(args.manifest.read_text())
    programs = taskset(args.data, manifest, task, args.translations, arm)
    cfg_record = dict(config=cfg, ceiling=CAP, seconds=SECONDS, max_cases=MAX_CASES,
                      scope=BOUNDS[task], route="hse-coder-next", task=task, arm=arm)
    write(out / "effective.json", cfg_record)
    ledger = Ledger(args.out / "ledger.sqlite")
    old_complete = HSE.complete
    calls = []
    hidden = (programs.reference.source if arm == "hidden_reference" else
              next(iter(programs.submissions.values())).source if arm == "black_box" else None)
    def complete(provider, payload):
        # Inspect the full outgoing wire, including nested JSON tool and user text.
        wire = json.dumps(payload, ensure_ascii=False)
        if hidden and any(len(s.strip()) > 30 and s.strip() in wire for s in hidden.decode().splitlines()):
            raise ValueError("withheld source line in outgoing request")
        ledger.reserve(task, arm)
        folder = out / "wire" / f"{len(calls)+1:03}"
        write(folder / "request.json", payload)
        item = {"request_at": time.time()}
        calls.append(item)
        try:
            result = old_complete(provider, payload)
            item.update(http=result.http_status, usage=result.usage)
            write(folder / "response.json", result.envelope)
            return result
        except ProviderError as exc:
            item.update(http=exc.http_status)
            write(folder / "error.json", {"response": exc.response, "http": exc.http_status})
            raise
        finally:
            item["finished_at"] = time.time()
            write(out / "requests.json", calls)
    proposals = {}
    chosen = None
    started = time.time()
    with patch.object(HSE, "complete", complete):
        if arm == "direct_multi":
            ctx = {"statement": programs.statement.decode(), "reference": programs.reference.source.decode(),
                   "submission": next(iter(programs.submissions.values())).source.decode()}
            payload = dict(model=HSE.model, **MODEL, messages=[
                {"role": "system", "content": context_policy(task) +
                 ' Return one complete stdin as a JSON object {"stdin":"..."}. No prose or tools.'},
                {"role":"user","content":json.dumps(ctx,ensure_ascii=False)}])
            stop = "call_cap"
            for i in range(CAP):
                if time.time() - started >= SECONDS:
                    stop = "wall_budget"
                    break
                if i:
                    time.sleep(2)
                key = str(i + 1)
                try:
                    raw = HSE({"timeout_seconds":min(35,max(1,SECONDS-(time.time()-started)))}).complete(payload)
                except ProviderError:
                    stop = "provider_error"
                    break
                value = parse_stdin(raw.text)
                proposals[key] = value.encode() if value is not None else None
                if chosen is None and value is not None:
                    chosen = key
            local = None
            agent_stats = {}
        else:
            files = Artifacts(out / "search")
            files.root.mkdir()
            trace = Trace(task + "-" + arm, files.root, cfg)
            args_search = argparse.Namespace(task_seconds=SECONDS,max_cases_per_task=MAX_CASES,target_allowance=1)
            make = initial(arm, task)
            with patch.object(batch,"ExperimentEngine",make_engine(arm,task)), patch.object(agent,"initial_messages",make), patch.object(handoff,"initial_messages",make):
                report = batch.search(programs,cfg,files,trace,CAP,args_search)
            write(out / "search.json", report)
            stop = report["stop_reason"]
            local = bool(report["locally_verified_pairs"])
            agent_stats = report["agent"]
            for path in sorted(files.root.glob("observations/*/input.txt")):
                proposals[path.parent.name] = path.read_bytes()
            for path in sorted(files.root.glob("domain_rejected/*.json")):
                value = json.loads(path.read_bytes())["stdin"]
                proposals["rejected-"+path.stem] = value.encode() if isinstance(value,str) else None
            row, = report["solutions"].values()
            if local:
                value = (files.root / row["artifact"]).read_bytes()
                chosen = next(key for key, v in proposals.items() if v == value)
    search_seconds = time.time()-started
    outcomes = replay(programs, cfg, out / "replay", proposals)
    write(out / "result.json", dict(task=task,arm=arm,chosen=chosen,outcomes=outcomes,local=local,stop=stop,
          started_at=started,seconds=search_seconds,calls=calls,agent=agent_stats))
    print(task,arm,stop,len(calls),chosen,outcomes.get(chosen),flush=True)


def arguments():
    p=argparse.ArgumentParser()
    for name in ("data","manifest","translations","out"):
        p.add_argument("--"+name,type=Path,required=True)
    return p.parse_args()


if __name__ == "__main__":
    os.umask(0o077)
    args=arguments()
    for task, arm in plan():
        folder = args.out / task / arm
        if not folder.exists():
            try:
                run_arm(args, task, arm)
            except Exception:
                write(folder / "failure.json", {"traceback": traceback.format_exc()})
                print(task, arm, "infrastructure_error", flush=True)
        # No additional requests on a provider/quota incident.
        if any(json.loads(p.read_text()).get("http") in (401,403,429) for p in args.out.glob("*/*/wire/*/error.json")):
            break
