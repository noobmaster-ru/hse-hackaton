"""Audit the frozen mathematical cohort on a dedicated Linux worker, outside search."""
import argparse
from collections import Counter
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "hse-agent-v3"))
from harness.dataset import Program
from harness.execution import perform, prepare, usable
from harness.generated import decode_generator, HelperError
from harness.runtime.artifacts import Artifacts
from harness.runtime.limits import limit
from harness.runtime.sandbox import Docker, Failure

IMAGE = "sha256:783bde5b9df7e95f807a7d29656685d15445f890e46b4fc4db10b555b7d66d44"
DIRECT = {"direct_one", "direct_multi"}


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checked_sources(data, row):
    result = {}
    for role in ("statement", "submission", "reference"):
        path = (data / row["paths"][role]).resolve()
        if not path.is_relative_to(data.resolve()):
            raise ValueError("source outside frozen dataset")
        raw = path.read_bytes()
        if digest(raw) != row["sha256"][role]:
            raise ValueError(f"{row['task']}/{role}: source hash mismatch")
        if role != "statement" and path.suffix != ".cpp":
            raise ValueError("unexpected frozen program type")
        result[role] = raw
    return result


def primary(folder, direct):
    """Yield keys and exact byte strings. Preserve explicit parse errors."""
    if direct:
        for path in sorted(folder.glob("proposals/*.json")):
            if not path.stem.isdigit():
                continue
            proposal = read(path)
            raw = proposal.get("stdin")
            try:
                data = raw.encode("utf-8") if isinstance(raw, str) else None
            except UnicodeEncodeError:
                data = None
            yield str(int(path.stem)), data, {"call_id":int(path.stem), "provenance":"direct",
                "local_status":proposal.get("local_status"), "local_executions":proposal.get("local_executions"),
                "local_completed_at":proposal.get("local_completed_at"),
                "skip_nonwa":proposal.get("local_status") == "non_wa_unconfirmed"}
        return
    for path in sorted(folder.glob("search/observations/case-*/input.txt")):
        data = path.read_bytes()
        origin = read(path.with_name("origin.json"))
        if origin["sha256"] != digest(data):
            raise ValueError("observation hash mismatch")
        prior = [read(p).get("status") for p in sorted(path.parent.glob("*/execution.json"))]
        yield path.parent.name, data, {**(origin.get("call_origin") or {}), "provenance":"executed",
            "prior_executions": prior, "skip_nonwa":len(prior) != 2 or any(s != "success" for s in prior)}
    for path in sorted(folder.glob("search/inadmissible/*.json")):
        item = read(path)
        raw = item.get("stdin")
        data = raw.encode() if isinstance(raw, str) else None
        yield "rejected-" + path.stem, data, {**(item.get("origin") or {}),"provenance":"domain_rejected"}


def generated(folder, counters):
    for path in sorted(folder.glob("search/helpers/*/manifest.json")):
        m = read(path)
        if m.get("entries") != ["generate"]:
            continue
        output = path.parent / "1"
        try:
            metrics = read(output / "execution.json")
            if metrics["status"] != "success" or any(metrics.get(k) for k in (
                    "capture_incomplete", "stdout_truncated", "stderr_truncated")):
                counters["failed_or_truncated"] += 1
                continue
            stream = output / "stdout"
            if stream.stat().st_size > m["json_stdout_bytes"]:
                raise ValueError("oversize generator record")
            values = decode_generator(stream.read_bytes(), m["parameters"]["count"])
        except (OSError, ValueError, HelperError, RecursionError):
            counters["malformed_or_missing"] += 1
            continue
        counters["lists"] += 1
        for i, value in enumerate(values, 1):
            try:
                data = value.encode()
            except UnicodeEncodeError:
                data = None
            yield f"generator-{path.parent.name}-{i}", data, {**(m.get("origin") or {}),
                  "provenance":"generator_stdout", "generator_index":i}


