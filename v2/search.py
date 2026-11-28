"""Round-local experimentation on contest programs and byte-bound judge evidence."""
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from itertools import zip_longest
import re
from threading import Lock
import time

from .corpus import digest
from .generation import candidate_card, feedback_snapshot, round_record, stream_view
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
        self.repeat_streak = 0

    def execute(self, program, source, language, data, directory):
        directory.mkdir(parents=True, exist_ok=True)
        key = (program, language, source)
        if key not in self.builds:
            build_dir = self.root / "builds" / str(len(self.builds))
            build_dir.mkdir(parents=True)
            self.builds[key] = self.box.compile_program(source, build_dir, language=language)
        started = time.time()
        result = self.box.execute_program(self.builds[key], data, self.run.limits, directory)
        result["input_sha256"] = digest(data)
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

    def evaluate(self, data, directory, context):
        """Both the screening runner and the independent judge use the same execution contract."""
        run = self.run
        directory.mkdir(parents=True, exist_ok=True)
        relative = directory.relative_to(run.path).as_posix()
        sha = digest(data)
        (directory / "input").write_bytes(data)
        record = {**context, "path": relative + "/input", "result_path": relative + "/result.json",
                  "sha256": sha, "bytes": len(data), "artifacts": {}, "reference": None,
                  "validation": {"status": "skipped", "reason": "disabled"},
                  "output_check": {"status": "skipped", "reason": "submission did not run"},
                  "submission": {"status": "skipped", "reason": "disabled"},
                  "execution_count": 0, "submission_jobs": 0, "status": "unexecuted"}
        if "input" in run.validators:
            check = self.box.validate_input(run.validators["input"]["code"], data)
            run.trace.event("input.check", {"role": self.name, "sha256": sha}, check)
            record["validation"] = check
            if check["status"] != "accept":
                record.update(status="input_rejected" if check["status"] == "reject" else "validator_failure",
                              submission={"status": "skipped", "reason": check.get("rule") or check["status"]})
        if run.config["modules"]["submission"] and record["status"] == "unexecuted":
            record.update(status="interrupted", execution_count=None, submission_jobs=1,
                          submission={"status": "dispatching"})
            save_json(directory / "result.json", record)
            try:
                result = self.execute(run.target_id, run.source, run.language, data, directory)
            except KeyboardInterrupt:
                result = {"status": "interrupted", "artifacts": {}, "execution_count": None,
                          "input_sha256": sha, "reason": "dispatch interrupted"}
            status = result["status"]
            record.update(sandbox=result, execution_count=result["execution_count"], artifacts=result["artifacts"],
                          submission={"status": status}, status="semantic_unknown" if status == "normal" else status)
            if status == "normal" and "output" in run.validators:
                output = stream_path(run.path, result, "program.output").read_bytes()
                check = self.box.validate(run.validators["output"]["code"], data, output)
                run.trace.event("output.check", {"role": self.name, "input_sha256": sha}, check)
                record["output_check"] = check
                if check["status"] != "accept":
                    record["status"] = "structural_failure" if check["status"] == "reject" else "validator_failure"
            elif status == "normal":
                record["output_check"]["reason"] = "disabled"
            if run.reference is not None:
                record["reference"] = self.execute("reference", run.reference, run.reference_language,
                                                   data, directory / "reference")
            peer = context.get("peer_id")
            if self.name == "differential" and peer in run.peers:
                other = run.peers[peer]
                record["peer"] = self.execute(peer, other["source"], other["language"], data, directory / "peer")
        record["comparison"] = compare(run.path, record, record["reference"], run.comparison)
        if self.name != "judge" and record["comparison"]["verdict"] == "confirmed":
            record["comparison"]["verdict"] = "difference"
        record["error_confirmation"] = "unconfirmed"
        save_json(directory / "result.json", record)
        return record


def eligible(record):
    return record["validation"]["status"] in ("accept", "skipped") and record["status"] != "validator_failure"


def summary(run, record):
    item = round_record(run.path, record)
    item.update(sha256=record["sha256"], comparison=record["comparison"], validation=record["validation"]["status"])
    for key, field in (("sandbox", "target_result"), ("reference", "reference_result")):
        item[field] = observation(run.path, record[key]) if record.get(key) else None
    return item


