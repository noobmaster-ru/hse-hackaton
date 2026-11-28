"""Round-local experimentation on contest programs and byte-bound judge evidence."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
from itertools import zip_longest
import re
import time

from .generation import round_record, stream_view
from .provider import ProviderError, ResponseError
from .validators import save_json


COMPARISONS = ("unknown", "exact", "tokens")


def stream_path(root, record, name):
    path = record["artifacts"].get(name)
    return root / path if path else None


def observation(root, result):
    execution = result.get("execute", {})
    return {"status": result["status"], "input_sha256": result.get("input_sha256"),
            **{key: execution[key] for key in ("exit_status", "signal", "elapsed_seconds", "wall_timeout",
                                                "container") if key in execution},
            "limits": {key: execution.get("limits", {}).get(key) for key in ("time_seconds", "memory_mib")},
            "breached_limit": result.get("breached_limit"), "detail": result.get("reason") or execution.get("detail"),
            "stdout": stream_view(stream_path(root, result, "program.output"), execution.get("output_truncated"), 384),
            "stderr": stream_view(stream_path(root, result, "program.stderr"), execution.get("stderr_truncated"), 256)}


def compare(root, record, reference, rule):
    target = record.get("sandbox")
    if record["status"] in ("validator_failure", "infrastructure_error", "interrupted"):
        return {"verdict": "unverified", "reason": record["status"]}
    if target is None:
        return {"verdict": "unverified", "reason": record["submission"]["reason"]}
    if reference is None:
        return {"verdict": "unverified", "reason": "reference unavailable"}
    if reference["input_sha256"] != target["input_sha256"] or target["input_sha256"] != record["sha256"]:
        raise ValueError("Candidate and execution input hashes disagree")
    if reference["status"] != "normal":
        return {"verdict": "unverified", "reason": "reference " + reference["status"]}
    if target["status"] in ("runtime_error", "contest_limit") or record["status"] == "structural_failure":
        return {"verdict": "confirmed", "reason": record["status"]}
    if target["status"] != "normal":
        return {"verdict": "unverified", "reason": "target " + target["status"]}
    a, b = (stream_path(root, result, "program.output") for result in (target, reference))
    if a is None or b is None:
        return {"verdict": "unverified", "reason": "missing output"}
    a, b = a.read_bytes(), b.read_bytes()
    if rule == "tokens":
        pairs = zip_longest(re.finditer(rb"\S+", a), re.finditer(rb"\S+", b))
        for index, (left, right) in enumerate(pairs):
            if left is None or right is None or left[0] != right[0]:
                offsets = (left.start() if left else len(a), right.start() if right else len(b))
                break
        else:
            return {"verdict": "match", "reason": "identical tokens"}
    else:
        if a == b:
            return {"verdict": "match", "reason": "identical bytes"}
        index = next(i for i, pair in enumerate(zip_longest(a, b)) if pair[0] != pair[1])
        offsets = (index, index)
    difference = {"unit": "token" if rule == "tokens" else "byte", "index": index}
    for key, data, offset in zip(("target", "reference"), (a, b), offsets):
        start = max(0, offset - 24)
        difference[key] = {"offset": offset, "start": start,
                           "excerpt": data[start:offset + 72].decode(errors="backslashreplace")}
    return {"verdict": "unresolved" if rule == "unknown" else "confirmed",
            "reason": "comparison rule unspecified" if rule == "unknown" else rule + " output mismatch",
            "difference": difference}


class RoleRunner:
    def __init__(self, run, name, stack):
        self.run = run
        self.name = name
        self.box = run.sandbox_factory(run.config)
        if hasattr(self.box, "role_session"):
            stack.enter_context(self.box.role_session(run.limits))
        self.builds = {}
        self.root = run.path / "roles" / name
        self.root.mkdir(parents=True)
        self.inputs = set()

    def execute(self, program, source, language, data, directory):
        directory.mkdir(parents=True, exist_ok=True)
        if program not in self.builds:
            build_dir = self.root / "builds" / str(len(self.builds))
            build_dir.mkdir(parents=True)
            self.builds[program] = self.box.compile_program(source, build_dir, language=language)
        started = time.time()
        result = self.box.execute_program(self.builds[program], data, self.run.limits, directory)
        result["input_sha256"] = hashlib.sha256(data).hexdigest()
        # Compiler streams can be shared by many invocations of one build.
        paths = result.get("artifacts", {})
        result["artifacts"] = {key: (directory / paths.get(key, key)).resolve().relative_to(self.run.path).as_posix()
                               for key in ("program.output", "program.stderr", "compiler.output", "compiler.stderr")
                               if (directory / paths.get(key, key)).is_file()}
        save_json(directory / "execution.json", result)
        self.run.trace.event("role.execute", {"role": self.name, "program": program,
                             "target_id": self.run.target_id, "input_sha256": result["input_sha256"]},
                             observation(self.run.path, result), started=started)
        return result

    def explore(self, number, feedback):
        run = self.run
        cfg = run.config["generation"]
        records, trials = [], []
        parent = None
        repairs = 0
        for step in range(1, cfg["local_attempts"] + run.config["repairs"]["input"] + 1):
            if step - repairs > cfg["local_attempts"]:
                break
            context = {"strategy": self.name, "round": number, "local_attempt": step,
                       "call_id": f"{self.name}-{number}-{step}"}
            evidence = {"Reference source": run.reference, "Target ID": run.target_id,
                        "Prior round feedback": feedback, "Local attempts": trials,
                        "Remaining local attempts including this one": cfg["local_attempts"] - step + repairs + 1}
            if self.name == "differential":
                evidence["Peer submissions"] = run.peers
            drafts, disposition = run.ask(self.name, context, evidence, 1, parent)
            if not drafts:
                trials.append({"status": disposition})
                break
            draft, = drafts
            directory = self.root / f"round-{number}" / str(step)
            directory.mkdir(parents=True)
            trial = {"hypothesis": draft["hypothesis"], "call_id": context["call_id"]}
            trials.append(trial)
            if draft.get("generator_code") is not None:
                result, data = self.box.materialize(draft["generator_code"], directory)
                save_json(directory / "materialization.json", result)
                trial["materialization"] = result["status"]
                trial["result_path"] = (directory / "materialization.json").relative_to(run.path).as_posix()
                run.trace.event("stress.materialize", {**context, "draft_id": context["call_id"]}, result)
                if data is None:
                    trial["status"] = "materialization_failed"
                    continue
            else:
                data = draft["input"].encode()
            trial.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))
            if len(self.inputs) >= cfg["max_unique_inputs"] and data not in self.inputs:
                trial["status"] = "unique_input_budget"
                break
            self.inputs.add(data)
            (directory / "input").write_bytes(data)
            relative = directory.relative_to(run.path).as_posix()
            record = {**context, "draft_id": context["call_id"], "path": relative + "/input",
                      "result_path": relative + "/result.json", "sha256": hashlib.sha256(data).hexdigest(),
                      "bytes": len(data), "hypothesis": draft["hypothesis"], "artifacts": {},
                      "validation": {"status": "skipped", "reason": "disabled"},
                      "output_check": {"status": "skipped", "reason": "submission did not run"},
                      "submission": {"status": "skipped", "reason": "disabled"}, "submission_jobs": 0,
                      "execution_count": 0, "status": "unexecuted"}
            record.update({key: draft[key] for key in ("pattern_id", "recipe_id", "diagnostic_id", "target") if key in draft})
            if draft.get("generator_code") is not None:
                record["generator"] = relative + "/generator.py"
            records.append(record)
            trial.update(input=stream_view(directory / "input", False, 256), sha256=record["sha256"])
            if "input" in run.validators:
                check = self.box.validate_input(run.validators["input"]["code"], data)
                run.trace.event("input.check", {**context, "sha256": record["sha256"]}, check)
                record["validation"] = check
                if check["status"] != "accept":
                    record.update(status="input_rejected" if check["status"] == "reject" else "validator_failure",
                                  submission={"status": "skipped", "reason": check.get("rule") or check["status"]})
                    trial.update(status=record["status"], validation=check)
                    parent = record
                    if repairs >= run.config["repairs"]["input"] or record["status"] != "input_rejected":
                        break
                    repairs += 1
                    continue
            parent = None
            if run.config["modules"]["submission"]:
                record.update(status="interrupted", execution_count=None, submission_jobs=1,
                              submission={"status": "dispatching"})
                save_json(directory / "result.json", record)
                try:
                    result = self.execute(run.target_id, run.source, run.language, data, directory)
                except KeyboardInterrupt:
                    result = {"status": "interrupted", "artifacts": {}, "execution_count": None,
                              "input_sha256": record["sha256"], "reason": "dispatch interrupted"}
                status = result["status"]
                record.update(sandbox=result, submission_jobs=1, execution_count=result["execution_count"],
                              artifacts=result["artifacts"], submission={"status": status},
                              status="semantic_unknown" if status == "normal" else status)
                trial["target"] = observation(run.path, result)
                if status == "normal" and "output" in run.validators:
                    output = stream_path(run.path, result, "program.output").read_bytes()
                    check = self.box.validate(run.validators["output"]["code"], data, output)
                    run.trace.event("output.check", {**context, "input_sha256": record["sha256"]}, check)
                    record["output_check"] = check
                    if check["status"] != "accept":
                        record["status"] = "structural_failure" if check["status"] == "reject" else "validator_failure"
                elif status == "normal":
                    record["output_check"]["reason"] = "disabled"
                peer = draft.get("peer_id")
                if self.name == "differential" and peer in run.peers:
                    source = run.peers[peer]
                    other = self.execute(peer, source["source"], source["language"], data, directory / "peer")
                    trial["peer"] = {"id": peer, **observation(run.path, other)}
                elif peer is not None:
                    trial["peer_error"] = "unknown peer_id"
            trial["status"] = record["status"]
            save_json(directory / "result.json", record)
        return records, trials


def search(run, active):
    cfg = run.config["generation"]
    report = run.report
    feedback = {name: {"records": [], "comments": []} for name in active}
    seen, reference_cache = {}, {}
    report.update(exchanges=[], local_attempts=0, local_runs=0, reference_jobs=0,
                  expected_exchanges=len(active) * cfg["max_rounds"])
    with ExitStack() as stack:
        runners = {name: RoleRunner(run, name, stack) for name in active}
        judge = RoleRunner(run, "judge", stack)
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(active)))
        for number in range(1, cfg["max_rounds"] + 1):
            info = {"round": number, "calls": list(active)}
            report["rounds"].append(info)
            run.trace.event("round.start", info, {})
            futures = {name: pool.submit(runner.explore, number, feedback[name]) for name, runner in runners.items()}
            # All role work for this round finishes before the judge publishes shared state.
            results = {name: f.result() for name, f in futures.items()}
            for name, (records, trials) in results.items():
                report["materializations"].extend({"strategy": name, "round": number, "call_id": t["call_id"],
                                                   "result_path": t["result_path"], "status": t["materialization"]}
                                                  for t in trials if "materialization" in t)
                report["local_attempts"] += len(trials)
                report["python_jobs"] += sum("materialization" in t for t in trials)
                report["local_runs"] += sum("target" in t for t in trials) + sum("peer" in t for t in trials)
                observations = []
                for record in records:
                    cid = f"c{len(report['drafts']) + 1:04}"
                    record["candidate_id"] = cid
                    digest = record["sha256"]
                    if digest in seen:
                        record["duplicate_of"] = seen[digest]
                        run.trace.event("candidate.duplicate", record, {"first_candidate_id": seen[digest]})
                    seen.setdefault(digest, cid)
                    reference = reference_cache.get(digest)
                    if "sandbox" in record and run.reference is not None and reference is None:
                        data = (run.path / record["path"]).read_bytes()
                        reference = judge.execute("reference", run.reference, run.reference_language,
                                                  data, judge.root / cid)
                        if reference["status"] not in ("interrupted", "infrastructure_error"):
                            reference_cache[digest] = reference
                        report["reference_jobs"] += 1
                    record["reference"] = reference
                    record["comparison"] = compare(run.path, record, reference, run.comparison)
                    if record["comparison"]["verdict"] == "confirmed":
                        record["error_confirmation"] = ("confirmed" if record["validation"]["status"] == "accept"
                                                        else "conditional_on_input_validity")
                        if record["status"] == "semantic_unknown":
                            record["status"] = "output_mismatch"
                    else:
                        record["error_confirmation"] = "unconfirmed"
                    item = round_record(run.path, record)
                    item.update(comparison=record["comparison"], validation=record["validation"]["status"],
                                target_result=observation(run.path, record["sandbox"]) if "sandbox" in record else None,
                                reference_result=observation(run.path, reference) if reference else None)
                    if "duplicate_of" in record:
                        item["duplicate_of"] = record["duplicate_of"]
                    observations.append(item)
                    report["drafts"].append(record)
                    report["submission_jobs"] += record["submission_jobs"]
                    report["completed_executions"] += record["execution_count"] or 0
                    if record["execution_count"] is None:
                        report["execution_count"] = None
                    elif report["execution_count"] is not None:
                        report["execution_count"] += record["execution_count"]
                    if name == "knowledge_guided":
                        if "duplicate_of" in record:
                            run.knowledge.record(record, "duplicate", first_candidate_id=record["duplicate_of"])
                        else:
                            run.knowledge.record(record, record["status"], candidate_id=cid)
                    run.trace.event("candidate.register", {**record, "target_id": run.target_id}, {"candidate_id": cid})
                    save_json(run.path / record["result_path"], record)
                snapshot = {"round": number, "strategy": name, "records": observations, "local_trials": trials}
                report["feedback_calls"] += 1
                try:
                    comment = run.agents.round_feedback(run.statement, run.source, number, snapshot)
                    reply = {"status": "ok", "comment": comment}
                except (ProviderError, ResponseError) as exc:
                    reply = {"status": "unavailable", "reason": str(exc)[:256],
                             "comment": "Use the recorded outcomes to test another legal branch or boundary."}
                exchange = {**snapshot, "feedback": reply}
                report["exchanges"].append(exchange)
                feedback[name] = exchange
                run.trace.event("round.feedback", {"round": number, "strategy": name}, exchange)
            report.update(unique_inputs=len(seen), ordinary_builds=sum(len(r.builds) for r in runners.values()))
            run.trace.event("round.end", {"round": number}, info)
            run.checkpoint()
    return "max_rounds"