class AuditJails:
    def __init__(self, root, cfg, raw, stack):
        self.files = Artifacts(root)
        self.settings = cfg["sandbox"]
        if self.settings["image"] != IMAGE:
            raise ValueError("unrecognized judge image")
        self.programs = {role:Program(raw[role], "cpp") for role in ("reference", "submission")}
        self.limits = {name:limit(raw["statement"].decode(), name) for name in ("cpu","memory")}
        self.stack = stack
        self.boxes = {}
        self.failure = None

    def evaluate(self, task, data, key, judge):
        if self.failure:
            return "execution_unconfirmed"
        seen = {}
        for role, program in self.programs.items():
            if role not in self.boxes:
                try:
                    box = self.stack.enter_context(Docker(self.settings, self.limits, time.monotonic() + 3600))
                    self.boxes[role] = box
                    trial = Path("build") / role / box.metadata["container_id"]
                    self.files.json(trial / "environment.json", box.metadata)
                    prepare(box, role, program, self.files, trial)
                except (OSError, Failure, subprocess.SubprocessError, ValueError) as exc:
                    self.failure = getattr(exc,"status",type(exc).__name__)
                    self.files.json("build_error.json", {"status":self.failure})
                    return "execution_unconfirmed"
            result = perform(self.boxes[role], "run", role, program, data, self.files, Path("cases")/key/role)
            if result.status != "success" or not usable(result):
                return "execution_unconfirmed"
            seen[role] = result.stdout
        return judge(task, data, seen["reference"], seen["submission"])


class OfflineEvaluator:
    def __init__(self, task, raw, workspace, stack):
        self.task = task
        self.raw = raw
        self.workspace = workspace
        self.stack = stack
        self.jails = {}
        from rerun_dataset import admissible, verdict
        self.admissible = admissible
        self.verdict = verdict

    def evaluate(self, value, meta, cfg, blocked):
        if value is None:
            return "parse_error"
        key = digest(value)
        if meta.get("skip_nonwa") or key in blocked:
            return "execution_unconfirmed"
        if not self.admissible(self.task, value):
            status = self.verdict(self.task, value, b"", b"")
            return status if status in ("invalid_input","unsupported") else "unsupported"
        sandbox = cfg["sandbox"]
        if sandbox.get("image") != IMAGE:
            raise ValueError("unrecognized judge image")
        namespace = digest(json.dumps(sandbox, sort_keys=True, separators=(",",":")).encode())
        base = self.workspace / namespace
        record = base / "cases" / key / "decision.json"
        if record.exists():
            cached = read(record)
            # An interrupted or resource-failing execution is never automatically repeated.
            return cached.get("outcome", "execution_unconfirmed")
        write(record, {"reserved":True})
        if namespace not in self.jails:
            self.jails[namespace] = AuditJails(base, cfg, self.raw, self.stack)
        outcome = self.jails[namespace].evaluate(self.task, value, key, self.verdict)
        write(record, {"outcome":outcome, "bytes":len(value)})
        return outcome


