"""Compare frozen baseline and augmented test suites on paired submissions."""

import json
import logging
import time
from uuid import uuid4

from data_pilot.metrics import summarize
from generation import BudgetStop, CalibrationError, Probe
from generation.engine import FAILURES
from generation.ledger import digest
from generation.transport import ModelError
from judge import CompileError, Judge, JudgeError, output, run


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def calibrate(engine, j, ctx):
    task = j.task
    official = {v["input"]: v["output"] for v in task["tests"]}
    for kind in ("validator", "checker"):
        if not task.get(kind):
            continue
        custom = task.get("calibration", {}).get(kind)
        if custom:

            def probes(rows):
                return [
                    Probe(tuple(p["args"]), p["expected"], p["label"], p["provenance"])
                    for p in rows
                ]

            training, holdout = probes(custom["training"]), probes(custom["holdout"])
        else:
            probes = []
            for text, answer in list(official.items())[:2]:
                args = (text,) if kind == "validator" else (text, answer)
                probes.append(Probe(args, True, digest(args), "stored official test"))
            if len(probes) < 2:
                raise CalibrationError("supply distinct training and holdout probes")
            training, holdout = probes[:1], probes[1:]
            supplemental = task.get("negative_probes", {}).get(kind, {})
            for split, target in (("training", training), ("holdout", holdout)):
                for p in supplemental.get(split, []):
                    args = tuple(
                        (
                            task["tests"][a["test_index"]]["input"]
                            if isinstance(a, dict)
                            else a
                        )
                        for a in p["args"]
                    )
                    target.append(
                        Probe(args, p["expected"], p["label"], p["provenance"])
                    )

        def build(src):
            setattr(j, kind, j.compile(src))
            if kind == "validator":
                return j.valid

            def check(text, answer):
                expected = official.get(text)
                if expected is None:
                    expected = output(run(j.reference, text, **j.limits))
                return j.accepts(text, answer.encode(), expected.encode())

            return check

        result = engine.calibrate(
            kind=kind,
            problem_id=task["id"],
            context_id=ctx,
            statement=task["description"],
            source=task[kind],
            build=build,
            training=training,
            holdout=holdout,
        )
        ctx = digest([ctx, kind, result.source])
    return ctx


def suite(ledger, ctx, j, sol, tests, augmented=False):
    try:
        program = j.compile(sol["code"])
    except CompileError as e:
        return "fail", {"verdict": "CE", "detail": str(e)[:300]}
    for test in tests:
        text = test["input"]
        key = digest(["suite", ctx, sol["id"], test, augmented])
        with ledger.trace_scope(candidate_id=digest(text)):
            started = time.monotonic()
            result = ledger.saved(key)
            cached = result is not None
            if not cached:
                result = j.check(program, text, test.get("output"))
                if augmented and result["verdict"] in FAILURES:
                    repeat = j.check(program, text)
                    if repeat["verdict"] != result["verdict"]:
                        result = {
                            "verdict": "JUDGE_ERROR",
                            "detail": "unreproduced failure",
                            "runs": [result, repeat],
                        }
                if result["verdict"] not in ("JUDGE_ERROR", "INVALID"):
                    ledger.save(key, result)
            ledger.event(
                "suite_check",
                "cache_hit" if cached else result["verdict"],
                started=started,
                verdict=result["verdict"],
            )
        if result["verdict"] != "AC":
            return ("fail" if result["verdict"] in FAILURES else "infra"), result
    return "pass", {}