class Search:
    def __init__(self, run, corpus):
        self.run, self.corpus = run, corpus
        self.cfg = run.config["generation"]
        self.report = run.report
        self.lock = Lock()
        self.seen = {}
        self.history = []
        self.nominations = []
        self.batches = {}
        self.ideas, self.cached, self.completed = corpus.snapshot()
        self.report.update(exchanges=[], local_attempts=0, local_runs=0, reference_jobs=0, cache_inputs=0,
                           new_unique_inputs=0, duplicates=0, judge_checks=[], final_check=None,
                           generator_calls=0, expected_exchanges=0)

    def count_job(self, record):
        report = self.report
        report["submission_jobs"] += record["submission_jobs"]
        report["reference_jobs"] += int(record["reference"] is not None)
        count = record["execution_count"]
        report["completed_executions"] += count or 0
        if count is None or report["execution_count"] is None:
            report["execution_count"] = None
        else:
            report["execution_count"] += count

    def probe(self, runner, idea, data, directory, index, source, context):
        sha = digest(data)
        with self.lock:
            future = self.seen.get(sha)
            if future is None:
                if source == "generated" and len(runner.inputs) >= self.cfg["max_unique_inputs"]:
                    return None, "unique_input_budget"
                runner.inputs.add(sha)
                future = self.seen[sha] = Future()
                cid = f"c{len(self.seen):04}"
                owner = True
            else:
                self.report["duplicates"] += 1
                owner = False
        if owner:
            try:
                input_path = self.corpus.save_input(data)
                record = runner.evaluate(data, directory, {**context, "candidate_id": cid, "source": source,
                                         "hypothesis_id": idea["hypothesis_id"], "hypothesis": idea["hypothesis"]})
                observed = summary(self.run, record)
                with self.lock:
                    self.count_job(record)
                    self.report["cache_inputs" if source == "cache" else "new_unique_inputs"] += 1
                    self.report["unique_inputs"] = len(self.seen)
                    self.report["local_runs"] += int("sandbox" in record) + int("peer" in record)
                    self.report["drafts"].append(record)
                    self.history.append(observed)
                future.set_result(record)
            except BaseException as exc:
                future.set_exception(exc)
                raise
            self.run.trace.event("candidate.register", record, {"candidate_id": cid})
        else:
            record = future.result()
            input_path = "inputs/" + sha
            self.run.trace.event("candidate.duplicate", context, {"first_candidate_id": record["candidate_id"]})
        self.corpus.append("input", hypothesis_id=idea["hypothesis_id"], index=index, input=input_path, sha256=sha,
                           duplicate=not owner, validation=record["validation"]["status"],
                           comparison=record["comparison"], result=f"runs/{self.run.path.name}/{record['result_path']}")
        return record, "checked" if owner else "duplicate"

    def series(self, runner, idea, recipe, directory, context, source, indices):
        cfg = self.cfg
        deadline = time.monotonic() + cfg["batch_seconds"]
        total = 0
        trial = {"hypothesis": idea["hypothesis"], "call_id": context["call_id"], "received": 0, "duplicates": 0,
                 "matches": [], "differences": [], "other": [], "materializations": []}
        records = []
        for index in indices:
            remaining = deadline - time.monotonic()
            if total >= cfg["batch_bytes"]:
                trial["status"] = "batch_byte_budget"
                break
            if remaining <= 0:
                trial["status"] = "batch_time_budget"
                break
            part = directory / str(index)
            part.mkdir(parents=True, exist_ok=True)
            if "generator_code" in recipe:
                code = recipe["generator_code"]
                if recipe.get("parameterized"):
                    code = (f"case_index = {index}\ncase_count = {recipe['case_count']}\nseed = {recipe['seed']}\n" + code)
                result, data = runner.box.materialize(code, part, remaining_seconds=remaining,
                                                      remaining_bytes=cfg["batch_bytes"] - total)
                save_json(part / "materialization.json", result)
                path = (part / "materialization.json").relative_to(self.run.path).as_posix()
                trial["materializations"].append({"result_path": path, "status": result["status"], "index": index})
                self.run.trace.event("stress.materialize", {**context, "index": index}, result)
                if data is None:
                    trial["generator_stderr"] = stream_view(part / "generator.stderr", False, 384)
                    trial["status"] = "materialization_failed"
                    break
            else:
                data = recipe["input"].encode()
            total += len(data)
            trial["received"] += 1
            if total > cfg["batch_bytes"]:
                trial["status"] = "batch_byte_budget"
                break
            if time.monotonic() >= deadline:
                trial["status"] = "batch_time_budget"
                break
            record, outcome = self.probe(runner, idea, data, part, index, source, context)
            if record is None:
                self.corpus.append("pending_input", hypothesis_id=idea["hypothesis_id"], index=index,
                                   input=self.corpus.save_input(data), sha256=digest(data), reason=outcome)
                trial["status"] = outcome
                break
            self.add_trial_result(trial, record, outcome)
            records.append(record)
            if source == "cache" and self.verify_difference(record):
                break
        self.corpus.append("attempt", hypothesis_id=idea["hypothesis_id"], trial=trial)
        with self.lock:
            for materialization in trial["materializations"]:
                self.report["materializations"].append({**context, **materialization})
            self.report["python_jobs"] += len(trial["materializations"])
        return trial, records

    def add_trial_result(self, trial, record, outcome):
        cid = record["candidate_id"]
        trial["status"] = record["status"]
        trial["duplicates"] += int(outcome == "duplicate")
        comparison = record["comparison"]
        if comparison["verdict"] == "match":
            trial["matches"].append(cid)
        elif comparison["verdict"] == "difference":
            trial["differences"].append({"candidate_id": cid, **comparison})
        else:
            trial["other"].append({"candidate_id": cid, **comparison})
        for key, label in (("sandbox", "target"), ("reference", "reference"), ("peer", "peer")):
            if record.get(key):
                trial[label] = observation(self.run.path, record[key])
        if record["validation"]["status"] == "reject":
            trial["validation"] = record["validation"]

    def explore(self, runner, number, feedback):
        run, cfg = self.run, self.cfg
        trials, records = [], []
        parent = None
        repairs = 0
        for step in range(1, cfg["local_attempts"] + run.config["repairs"]["input"] + 1):
            if step - repairs > cfg["local_attempts"] or runner.repeat_streak >= cfg["duplicate_attempts"]:
                break
            name = runner.name
            call = f"{name}-{number}-{step}"
            context = {"strategy": name, "round": number, "local_attempt": step, "call_id": call}
            with self.lock:
                history = feedback_snapshot(self.history, [], budget=32768)
                ideas = feedback_snapshot([], self.idea_context, budget=32768)
            evidence = {"Reference source": run.reference, "Target ID": run.target_id,
                        "Reference execution": "automatic on proposed inputs" if run.reference is not None else "unavailable",
                        "Prior round feedback": feedback, "Local attempts": trials, "All strategy observations": history,
                        "Problem hypotheses": ideas,
                        "Batch limits": {key: cfg[key] for key in ("batch_size", "batch_bytes", "batch_seconds")},
                        "Remaining local attempts including this one": cfg["local_attempts"] - step + repairs + 1}
            if name == "differential":
                evidence["Peer submissions"] = run.peers
            drafts, disposition = run.ask(name, context, evidence, 1, parent)
            if not drafts:
                trials.append({"status": disposition})
                break
            draft, = drafts
            if draft.get("selected_candidate_id"):
                cid = draft["selected_candidate_id"]
                offered = {d["candidate_id"] for t in trials for d in t.get("differences", [])}
                offered.update(d["candidate_id"] for d in history["records"]
                               if d.get("comparison", {}).get("verdict") == "difference")
                if cid in offered:
                    with self.lock:
                        self.nominations.append(cid)
                trials.append({"status": "selected" if cid in offered else "unknown_selection", "candidate_id": cid})
                break
            directory = runner.root / f"round-{number}" / str(step)
            directory.mkdir(parents=True)
            recipe = {}
            if draft.get("generator_code") is not None:
                recipe = dict(generator_code=draft["generator_code"], case_count=draft.get("case_count") or 1,
                              seed=draft.get("seed") or 0, parameterized=draft.get("case_count") is not None
                              or draft.get("seed") is not None)
                script = directory / "generate_input.py"
                script.write_bytes(recipe["generator_code"].encode())
                context["generator"] = script.relative_to(run.path).as_posix()
            elif draft.get("input") is not None:
                recipe["input"] = draft["input"]
            context.update({key: draft[key] for key in ("pattern_id", "recipe_id", "diagnostic_id", "peer_id",
                                                        "target") if key in draft}, draft_id=call)
            idea = dict(hypothesis_id=run.path.name + "/" + call, hypothesis=draft["hypothesis"], strategy=name,
                        iteration=number, call_id=call, recipe=recipe if "generator_code" in recipe else None)
            if "input" in recipe:
                data = recipe["input"].encode()
                idea.update(input=self.corpus.save_input(data), sha256=digest(data))
            self.corpus.append("hypothesis", **idea)
            with self.lock:
                self.idea_context.append({"strategy": name, "target_id": run.target_id, "hypothesis": idea["hypothesis"]})
            if not recipe:
                self.corpus.append("attempt", hypothesis_id=idea["hypothesis_id"], trial={"status": "idea_only"})
                trials.append({"status": "idea_only", "hypothesis": idea["hypothesis"]})
                continue
            indices = range(min(recipe.get("case_count", 1), cfg["batch_size"]))
            trial, items = self.series(runner, idea, recipe, directory, context, "generated", indices)
            if recipe.get("parameterized"):
                batch = {k: trial[k] for k in ("received", "duplicates", "matches", "differences", "other")}
                with self.lock:
                    self.batches[call] = batch
            trials.append(trial)
            records.extend(items)
            runner.repeat_streak = runner.repeat_streak + 1 if items and trial["duplicates"] == len(items) else 0
            for item in items:
                if name == "knowledge_guided":
                    duplicate = item["draft_id"] != call
                    run.knowledge.record({**context, **draft}, "duplicate" if duplicate else item["status"],
                                         **{"first_candidate_id" if duplicate else "candidate_id": item["candidate_id"]})
            parent = None
            if trial.get("status") == "unique_input_budget":
                break
            if items and items[-1]["status"] == "input_rejected":
                if repairs >= run.config["repairs"]["input"]:
                    break
                parent = dict(context, path=items[-1]["path"], validation=items[-1]["validation"],
                              hypothesis=draft["hypothesis"])
                repairs += 1
        return trials, records

    def verify_difference(self, record):
        return record["comparison"]["verdict"] == "difference" and "final_check" not in record and self.verify(record)

    def verify(self, record, *, allow_proposal=False):
        run = self.run
        cid = record["candidate_id"]
        data = self.corpus.read_input(record["sha256"])
        run.stage("selection", "started", candidate_id=cid)
        check = self.judge.evaluate(data, self.judge.root / cid, {"candidate_id": cid, "sha256": record["sha256"]})
        self.count_job(check)
        verified = check["comparison"]["verdict"] == "confirmed"
        if verified:
            check["error_confirmation"] = ("confirmed" if check["validation"]["status"] == "accept"
                                           else "conditional_on_input_validity")
            if check["status"] == "semantic_unknown":
                check["status"] = "output_mismatch"
        save_json(run.path / check["result_path"], check)
        record["final_check"] = check
        self.report["judge_checks"].append(dict(candidate_id=cid, result_path=check["result_path"],
                                                comparison=check["comparison"], validation=check["validation"]))
        self.corpus.append("judge", hypothesis_id=record["hypothesis_id"], sha256=record["sha256"],
                           verdict=check["comparison"]["verdict"], result=f"runs/{run.path.name}/{check['result_path']}")
        run.trace.event("judge.verify", {"candidate_id": cid, "sha256": record["sha256"]}, check["comparison"])
        save_json(run.path / record["result_path"], record)
        if verified or (allow_proposal and eligible(check)):
            self.report.update(selected_candidate_id=cid, final_check=check, selected_source=record["source"])
            return True
        with self.lock:
            self.history.append({"candidate_id": cid, "hypothesis": record["hypothesis"],
                                 "final_check": check["comparison"], "validation": check["validation"]})
        run.stage("selection", "pending", reason="final check did not confirm candidate")
        return False

    @staticmethod
    def cache_context(idea, call):
        return {"strategy": "cache", "round": 0, "call_id": call, "draft_id": idea["hypothesis_id"],
                "origin_target_id": idea["target_id"], "origin_strategy": idea["strategy"],
                "origin_run_id": idea["run_id"]}

    def replay(self, stack):
        run = self.run
        self.idea_context = [{**{key: idea[key] for key in ("hypothesis", "target_id", "strategy")},
                              "input_hashes": list(idea.get("input_hashes", ()))[:self.cfg["batch_size"]],
                              "last_attempt": idea.get("last_attempt")} for idea in self.ideas.values()]
        if not self.cached and not any(i["recipe"] for i in self.ideas.values()):
            return False
        runner = RoleRunner(run, "cache", stack)
        for sha, key in self.cached:
            idea = self.ideas[key]
            context = self.cache_context(idea, "cache-" + sha)
            data = self.corpus.read_input(sha)
            record, _ = self.probe(runner, idea, data, runner.root / sha, None, "cache", context)
            if self.verify_difference(record):
                return True
        for key, idea in self.ideas.items():
            recipe = idea["recipe"]
            if not recipe:
                continue
            indices = [i for i in range(min(recipe["case_count"], self.cfg["batch_size"]))
                       if i not in self.completed.get(key, ())]
            if indices:
                context = self.cache_context(idea, "recipe-" + key)
                self.series(runner, idea, recipe, runner.root / key, context, "cache", indices)
                if self.report["selected_candidate_id"]:
                    return True
        return False

    def choose(self, candidates, *, allow_proposal=False):
        run = self.run
        while candidates:
            cards = []
            presented = set()
            for item in candidates.values():
                call = item["call_id"]
                if call in self.batches:
                    card = {**summary(run, item), "series_call_id": call}
                    if call not in presented:
                        card["series"] = self.batches[call]
                        presented.add(call)
                    cards.append(card)
                else:
                    cards.append(dict(candidate_card(run.path, item), comparison=item["comparison"],
                                      reference_result=observation(run.path, item["reference"]) if item["reference"] else None))
            run.stage("selection", "started")
            self.report["judge_calls"] += 1
            cid = run.agents.select(run.statement, run.source, cards)
            if cid not in candidates:
                raise ResponseError("Judge selected an unknown candidate")
            if self.verify(candidates.pop(cid), allow_proposal=allow_proposal):
                return True
        return False

    def search(self):
        run, report, cfg = self.run, self.report, self.cfg
        with ExitStack() as stack:
            self.judge = RoleRunner(run, "judge", stack)
            if self.replay(stack):
                return "cache_confirmed"
            active = run.prepare_strategies()
            if not active:
                return next((v["reason"] for k, v in report["strategies"].items() if cfg["strategies"][k]),
                            "all_strategies_disabled")
            runners = {name: RoleRunner(run, name, stack) for name in active}
            feedback = {name: {"records": [], "comments": []} for name in active}
            report["expected_exchanges"] = len(active) * cfg["max_rounds"]
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(active)))
            for number in range(1, cfg["max_rounds"] + 1):
                info = {"round": number, "calls": list(active)}
                report["rounds"].append(info)
                run.trace.event("round.start", info, {})
                futures = {name: pool.submit(self.explore, runners[name], number, feedback[name]) for name in active}
                results = {name: future.result() for name, future in futures.items()}
                for name, (trials, records) in results.items():
                    report["local_attempts"] += len(trials)
                    observations = [summary(run, item) for item in records]
                    snapshot = {"round": number, "strategy": name, "records": observations, "local_trials": trials}
                    report["feedback_calls"] += 1
                    try:
                        reply = {"status": "ok", "comment": run.agents.round_feedback(run.statement, run.source, number, snapshot)}
                    except (ProviderError, ResponseError) as exc:
                        reply = {"status": "unavailable", "reason": str(exc)[:256],
                                 "comment": "Use the recorded outcomes to test another legal branch or boundary."}
                    exchange = {**snapshot, "feedback": reply}
                    report["exchanges"].append(exchange)
                    feedback[name] = exchange
                    run.trace.event("round.feedback", {"round": number, "strategy": name}, exchange)
                report["ordinary_builds"] = sum(len(r.builds) for r in runners.values())
                report["drafts"].sort(key=lambda item: int(item["candidate_id"][1:]))
                run.trace.event("round.end", {"round": number}, info)
                screened = {d["candidate_id"]: d for d in report["drafts"]
                            if d["comparison"]["verdict"] == "difference" and "final_check" not in d}
                for cid in self.nominations:
                    if cid in screened and self.verify(screened.pop(cid)):
                        return "judge_confirmed"
                self.nominations.clear()
                if self.choose(screened):
                    return "judge_confirmed"
                run.checkpoint()
            # Preserve proposal-only operation when the task has no usable comparison oracle.
            if run.reference is None or run.comparison == "unknown" or not run.config["modules"]["submission"]:
                self.choose({d["candidate_id"]: d for d in report["drafts"] if eligible(d) and "final_check" not in d}, allow_proposal=True)
        return "max_rounds"
