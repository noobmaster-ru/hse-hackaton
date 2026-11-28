"""Batch controller. Budgets include retries and are apportioned before each task."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

from harness.runtime.artifacts import Artifacts
from harness.runtime.config import ROOT, configuration
from harness.runtime.providers import LLM_PROFILES
from harness.runtime.trace import Trace, utc

from .agent import run_agent
from .dataset import TaskSet
from .generated import ExperimentTools, GeneratedContract
from .smoke import smoke
from .prior import prior_coverage


def fingerprint():
    digest = hashlib.sha256()
    paths = [ROOT / "harness_cli.py", ROOT / "run-harness.sh"]
    for folder in ("harness", "acceptance", "sandbox"):
        paths.extend((ROOT / folder).rglob("*"))
    for path in sorted(paths):
        if path.is_file() and "__pycache__" not in path.parts:
            digest.update(str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def search(task, cfg, files, trace, allowance, args):
    from .contracts import contract_for
    from .engine import ExperimentEngine
    dynamic = None if task.contract_id else GeneratedContract()
    contract = dynamic or contract_for(task.contract_id)
    deadline = time.monotonic() + args.task_seconds
    previous = prior_coverage(args.previous_run, task)
    if previous:
        files.json("prior_coverage.json", previous)
    task.save(files)
    engine = ExperimentEngine(task, cfg, files, trace, max_shared=args.shared_cases, max_target=args.target_cases,
                              contract=contract, deadline=deadline)
    try:
        with engine:
            tools = ExperimentTools(engine, cfg, dynamic, deadline)
            tools.previous_coverage = previous
            tools.catalog_only = task.problem_id in args.catalog_tasks
            with tools.helpers:
                agent = run_agent(tools, max_calls=allowance,
                                  model_config={**cfg["model"], "max_wall_seconds": args.task_seconds})
        reason = agent["stop_reason"]
        if tools.catalog_only and engine.shared >= engine.max_shared and any(
                row["status"] == "open" for row in engine.solutions.values()):
            reason = "shared_case_budget"
        report = engine.report(reason)
        status = "completed" if agent["stop_reason"] in ("complete", "llm_call_budget", "wall_budget") else "error"
        return {**report, "status": status, "agent": agent}
    except Exception as exc:
        return {**engine.report(getattr(exc, "status", "infrastructure_error")), "status": "error", "diagnostic": str(exc)}


def save_summary(files, batch):
    rows = []
    for pid, result in batch["tasks"].items():
        for sid, record in result.get("solutions", {}).items():
            rows.append({"task": pid, "submission": sid, **record})
    batch["coverage"] = dict(Counter(r["status"] for r in rows))
    batch["pairs"] = len(rows)
    files.json("result.json", batch)
    lines = ["# Результаты прогона Qwen Coder Next", "",
             f"Пар решений — {len(rows)}. Провайдер — {batch['provider']}. Модель — {batch['model']}. "
             f"Физических обращений — {batch['llm_calls']}.",
             "", "| Задача | Решение | Статус | Результат | Вход |",
             "|---|---|---|---|---|"]
    for r in rows:
        artifact = r.get("artifact")
        outcome = r.get("failure_type") or "—"
        if r.get("evidence_status") == "reproduced_reference_disagreement":
            outcome = "Условие неоднозначно, расхождение с эталоном воспроизведено"
            artifact = r["reference_disagreement"]["artifact"]
        link = f"[stdin](tasks/{r['task']}/{artifact})" if artifact else "—"
        lines.append(f"| {r['task']} | {r['submission']} | {r['status']} | {outcome} | {link} |")
    lines.extend(["", "Зачёт означает локальное воспроизведение в свежей песочнице. "
                  "Полные причины остановки, проверенные входы и наблюдения записаны в каталогах задач.", ""])
    files.bytes("summary.md", "\n".join(lines).encode())


def main(argv=None):
    parser = argparse.ArgumentParser(description="Semantic contest-testing harness for Qwen Coder Next")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dataset", type=Path, help="root containing numbered task directories")
    group.add_argument("--smoke", action="store_true", help="two-turn synthetic tool check on the selected provider")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--tasks", nargs="+", help="ordered problem IDs (default: all numeric directories)")
    selection.add_argument("--submissions", nargs="+", help="only these archive submission IDs, e.g. 2-5 3-2")
    parser.add_argument("--catalog-tasks", nargs="+", default=[], help="use black-box mathematical families only for these task IDs")
    parser.add_argument("--llm", choices=LLM_PROFILES, help="model route for this run")
    parser.add_argument("--previous-run", type=Path, action="append", default=[],
                        help="expose prior family coverage for identical sources; repeat for several runs")
    parser.add_argument("--config", default=ROOT / "config.json", type=Path)
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--max-calls", type=int, default=100)
    parser.add_argument("--shared-cases", type=int, default=200)
    parser.add_argument("--target-cases", type=int, default=50)
    parser.add_argument("--task-seconds", type=int, default=600)
    args = parser.parse_args(argv)
    if min(args.max_calls, args.shared_cases, args.target_cases, args.task_seconds) <= 0:
        parser.error("budgets must be positive")
    try:
        config = configuration(args.config, harness=True, llm=args.llm)
        selected = {}
        if args.smoke and (args.tasks or args.submissions or args.catalog_tasks):
            raise ValueError("Use task selection with --dataset")
        if args.submissions:
            if len(set(args.submissions)) != len(args.submissions):
                raise ValueError("Duplicate submission ID")
            for sid in args.submissions:
                if not re.fullmatch(r"[0-9]+-[0-9]+", sid):
                    raise ValueError("Expected archive submission IDs, e.g. 2-5")
                selected.setdefault(sid.split("-")[0], []).append(sid)
        tasks = []
        if args.dataset:
            ids = args.tasks or list(selected) or sorted((p.name for p in args.dataset.iterdir() if p.is_dir() and p.name.isdigit()), key=int)
            if not ids or len(set(ids)) != len(ids) or any(not s.isascii() or not s.isdigit() for s in ids):
                raise ValueError("Expected distinct numeric problem directories")
            tasks = [TaskSet.load(args.dataset / pid, config, selected.get(pid)) for pid in ids]
            if set(args.catalog_tasks) - {t.problem_id for t in tasks if t.contract_id}:
                raise ValueError("Catalog-only selection needs a selected task with a reviewed contract")
            if args.max_calls < len(tasks):
                raise ValueError("Need at least one call per task")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    rid = uuid.uuid4().hex
    root = args.runs_dir.resolve() / rid
    root.mkdir(mode=0o700, parents=True)
    files = Artifacts(root)
    files.json("config.json", config)
    print(json.dumps({"run_id": rid, "report": str(root / "result.json")}), flush=True)
    if args.smoke:
        trace = Trace(rid, root, config)
        result = smoke(files, trace, config)
        result["langfuse"] = trace.finish(result["status"])
        files.json("result.json", result)
        return 0 if result["status"] == "verified" else 1

    batch = {"run_id": rid, "started_at": utc(time.time()), "status": "running",
             "source_sha256": fingerprint(), "provider": config["model"]["provider"], "model": config["model"]["model"],
             "selected_submissions": selected, "catalog_tasks": args.catalog_tasks,
             "budgets": {k: getattr(args, k) for k in ("max_calls", "shared_cases", "target_cases", "task_seconds")},
             "planned_tasks": [t.problem_id for t in tasks], "tasks": {}, "llm_calls": 0}
    save_summary(files, batch)
    for i, task in enumerate(tasks):
        pid = task.problem_id
        folder = root / "tasks" / pid
        folder.mkdir(parents=True)
        task_files = Artifacts(folder)
        trace = Trace(f"{rid}-{pid}", folder, config)
        allowance = (args.max_calls - batch["llm_calls"]) // (len(tasks) - i)
        try:
            result = search(task, config, task_files, trace, allowance, args)
        except KeyboardInterrupt:
            result = {"status": "cancelled"}
        except Exception as exc:
            result = {"status": "error", "diagnostic": str(exc)}
        rows = result.setdefault("solutions", {})
        for sid in task.submissions:
            rows.setdefault(sid, {"status": "error", "failure_type": None, "artifact": None,
                                  "stop_reason": result["status"], "diagnostic": result.get("diagnostic", result["status"])})
        used = len(list((folder / "agent/calls").glob("*/request.json")))
        result["llm_calls"] = used
        task_files.json("result.json", result)
        result["langfuse"] = trace.finish(result["status"])
        task_files.json("result.json", result)
        batch["tasks"][pid] = result
        batch["llm_calls"] += used
        save_summary(files, batch)
        print(json.dumps({"problem": pid, "status": result["status"], "llm_calls": used,
                          "coverage": dict(Counter(r["status"] for r in rows.values()))}), flush=True)
        if result["status"] == "cancelled":
            break
    statuses = {r["status"] for r in batch["tasks"].values()}
    batch.update(status="cancelled" if "cancelled" in statuses else "completed_with_errors" if "error" in statuses
                 else "completed", finished_at=utc(time.time()))
    save_summary(files, batch)
    return {"completed": 0, "cancelled": 130, "completed_with_errors": 1}[batch["status"]]
