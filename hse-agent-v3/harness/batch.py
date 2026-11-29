"""Run independent task sessions with a single physical request budget."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

from .agent import run_agent
from .dataset import TaskSet
from .engine import ExperimentEngine
from .generated import ExperimentTools
from .runtime.artifacts import Artifacts
from .runtime.config import ROOT, configuration
from .runtime.requests import RequestPacing
from .runtime.providers import LLM_PROFILES
from .runtime.trace import Trace, utc
from .smoke import smoke


BUDGETS = ("max_calls", "max_cases_per_task", "task_seconds")
BATCH_STOPS = {"cancelled", "insufficient_quota"}
OPEN_STOPS = {"case_budget", "llm_call_budget", "wall_budget", "model_finished", "context_budget", "insufficient_quota"}
FORMAT = "minimal-harness/4"


def fingerprint():
    """Hash the executable distribution independently of checkout path and Git."""
    digest = hashlib.sha256()
    paths = {ROOT / name for name in ("harness_cli.py", "run-harness.sh", "sandbox/worker.py",
                                       "sandbox/Dockerfile", "sandbox/packages.lock")}
    for pattern in ("*.py", "*.md"):
        paths.update((ROOT / "harness").rglob(pattern))
    for path in sorted(paths):
        digest.update(path.relative_to(ROOT).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def search(task, cfg, files, trace, allowance, args, *, pacing=None):
    started = time.monotonic()
    deadline = started + args.task_seconds
    task.save(files)
    engine = ExperimentEngine(task, cfg, files, trace, max_cases=args.max_cases_per_task, deadline=deadline)
    diagnostic = None
    agent = {}
    try:
        with engine:
            tools = ExperimentTools(engine, cfg, deadline)
            with tools.helpers:
                target = {**cfg["target_search"], "max_calls": args.target_allowance}
                agent = run_agent(tools, max_calls=allowance, restart_config=cfg["restart"], pacing=pacing,
                                  target_config=target,
                                  model_config={**cfg["model"], "max_wall_seconds": max(0, deadline - time.monotonic())})
        reason = agent["stop_reason"]
    except KeyboardInterrupt:
        reason = "cancelled"
    except Exception as exc:
        reason = getattr(exc, "status", "infrastructure_error")
        diagnostic = str(exc)
    if not agent and (files.root / "agent/summary.json").is_file():
        agent = json.loads((files.root / "agent/summary.json").read_bytes())
    report = engine.report(reason)
    if reason == "cancelled":
        status = "cancelled"
    elif all(row["status"] == "verified" for row in report["solutions"].values()):
        status = "completed"
    elif reason in OPEN_STOPS:
        status = "inconclusive"
    else:
        status = "error"
    if diagnostic:
        report["diagnostic"] = diagnostic
    for row in report["solutions"].values():
        if row["status"] not in {"verified", "error"}:
            row["status"] = "error" if status == "error" else "inconclusive"
    return {**report, "status": status, "stop_reason": reason, "agent": agent,
            "elapsed_seconds": time.monotonic() - started}


def save_summary(files, batch):
    rows = [(pid, sid, row) for pid, result in batch["tasks"].items() for sid, row in result["solutions"].items()]
    counts = Counter(row["status"] for _, _, row in rows)
    batch["coverage"] = {status: counts[status] for status in ("verified", "inconclusive", "error", "unprocessed")}
    planned = batch["planned_pairs"]
    batch["processed_pairs"] = planned - counts["unprocessed"]
    for key in ("executed_pairs", "raw_candidate_pairs", "pairs_with_verification_attempt", "locally_verified_pairs",
                "pending_count", "unique_inputs",
                "reference_executions", "submission_executions", "helper_executions", "verification_pairs"):
        batch[key] = sum(item.get(key, 0) for item in batch["tasks"].values())
    totals = Counter()
    agent_totals = Counter()
    for item in batch["tasks"].values():
        totals.update(item.get("counts", {}))
        agent = item.get("agent", {})
        for key in ("argument_errors", "protocol_errors", "tool_errors", "provider_errors",
                    "retry_calls", "recovered_requests", "provider_wait_seconds",
                    "search_calls", "summary_calls", "restarts", "fresh_search_episodes",
                    "summary_fallbacks", "pending_verification_graces"):
            agent_totals[key] += agent.get(key, 0)
    batch["execution_counts"] = dict(totals)
    batch["agent_counts"] = dict(agent_totals)
    batch["externally_verified_pairs"] = None
    batch["tasks_reaching_search"] = sum(item.get("executed_pairs", 0) > 0 for item in batch["tasks"].values())
    batch["local_hsr"] = batch["locally_verified_pairs"] / planned
    batch["token_usage"] = {}
    for item in batch["tasks"].values():
        for name, usage in item.get("agent", {}).get("token_usage", {}).items():
            total = batch["token_usage"].setdefault(name, {"known_sum": 0, "unknown_calls": 0})
            for key in total:
                total[key] += usage[key]
    files.json("result.json", batch)
    lines = ["# Результаты поиска", "",
             f"Проверено локально {counts['verified']} из {planned} запланированных пар. "
             f"Исполнено пар {batch['executed_pairs']}, с кандидатами {batch['raw_candidate_pairs']}. Модель {batch['model']} ({batch['provider']}). "
             f"Физических обращений {batch['llm_calls']}.",
             "", "External validation unavailable.", "",
             "| Задача | Решение | Статус | Причина | Вход |", "|---|---|---|---|---|"]
    for pid, sid, row in rows:
        artifact = row.get("artifact")
        link = f"[stdin](tasks/{pid}/{artifact})" if artifact else "—"
        reason = row.get("failure_type") or row.get("stop_reason") or "—"
        lines.append(f"| {pid} | {sid} | {row['status']} | {reason} | {link} |")
    files.bytes("summary.md", ("\n".join(lines) + "\n").encode())


def inventory(args, config):
    root = args.dataset
    if args.tasks:
        ids = args.tasks
    else:
        ids = sorted(p.name for p in root.iterdir() if not p.is_symlink() and p.is_dir()
                     and (p / "statement.md").is_file())
    if not ids or len(ids) != len(set(ids)) or any(not re.fullmatch(r"[a-zA-Z0-9_-]+", pid) for pid in ids):
        raise ValueError("Expected distinct task directory names containing statement.md")
    selected = {}
    if args.submissions:
        if len(set(args.submissions)) != len(args.submissions):
            raise ValueError("Duplicate submission ID")
        for sid in args.submissions:
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", sid):
                raise ValueError("Invalid submission ID")
            owners = [pid for pid in ids if sid.startswith(pid + "-") and any(
                (root / pid / (sid + ext)).is_file() for ext in (".cpp", ".py"))]
            if len(owners) != 1:
                raise ValueError(f"Unknown or ambiguous submission ID {sid}")
            selected.setdefault(owners[0], []).append(sid)
        ids = list(selected)
    tasks = [TaskSet.load(root / pid, config, selected.get(pid)) for pid in ids]
    return tasks, {t.problem_id: selected[t.problem_id] for t in tasks if t.problem_id in selected}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Find and verify algorithmic disagreements in a sandbox")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dataset", type=Path, help="root containing task directories")
    group.add_argument("--smoke", action="store_true", help="run two synthetic tasks through the same engine and provider")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--tasks", nargs="+", help="ordered task IDs (default: all tasks)")
    selection.add_argument("--submissions", nargs="+", help="explicit submission IDs")
    parser.add_argument("--llm", required=True, choices=LLM_PROFILES, help="provider and model for this run")
    parser.add_argument("--config", default=ROOT / "config.json", type=Path)
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--max-calls", type=int, help="physical requests for the batch (default 100, smoke 8)")
    parser.add_argument("--max-cases-per-task", type=int, default=450)
    parser.add_argument("--task-seconds", type=int, default=600)
    args = parser.parse_args(argv)
    if args.max_calls is None:
        args.max_calls = 8 if args.smoke else 100
    if min(getattr(args, key) for key in BUDGETS) <= 0:
        parser.error("budgets must be positive")
    try:
        config = configuration(args.config, harness=True, llm=args.llm)
        if args.smoke and (args.tasks or args.submissions):
            raise ValueError("Use task selection with --dataset")
        if args.smoke:
            tasks, selected = smoke(), {}
        else:
            tasks, selected = inventory(args, config)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    rid = uuid.uuid4().hex
    root = args.runs_dir.resolve() / rid
    root.mkdir(mode=0o700, parents=True)
    files = Artifacts(root)
    files.json("config.json", config)
    print(json.dumps({"run_id": rid, "report": str(root / "result.json")}), flush=True)
    started = time.monotonic()
    batch = {"format": FORMAT, "run_id": rid, "started_at": utc(time.time()), "status": "running",
             "source_sha256": fingerprint(), "config_sha256": hashlib.sha256((root / "config.json").read_bytes()).hexdigest(),
             "provider": config["model"]["provider"], "model": config["model"]["model"], "route": args.llm,
             "external_validation": "external validation unavailable", "external_hsr": None,
             "selected_submissions": selected, "budgets": {k: getattr(args, k) for k in BUDGETS},
             "inventory": {t.problem_id: t.identity() for t in tasks},
             "planned_tasks": [t.problem_id for t in tasks], "planned_pairs": sum(len(t.submissions) for t in tasks),
             "milestones": dict.fromkeys(("first_input", "first_candidate", "first_verification")),
             "tasks": {t.problem_id: {"status": "unprocessed", "solutions": {sid: {"status": "unprocessed"}
                       for sid in t.submissions}} for t in tasks}, "llm_calls": 0}
    target_budget = config["target_search"]["max_calls"] if config["target_search"]["enabled"] else 0
    batch["budgets"]["target_max_calls"] = target_budget
    batch["budgets"]["max_total_calls"] = args.max_calls + target_budget
    batch["base_calls"] = batch["target_calls"] = 0
    save_summary(files, batch)
    stop = None
    pacing = RequestPacing()
    for i, task in enumerate(tasks):
        remaining = args.max_calls - batch["base_calls"]
        # Unused focus shares cannot take capacity from any later task.
        share, extra = divmod(target_budget, len(tasks))
        args.target_allowance = share + int(i < extra)
        if remaining <= 0:
            stop = "llm_call_budget"
            break
        pid = task.problem_id
        folder = root / "tasks" / pid
        folder.mkdir(parents=True)
        task_files = Artifacts(folder)
        trace = Trace(f"{rid}-{pid}", folder, config)
        allowance = max(1, remaining // (len(tasks) - i))
        task_offset = time.monotonic() - started
        try:
            result = search(task, config, task_files, trace, allowance, args, pacing=pacing)
        except KeyboardInterrupt:
            result = {"status": "cancelled", "stop_reason": "cancelled"}
        except Exception as exc:
            result = {"status": "error", "stop_reason": "infrastructure_error", "diagnostic": str(exc)}
        rows = result.setdefault("solutions", {})
        for sid in task.submissions:
            rows.setdefault(sid, {"status": "error" if result["status"] == "error" else "inconclusive",
                                  "stop_reason": result["stop_reason"]})
        used = len(list((folder / "agent/calls").glob("*/request.json")))
        for name, marker in result.get("milestones", {}).items():
            if marker and batch["milestones"][name] is None:
                batch["milestones"][name] = {"task": pid,
                    "elapsed_seconds": task_offset + marker["elapsed_seconds"],
                    "physical_calls": batch["llm_calls"] + marker["physical_calls"]}
        # Charge even a partially recorded/interrupted physical request. The
        # private agent journal is diagnostic; the sent request files are the ledger.
        target_used = 0
        if target_budget:
            for request in (folder / "agent/calls").glob("*/request.json"):
                metadata = request.with_name("metadata.json")
                if metadata.is_file() and json.loads(metadata.read_bytes()).get("search_mode") == "target":
                    target_used += 1
        batch["base_calls"] += used - target_used
        batch["target_calls"] += target_used
        result.update(llm_calls=used, max_calls=allowance, base_allowance=allowance,
                      target_allowance=args.target_allowance, max_total_calls=allowance + args.target_allowance,
                      base_calls=used - target_used, target_calls=target_used)
        task_files.json("result.json", result)
        result["langfuse"] = trace.finish(result["status"])
        task_files.json("result.json", result)
        batch["tasks"][pid] = result
        batch["llm_calls"] += used
        save_summary(files, batch)
        print(json.dumps({"problem": pid, "status": result["status"], "llm_calls": used,
                          "stop_reason": result["stop_reason"]}), flush=True)
        if result["stop_reason"] in BATCH_STOPS:
            stop = result["stop_reason"]
            break
    statuses = {result["status"] for result in batch["tasks"].values()}
    if stop == "cancelled":
        status = "cancelled"
    elif "error" in statuses or batch["coverage"]["error"]:
        status = "completed_with_errors"
    elif statuses == {"completed"}:
        status = "completed"
    else:
        status = "inconclusive"
    batch.update(status=status, stop_reason=stop or "inventory_processed", finished_at=utc(time.time()),
                 elapsed_seconds=time.monotonic() - started)
    for item in batch["tasks"].values():
        if item["status"] == "unprocessed":
            for row in item["solutions"].values():
                row["stop_reason"] = stop
    save_summary(files, batch)
    return 130 if status == "cancelled" else int(status == "completed_with_errors")
