"""Offline audit of saved witnesses from one finished run on an identical dataset revision."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness.batch import FORMAT, fingerprint
from harness.dataset import TaskSet
from harness.engine import ExperimentEngine, FINDINGS
from harness.execution import classify, perform, prepare
from harness.generated import ExperimentTools, GeneratedContract, PROTOCOL_VERSION
from harness.runtime.artifacts import Artifacts
from harness.runtime.config import configuration
from harness.runtime.sandbox import Docker, Failure
from harness.runtime.trace import Trace


def ensure(value, message):
    if not value:
        raise ValueError(message)


def artifact(root, relative):
    """Recorded paths may only identify regular files below the specified run."""
    p = Path(relative)
    ensure(not p.is_absolute() and ".." not in p.parts, "invalid artifact path")
    full = root / p
    ensure(full.resolve() == root.resolve() / p and full.is_file(), f"invalid or missing artifact {p}")
    return full.read_bytes()


def record(root, name):
    return json.loads(artifact(root, name))


def digest(data):
    return sha256(data).hexdigest()


def model_call(folder, origin, names):
    number = origin["call_id"]
    path = origin["tool_artifact"]
    ensure(type(number) is int and number > 0 and re.fullmatch(rf"agent/calls/{number:03}/tool-[0-9]+\.json", path),
           "invalid model call path")
    call = record(folder, path)
    ensure(call["name"] in names and call["call_id"] == number and call["tool_call_id"] == origin["tool_call_id"],
           "tool call provenance mismatch")
    envelope = record(folder, f"agent/calls/{number:03}/response.json")
    native = envelope["choices"][0]["message"]["tool_calls"]
    ensure(any(row["id"] == call["tool_call_id"] and row["function"]["name"] == call["name"]
               and row["function"]["arguments"] == call["arguments"] for row in native), "model response mismatch")
    return json.loads(call["arguments"])


def verify_generators(folder):
    root = folder / "generators"
    ensure(not root.is_symlink(), "invalid generator directory")
    if not root.exists():
        return
    for directory in root.iterdir():
        name = directory.name
        ensure(re.fullmatch(r"gen-[0-9a-f]{16}", name), "invalid generator ID")
        manifest = record(folder, f"generators/{name}/manifest.json")
        source = artifact(folder, f"generators/{name}/source.py")
        checksum = digest(source)
        ensure(manifest["protocol_version"] == PROTOCOL_VERSION and name == "gen-" + checksum[:16]
               and manifest["generator_id"] == name and manifest["sha256"] == checksum, "generator hash mismatch")
        args = model_call(folder, manifest["origin"], {"generate_family"})
        ensure(args["source"].encode() == source, "generator source and model response differ")


def contract_snapshot(folder, result):
    data = artifact(folder, "contract/frozen.json")
    ensure(digest(data) == result["frozen_sha256"], "contract manifest hash mismatch")
    frozen = json.loads(data)
    ensure(frozen["protocol_version"] == PROTOCOL_VERSION, "contract protocol mismatch")
    source = artifact(folder, frozen["source"])
    controls = artifact(folder, frozen["controls"])
    qualification = artifact(folder, frozen["qualification"])
    ensure(digest(source) == frozen["sha256"] and digest(controls) == frozen["controls_sha256"]
           and digest(qualification) == frozen["qualification_sha256"], "contract integrity mismatch")
    ensure(json.loads(qualification)["ok"] is True, "contract was not qualified")
    registration = model_call(folder, frozen["origin"], {"register_contract"})
    model_call(folder, frozen["qualification_origin"], {"check_contract"})
    args = {"source": source.decode(), "controls": json.loads(controls)}
    ensure(registration == args, "model registration and snapshot differ")
    return args


def verify_revision(task, folder, identity):
    ensure(task.identity() == identity == record(folder, "task.json"), "revision_mismatch: task identity")
    ensure(task.statement == artifact(folder, "input/statement.md"), "revision_mismatch: saved statement")
    for key, program in {"reference": task.reference, **task.submissions}.items():
        ensure(artifact(folder, f"input/{key}.{program.language}") == program.source, "revision_mismatch: saved source")


def witness(folder, sid, row, repetitions):
    case = row["case_id"]
    ensure(isinstance(case, str) and re.fullmatch(r"case-[0-9]+", case), "invalid case ID")
    expected = row["failure_type"]
    ensure(expected in FINDINGS, "unknown verdict")
    data = artifact(folder, f"solutions/{sid}/final_counterexample.in")
    obs = f"observations/{case}"
    origin = record(folder, f"{obs}/origin.json")
    model_call(folder, origin["call_origin"], {"generate_family", "screen_families", "run_family", "shrink_case"})
    ensure(artifact(folder, f"{obs}/input.txt") == data and origin["sha256"] == digest(data),
           "saved input differs from observed input")
    ensure(record(folder, f"{obs}/{sid}/comparison.json")["status"] == expected, "different search verdict")
    base = f"verification/{sid}/{case}"
    saved = record(folder, f"{base}/summary.json")
    n = 3 if expected == "time_limit" else repetitions
    ensure(saved["verified"] is True and saved["expected"] == expected and saved["observed"] == [expected] * n,
           "incomplete fresh verification")
    box = record(folder, f"{base}/build/environment.json")["container_id"]
    for who in ("reference", sid):
        ensure(box != record(folder, f"build/{who}/environment.json")["container_id"], "reused search container")
    for i in range(1, n + 1):
        ensure(artifact(folder, f"{base}/{i}/input.txt") == data, "different verification input")
        ensure(record(folder, f"{base}/{i}/comparison.json")["status"] == expected, "different verification verdict")
        ref = record(folder, f"{base}/{i}/reference/execution.json")
        sub = record(folder, f"{base}/{i}/submission/execution.json")
        ensure(ref["container_id"] == sub["container_id"] == box and ref["status"] == "success", "invalid verification")
    return data, expected, n


def replay_one(engine, sid, data, expected, repetitions, factory):
    files = engine.files
    base = Path("replays") / sid
    files.bytes(base / "input.in", data)
    seen = []
    engine.contract.validate(data)
    with factory(engine.config["sandbox"], engine.task.limits, engine.deadline) as box:
        files.json(base / "environment.json", box.metadata)
        programs = {"reference": engine.task.reference, "submission": engine.task.submissions[sid]}
        for role, program in programs.items():
            prepare(box, role, program, files, base / "build" / role)
        for n in range(1, repetitions + 1):
            dest = base / str(n)
            ref, sub = [perform(box, "run", role, prog, data, files, dest / role) for role, prog in programs.items()]
            decision = classify(engine.contract, data, ref, sub)
            files.json(dest / "comparison.json", decision)
            seen.append(decision["status"])
    return {"input_sha256": digest(data), "expected": expected, "observed": seen,
            "status": "reproduced" if seen == [expected] * repetitions else "unconfirmed"}


def audit(run, dataset, out, *, factory=Docker):
    live = record(run, "result.json")
    ensure(live.get("format") == FORMAT and live["status"] != "running", "expected a finished universal run")
    ensure(live["source_sha256"] == fingerprint(), "revision_mismatch: runtime or profile")
    ensure(digest(artifact(run, "config.json")) == live["config_sha256"], "revision_mismatch: effective config")
    cfg = configuration(run / "config.json", harness=True)
    report = {"run_id": live["run_id"], "model_calls": 0, "external_validation": "external validation unavailable",
              "status": "running", "tasks": {}}
    ensure(not out.resolve().is_relative_to(run.resolve()), "audit output must be outside the original run")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = Artifacts(out)
    try:
        for pid in live["planned_tasks"]:
            ensure(re.fullmatch(r"[A-Za-z0-9_-]+", pid), "invalid task ID")
            info = live["tasks"][pid]
            try:
                task = TaskSet.load(dataset / pid, cfg, live["selected_submissions"].get(pid))
            except (OSError, ValueError) as exc:
                raise ValueError(f"revision_mismatch: {pid}: {exc}") from exc
            ensure(task.identity() == live["inventory"][pid], "revision_mismatch: dataset")
            ensure(set(info["solutions"]) == set(task.submissions), "solution inventory mismatch")
            pid = task.problem_id
            report["tasks"][pid] = {}
            if info["status"] == "unprocessed":
                continue
            folder = run / "tasks" / pid
            ensure(folder.resolve() == run.resolve() / "tasks" / pid, "invalid task artifact directory")
            verify_revision(task, folder, live["inventory"][pid])
            ensure(record(folder, "result.json") == info, "batch and task records differ")
            selected = {sid: info["solutions"][sid] for sid in task.submissions if info["solutions"][sid]["status"] == "verified"}
            if not selected:
                continue
            args = contract_snapshot(folder, info)
            verify_generators(folder)
            # The recorded image ID is content addressed, unlike a mutable image tag.
            image_id = record(folder, "build/reference/environment.json")["image_id"]
            ensure(re.fullmatch(r"sha256:[a-f0-9]{64}", image_id), "invalid sandbox image identity")
            settings = {**cfg, "sandbox": {**cfg["sandbox"], "image": image_id}}
            subfiles = Artifacts(out / pid)
            subfiles.root.mkdir()
            deadline = time.monotonic() + live["budgets"]["task_seconds"]
            trace = Trace("audit-" + pid, subfiles.root, {})
            contract = GeneratedContract()
            with ExperimentEngine(task, settings, subfiles, trace, contract=contract, factory=factory, deadline=deadline) as engine:
                tools = ExperimentTools(engine, settings, contract, deadline, factory=factory)
                with tools.helpers:
                    ensure(tools.dispatch("register_contract", args).get("registered"), "replay registration failed")
                    ensure(tools.dispatch("check_contract", {}).get("ok"), "replay qualification inconclusive")
                    for sid, row in selected.items():
                        data, expected, n = witness(folder, sid, row, cfg["verification"]["repetitions"])
                        report["tasks"][pid][sid] = replay_one(engine, sid, data, expected, n, factory)
            trace.finish("audit")
        statuses = [row["status"] for group in report["tasks"].values() for row in group.values()]
        report["status"] = ("no_witnesses" if not statuses else "reproduced" if all(s == "reproduced" for s in statuses)
                            else "unconfirmed")
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, Failure, subprocess.SubprocessError) as exc:
        report.update(status="audit_error", diagnostic=str(exc))
        raise
    finally:
        files.json("result.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("run", "dataset", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = audit(args.run, args.dataset, args.out)
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, Failure, subprocess.SubprocessError) as exc:
        parser.exit(1, f"audit failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] == "unconfirmed")


if __name__ == "__main__":
    sys.exit(main())