def audit_arm(folder, evaluator, blocked, include_generated):
    if not (folder / "effective.json").exists():
        return
    direct = folder.name in DIRECT
    run = read(folder / "run.json") if (folder / "run.json").exists() else {}
    if not direct and not run.get("finished_at"):
        return
    entries = list(primary(folder, direct)) if run or direct else []
    if not run and (not direct or not entries):
        return
    cfg = read(folder / "effective.json")["config"]
    key = run.get("chosen")
    chosen = str(key) if key is not None else None
    if chosen and chosen.isdigit():
        chosen = str(int(chosen))
    if chosen and chosen not in {e[0] for e in entries}:
        raise ValueError(f"selected final is missing from saved inputs: {folder.name}")
    if chosen and not direct:
        files = list(folder.glob("search/solutions/*/final_counterexample.in"))
        selected, = [value for name,value,_ in entries if name == chosen]
        if len(files) != 1 or files[0].read_bytes() != selected:
            raise ValueError("selected final bytes disagree with case")
    counters = Counter()
    def score(items):
        outcomes, expanded = {}, {}
        for name, data, meta in items:
            decision = evaluator.evaluate(data, meta, cfg, blocked)
            outcomes[name] = decision
            expanded[name] = {"call_id":meta.get("call_id"), "phase":meta.get("search_mode", "general"),
                "tool":meta.get("name"), "origin":meta["provenance"], "provenance":meta["provenance"],
                "sha256":digest(data) if data is not None else None, "bytes":len(data) if data is not None else None,
                "prior_executions":meta.get("prior_executions"), "local_status":meta.get("local_status"),
                "local_executions":meta.get("local_executions"), "local_completed_at":meta.get("local_completed_at"),
                "verdict":decision}
        return outcomes, expanded
    outcomes, expanded = score(entries)
    complete = bool(run and run.get("finished_at") is not None)
    primary_report = dict(task=evaluator.task,arm=folder.name,status="complete" if complete else "partial",
                          chosen=chosen,source_sha256={role:digest(value) for role,value in evaluator.raw.items()},
                          outcomes=outcomes,expanded=expanded,coverage=dict(saved=len(entries),audited=len(outcomes)))
    write(folder / "audit.json", primary_report)
    if include_generated and not direct and complete:
        generated_outcomes, details = score(generated(folder, counters))
        write(folder / "generated_audit.json", dict(task=evaluator.task,arm=folder.name, outcomes=generated_outcomes,
              expanded=details,coverage=dict(counters),status="complete",
              primary_oracle="accepted" in outcomes.values(),
              all_generated_oracle="accepted" in outcomes.values() or "accepted" in generated_outcomes.values()))


def process(args):
    from rerun_dataset import admissible
    if not callable(admissible):
        raise ValueError("missing input domain")
    frozen = read(HERE / "rerun_sample.json")
    if read(args.manifest) != frozen:
        raise ValueError("supplied manifest does not match frozen cohort")
    selected = [r for r in frozen["pairs"] if not args.task or r["task"] == args.task]
    if args.task and not selected:
        raise ValueError("task outside frozen manifest")
    os.umask(0o077)
    for row in selected:
        task = row["task"]
        if not re.fullmatch(r"[a-z0-9_]+",task):
            raise ValueError("invalid frozen ID")
        folder = args.out / task
        if not folder.is_dir():
            continue
        raw = checked_sources(args.data, row)
        # Expire verdicts if the independent oracle, replay code or source bytes change.
        sources_key = digest(" ".join(digest(value) for value in raw.values()).encode())
        judge_key = digest(b"".join(p.read_bytes() for p in [Path(__file__), *sorted(HERE.glob("rerun_dataset*.py"))]))
        private = args.out / "_offline" / task / sources_key / judge_key
        private.mkdir(parents=True,exist_ok=True)
        with (private / "lock").open("a") as lock, ExitStack() as stack:
            fcntl.flock(lock, fcntl.LOCK_EX)
            evaluator = OfflineEvaluator(task, raw, private, stack)
            arms = sorted(p for p in folder.iterdir() if p.is_dir() and (p / "effective.json").is_file())
            blocked = set()
            for arm in arms:
                if arm.name in DIRECT:
                    blocked.update(digest(data) for _, data, info in primary(arm,True)
                                   if data is not None and info.get("skip_nonwa"))
                    continue
                # Only completed, non-successful executions block future replay.
                for execution in arm.glob("search/observations/case-*/*/execution.json"):
                    prior = read(execution)
                    if prior.get("status") != "success":
                        path = execution.parent.parent / "input.txt"
                        if path.exists():
                            blocked.add(digest(path.read_bytes()))
            for arm in arms:
                if not args.arm or args.arm == arm.name:
                    audit_arm(arm, evaluator, blocked, args.generated)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data","manifest","out"):
        parser.add_argument("--"+name,required=True,type=Path)
    parser.add_argument("--task")
    parser.add_argument("--arm")
    parser.add_argument("--generated",action="store_true",help="Write a separate audit of successful generator outputs.")
    process(parser.parse_args())
