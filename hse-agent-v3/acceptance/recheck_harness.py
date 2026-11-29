"""Offline audit of saved witnesses from one finished run on an identical dataset revision."""
import argparse
from contextlib import ExitStack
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
from harness.engine import ExperimentEngine
from harness.generated import make_checker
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
    envelope = record(folder, f"agent/calls/{number:03}/response.json")
    choice = envelope["choices"][0]
    meta = record(folder, f"agent/calls/{number:03}/metadata.json")
    ensure(meta.get("request_kind") == "search", "witness must originate in a search tool call")
    if "episode_id" in origin:
        ensure(origin["episode_id"] == meta["episode_id"], "episode provenance mismatch")
    finish = meta["finish_reason"]
    ensure(finish in ("tool_calls", "stop") and choice.get("finish_reason", finish) == finish,
           "incomplete model response")
    native = [row["function"] for row in choice["message"]["tool_calls"] if row["id"] == origin["tool_call_id"]]
    ensure(len(native) == 1 and native[0]["name"] in names and native[0]["name"] == origin["name"],
           "model call provenance mismatch")
    # A deadline or cancellation can interrupt a group after its first confirmed
    # witness, before the assistant loop saves the group's final tool result.
    if (folder / path).exists():
        call = record(folder, path)
        ensure(call["call_id"] == number and call["tool_call_id"] == origin["tool_call_id"] and
               call["name"] == native[0]["name"] and call["arguments"] == native[0]["arguments"],
               "tool result and model response mismatch")
    return json.loads(native[0]["arguments"])


def checked_execution(folder, directory):
    result = record(folder, f"{directory}/execution.json")
    for stream in ("stdout", "stderr"):
        raw = artifact(folder, f"{directory}/{stream}.txt")
        ensure(result["streams"][stream] == {"captured_bytes": len(raw), "sha256": digest(raw)},
               f"{stream} integrity mismatch")
    return result


def verify_revision(task, folder, identity):
    ensure(task.identity() == identity == record(folder, "task.json"), "revision_mismatch: task identity")
    ensure(task.statement == artifact(folder, "input/statement.md"), "revision_mismatch: saved statement")
    for key, program in {"reference": task.reference, **task.submissions}.items():
        ensure(artifact(folder, f"input/{key}.{program.language}") == program.source, "revision_mismatch: saved source")