class Benchmark:
    def __init__(self, tasks, engine, directory, identity, *, judge_factory=None):
        self.tasks = tasks
        self.engine = engine
        self.ledger = engine.ledger
        self.directory = directory
        self.identity = identity
        self.context = digest(identity)
        self.judge_factory = judge_factory or self.make_judge
        self.rows = {}
        self.errors = []
        self.stop = None
        self.stop_category = None
        self.augmented = {}
        self.valid_counts = []
        self.generation_reasons = {}
        self.started = time.monotonic()
        for task in tasks:
            for label in ("correct", "incorrect"):
                for solution in task[label]:
                    pid, sid = task["id"], solution["id"]
                    self.rows[pid, sid] = {
                        "problem_id": pid,
                        "id": sid,
                        "label": label,
                        "before": "pending",
                        "after": "pending",
                        "targeted": False,
                        "confirmed": False,
                    }

    def make_judge(self, task):
        return Judge(task, observe=self.ledger.event)

    def pair_scope(self, problem_id, solution_id, phase):
        return self.ledger.trace_scope(
            problem_id=problem_id,
            solution_id=solution_id,
            pair_id=digest([problem_id, solution_id]),
            phase=phase,
        )

    def write_report(self):
        report = {
            "identity": self.identity,
            "invocation_seconds": round(time.monotonic() - self.started, 2),
            "first_started_unix": self.first_started_at,
            "elapsed_since_first_seconds": round(
                time.time() - self.first_started_at, 2
            ),
            "usage": self.ledger.totals(),
            "stop": self.stop,
            "errors": self.errors,
            "metrics": summarize(self.rows.values(), self.valid_counts),
            "solutions": list(self.rows.values()),
            "counterexamples": {
                pid: list(inputs) for pid, inputs in self.augmented.items()
            },
        }
        report["run_id"] = self.run_id
        write_json(self.directory / "report.json", report)

    def run(self):
        previous = self.ledger.saved("start")
        first = self.ledger.save(
            "start", {"at": time.time(), "identity": self.identity}
        )
        if first["identity"] != self.identity:
            raise ValueError("checkpoint identity mismatch")
        self.first_started_at = first["at"]
        self.run_id = digest([first["identity"], first["at"]])[:20]
        invocation_id = uuid4().hex
        logger = logging.Logger("benchmark")
        handler = logging.FileHandler(self.directory / "runner.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        stage = "resumed" if previous is not None else "started"
        try:
            with self.ledger.trace_scope(
                run_id=self.run_id, invocation_id=invocation_id
            ):
                self.ledger.event("run", stage)
                logger.info(
                    "run=%s invocation=%s %s", self.run_id, invocation_id, stage
                )
                try:
                    self.run_tasks()
                except BaseException as error:
                    self.ledger.event(
                        "run",
                        "interrupted",
                        started=self.started,
                        error_type=type(error).__name__,
                    )
                    logger.error(
                        "run=%s interrupted error_type=%s",
                        self.run_id,
                        type(error).__name__,
                    )
                    raise
                else:
                    status = "stopped" if self.stop is not None else "completed"
                    self.ledger.event("run", status, started=self.started)
                    for error in self.errors:
                        logger.warning(
                            "task=%s solution=%s phase=%s",
                            error.get("task"),
                            error.get("id"),
                            error.get("phase", "rejudge"),
                        )
                    logger.info(
                        "run=%s %s stop=%s pairs=%d issues=%d",
                        self.run_id,
                        status,
                        self.stop_category,
                        len(self.rows),
                        len(self.errors),
                    )
        finally:
            handler.close()
            self.ledger.export_trace(self.directory / "trace.jsonl")

    def run_tasks(self):
        write_json(
            self.directory / "manifest.json",
            {
                "trace_schema_version": 1,
                "run_id": self.run_id,
                "variant": "pilot",
                "identity": self.identity,
                "pairs": [
                    {
                        "problem_id": pid,
                        "solution_id": sid,
                        "pair_id": digest([pid, sid]),
                        "label": row["label"],
                    }
                    for (pid, sid), row in self.rows.items()
                ],
            },
        )
        prepared = []
        for task in self.tasks:
            with self.ledger.trace_scope(problem_id=task["id"], phase="prepare"):
                started = time.monotonic()
                pair = self.prepare(task)
                self.ledger.event(
                    "prepare",
                    "ok" if pair is not None else "unavailable",
                    started=started,
                    reason=self.stop_category,
                )
            if self.stop is not None:
                break
            if pair is not None:
                judge, context = pair
                self.baseline(task, judge, context)
                prepared.append((task, judge, context))
                self.write_report()

        for task, judge, context in prepared:
            self.generate(task, judge, context)
            inputs = self.collect(task, context)
            self.rejudge(task, judge, context, inputs)
            self.write_report()
        for (pid, sid), row in self.rows.items():
            with self.pair_scope(pid, sid, "result"):
                self.ledger.event(
                    "pair_result",
                    row["after"],
                    confirmed=row["confirmed"],
                    targeted=row["targeted"],
                    baseline=row["before"],
                    reason=self.pair_result_reason(row),
                )
        self.write_report()

    def pair_result_reason(self, row):
        if row["confirmed"]:
            return "confirmed"
        if row["after"] == "infra":
            return "infrastructure"
        reason = self.generation_reasons.get((row["problem_id"], row["id"]))
        if reason is not None:
            return reason
        if (
            not row["targeted"]
            and row["label"] == "incorrect"
            and row["before"] in {"pending", "pass"}
            and self.stop_category
        ):
            return self.stop_category
        if row["targeted"]:
            return "no_confirmed_candidate"
        return "baseline_failed" if row["before"] == "fail" else "not_targeted"

    def prepare(self, task):
        pid = task["id"]
        try:
            judge = self.judge_factory(task)
            context = calibrate(self.engine, judge, digest([self.context, task]))
        except (BudgetStop, ModelError) as error:
            self.stop = str(error)
            self.stop_category = (
                "budget_stop" if isinstance(error, BudgetStop) else "model_error"
            )
            self.errors.append(
                {"task": pid, "phase": "calibration", "detail": self.stop}
            )
        except (JudgeError, OSError, CalibrationError, ValueError) as error:
            self.errors.append(
                {"task": pid, "phase": "prepare", "detail": str(error)[:500]}
            )
            for solution in task["correct"] + task["incorrect"]:
                row = self.rows[pid, solution["id"]]
                row["before"] = row["after"] = "infra"
        else:
            return judge, context
        return None

    def baseline(self, task, judge, context):
        for solution in task["correct"] + task["incorrect"]:
            row = self.rows[task["id"], solution["id"]]
            with self.pair_scope(task["id"], solution["id"], "baseline"):
                started = time.monotonic()
                try:
                    status, detail = suite(
                        self.ledger, context, judge, solution, task["tests"]
                    )
                except (OSError, ValueError, JudgeError) as error:
                    status, detail = "infra", {"detail": str(error)[:300]}
                row["before"] = status
                if status != "pass":
                    row["after"] = status
                    row["baseline_detail"] = detail
                self.ledger.event(
                    "baseline", status, started=started, verdict=detail.get("verdict")
                )

    def generate(self, task, judge, context):
        pid = task["id"]
        for solution in task["incorrect"]:
            if self.stop:
                break
            sid = solution["id"]
            if self.rows[pid, sid]["before"] != "pass":
                continue
            with self.pair_scope(pid, sid, "generation"):
                started = time.monotonic()
                try:
                    target = judge.compile(solution["code"])
                    self.engine.run(
                        problem_id=pid,
                        solution_id=sid,
                        context_id=context,
                        statement=task["description"],
                        source=solution["code"],
                        evaluate=lambda text: judge.check(target, text),
                        run_generator=lambda source: output(
                            run(judge.compile(source), "")
                        ),
                    )
                except (BudgetStop, ModelError) as error:
                    self.stop = str(error)
                    self.stop_category = (
                        "budget_stop"
                        if isinstance(error, BudgetStop)
                        else "model_error"
                    )
                    self.generation_reasons[pid, sid] = self.stop_category
                    self.ledger.event("generation", self.stop_category, started=started)
                except (JudgeError, OSError, ValueError) as error:
                    self.generation_reasons[pid, sid] = "infrastructure"
                    self.ledger.event(
                        "generation",
                        "error",
                        started=started,
                        error_type=type(error).__name__,
                    )
                    self.errors.append(
                        {
                            "task": pid,
                            "id": sid,
                            "phase": "generation",
                            "detail": str(error)[:300],
                        }
                    )
                else:
                    self.ledger.event("generation", "completed", started=started)

    def collect(self, task, context):
        # Include committed assessments even after a crash or a budget stop.
        pid = task["id"]
        inputs = {}
        for solution in task["incorrect"]:
            sid = solution["id"]
            row = self.rows[pid, sid]
            scope = self.engine.scope(
                context, pid, sid, solution["code"], task["description"]
            )
            row["targeted"] = self.ledger.has_requests(scope)
            proposals = []
            validations = {}
            verdicts = set()
            parse_errors = False
            for record in self.ledger.assessments(scope):
                if "input" not in record:
                    proposals.extend(record.get("proposal_hashes", []))
                    if record.get("issues"):
                        parse_errors |= any(
                            "failed JSON schema" in issue for issue in record["issues"]
                        )
                        self.errors.append(
                            {
                                "task": pid,
                                "id": sid,
                                "phase": "generation",
                                "issues": record["issues"],
                            }
                        )
                    continue
                text = record["input"]
                verdicts.add(record["verdict"])
                valid = record["valid_input"]
                validations[digest(text)] = {
                    True: "valid",
                    False: "invalid",
                    None: "infra",
                }[valid]
                if record["verdict"] in ("JUDGE_ERROR", "UNSTABLE"):
                    self.errors.append(
                        {
                            "task": pid,
                            "id": sid,
                            "phase": "assessment",
                            "detail": record["runs"],
                        }
                    )
                if record["confirmed"]:
                    row["confirmed"] = True
                    row["after"] = "fail"
                    self.augmented.setdefault(pid, {})[text] = True
                if record["verdict"] == "AC" or record["confirmed"]:
                    inputs[text] = True
            self.valid_counts.extend(
                validations.get(key, "pending") for key in proposals
            )
            reason = None
            if verdicts & {"JUDGE_ERROR", "UNSTABLE"}:
                reason = "judge_error_or_unstable"
            elif verdicts == {"INVALID"}:
                reason = "invalid_candidates"
            elif verdicts == {"AC"}:
                reason = "all_candidates_accepted"
            elif parse_errors and not verdicts:
                reason = "invalid_model_response"
            if reason is not None:
                self.generation_reasons.setdefault((pid, sid), reason)
        return inputs

    def rejudge(self, task, judge, context, inputs):
        pid = task["id"]
        for solution in task["correct"] + task["incorrect"]:
            sid = solution["id"]
            row = self.rows[pid, sid]
            if row["before"] != "pass" or row["confirmed"]:
                continue
            with self.pair_scope(pid, sid, "rejudge"):
                started = time.monotonic()
                try:
                    tests = ({"input": text} for text in inputs)
                    row["after"], detail = suite(
                        self.ledger,
                        context,
                        judge,
                        solution,
                        tests,
                        augmented=True,
                    )
                    if detail:
                        row["after_detail"] = detail
                except (OSError, ValueError, JudgeError) as error:
                    row["after"] = "infra"
                    self.errors.append(
                        {"task": pid, "id": sid, "detail": str(error)[:300]}
                    )
                self.ledger.event("rejudged", row["after"], started=started)