def witness(folder, sid, row, repetitions):
    case = row["case_id"]
    ensure(isinstance(case, str) and re.fullmatch(r"case-[0-9]+", case), "invalid case ID")
    expected = row["failure_type"]
    ensure(expected in {"wrong_answer", "runtime_error", "memory_limit", "time_limit"}, "unknown verdict")
    candidate_id = row["candidate_id"]
    ensure(re.fullmatch(r"candidate-[0-9]+", candidate_id), "invalid candidate ID")
    data = artifact(folder, f"solutions/{sid}/final_counterexample.in")
    raw = record(folder, f"candidates/{candidate_id}.json")
    ensure((raw["candidate_id"], raw["case_id"], raw["target"], raw["failure_type"]) ==
           (candidate_id, case, sid, expected), "raw candidate mismatch")
    obs = f"observations/{case}"
    origin = record(folder, f"{obs}/origin.json")
    call_origin = origin["call_origin"]
    params = model_call(folder, call_origin, {"test_input", "run_generator"})
    ensure(artifact(folder, f"{obs}/input.txt") == data and origin["sha256"] == raw["sha256"] == digest(data),
           "saved input differs from observed input")
    if "stdin" in params:
        ensure(params["stdin"].encode() == data, "model input differs from observed input")
    else:
        manifest_path = call_origin["generator_manifest"]
        ensure(re.fullmatch(r"helpers/[a-f0-9]+/manifest.json", manifest_path), "invalid generator path")
        manifest = record(folder, manifest_path)
        directory = Path(manifest_path).parent
        source = artifact(folder, directory / "source.py")
        ensure(source == params["python_code"].encode() and digest(source) == manifest["sha256"],
               "generator source mismatch")
        ensure(manifest["parameters"] == {key: params[key] for key in ("seed", "count")}, "generator arguments mismatch")
        ensure(model_call(folder, manifest["origin"], {"run_generator"}) == params, "generator provenance mismatch")
        generated = record(folder, directory / "1/stdout")
        index = call_origin["generator_index"]
        ensure(type(index) is int and 0 <= index < len(generated) and generated[index].encode() == data,
               "generator output differs from observed input")

    checked_execution(folder, f"{obs}/reference")
    checked_execution(folder, f"{obs}/{sid}")
    comparison = record(folder, f"{obs}/{sid}/comparison.json")
    ensure(comparison["candidate_id"] == candidate_id and comparison["failure_type"] == expected,
           "search class mismatch")
    summary = row["verification"]
    ensure(re.fullmatch(rf"verification/{candidate_id}/attempt-[0-9]+/summary.json", summary), "invalid verification path")
    base = Path(summary).parent
    saved = record(folder, summary)
    n = max(3, repetitions) if expected == "time_limit" else repetitions
    ensure(saved["verified"] is True and saved["status"] == row["evidence_status"] ==
           "locally_verified_under_generated_check" and saved["expected"] == expected and
           saved["observed"] == [expected] * n and saved["input_sha256"] == digest(data) and
           saved["candidate_id"] == candidate_id and saved["target"] == sid, "verification record mismatch")
    checker_hash = saved["checker_sha256"]
    ensure(re.fullmatch(r"[a-f0-9]{64}", checker_hash) and saved["checker"] == f"checker/{checker_hash}/source.py",
           "checker path or sha256 mismatch")
    source = artifact(folder, saved["checker"])
    checker = record(folder, f"checker/{checker_hash}/manifest.json")
    supplied = model_call(folder, checker["origin"], {"verify_candidates"})
    ensure(digest(source) == checker_hash == checker["sha256"] and supplied["python_code"].encode() == source,
           "checker source mismatch")
    ensure(re.fullmatch(r"verification/groups/group-[0-9]+\.json", saved["group"]), "invalid group path")
    group = record(folder, saved["group"])
    check_call = model_call(folder, saved["origin"], {"verify_candidates"})
    previously_selected = group.get("replay_from", {}).get(candidate_id)
    if previously_selected:
        ensure(re.fullmatch(rf"verification/{candidate_id}/attempt-[0-9]+/summary.json", previously_selected) and
               previously_selected != summary, "previous verification path mismatch")
        previous = record(folder, previously_selected)
        ensure(previous["verified"] and previous["candidate_id"] == candidate_id and previous["target"] == sid and
               previous["checker_sha256"] == group["active_checker_before"] and
               group.get("revision_status") == "activated" and group.get("revision_reason") and
               group["revision_reason"] == check_call.get("revision_reason", "").strip() and
               group["staged_replays"][sid]["verification"] == summary,
               "checker revision replay provenance mismatch")
    ensure(group["origin"] == saved["origin"] and checker_hash == group["checker_sha256"] and
           (candidate_id in group["candidate_ids"] or previously_selected) and
           group["candidate_ids"] == check_call.get("candidate_ids", group["candidate_ids"]), "verification group mismatch")
    if "python_code" in check_call:
        ensure(check_call["python_code"].encode() == source, "group checker mismatch")
    ensure(artifact(folder, f"{base}/input.in") == data, "verification input mismatch")
    box = record(folder, f"{base}/build/environment.json")
    for who in ("reference", sid):
        search_box = record(folder, f"build/{who}/environment.json")
        ensure(box["container_id"] != search_box["container_id"] and box["image_id"] == search_box["image_id"],
               "verification environment mismatch")
    for i in range(1, n + 1):
        ensure(artifact(folder, f"{base}/{i}/input.txt") == data, "repetition input mismatch")
        ensure(record(folder, f"{base}/{i}/comparison.json")["status"] == expected, "verification class mismatch")
        ref = checked_execution(folder, f"{base}/{i}/reference")
        sub = checked_execution(folder, f"{base}/{i}/submission")
        ensure(ref["container_id"] == sub["container_id"] == box["container_id"] and ref["status"] == "success",
               "invalid verification execution")
    return data, expected, source.decode(), box["image_id"]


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
            subfiles = Artifacts(out / pid)
            subfiles.root.mkdir()
            trace = Trace("audit-" + pid, subfiles.root, {})
            for sid, row in selected.items():
                data, expected, source, image_id = witness(folder, sid, row, cfg["verification"]["repetitions"])
                ensure(re.fullmatch(r"sha256:[a-f0-9]{64}", image_id), "invalid sandbox image identity")
                settings = {**cfg, "sandbox": {**cfg["sandbox"], "image": image_id}}
                deadline = time.monotonic() + live["budgets"]["task_seconds"]
                engine = ExperimentEngine(task, settings, subfiles, trace, factory=factory, deadline=deadline)
                with ExitStack() as stack:
                    checker = make_checker(stack, source, settings=settings["sandbox"], files=subfiles, deadline=deadline,
                                           factory=factory)
                    result = engine.replay(data, sid, expected, checker, Path("replays") / sid)
                verified = result["status"] == "locally_verified_under_generated_check"
                report["tasks"][pid][sid] = {"expected": expected, "observed": result["observed"],
                                              "input_sha256": digest(data),
                                              "status": "reproduced" if verified else "unconfirmed"}
            trace.finish("audit")
        statuses = [row["status"] for group in report["tasks"].values() for row in group.values()]
        report["status"] = ("no_witnesses" if not statuses else "reproduced" if all(s == "reproduced" for s in statuses)
                            else "unconfirmed")
    except (ValueError, OSError, KeyError, IndexError, TypeError, RuntimeError, Failure, subprocess.SubprocessError) as exc:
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
    except (ValueError, OSError, KeyError, IndexError, TypeError, RuntimeError, Failure, subprocess.SubprocessError) as exc:
        parser.exit(1, f"audit failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] == "unconfirmed")


if __name__ == "__main__":
    sys.exit(main())
