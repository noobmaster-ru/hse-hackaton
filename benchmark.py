"""Compare frozen baseline and augmented test suites on paired submissions."""

import json
import time

from data_pilot.metrics import summarize
from generation import BudgetStop, CalibrationError, Probe
from generation.engine import FAILURES
from generation.ledger import digest
from generation.transport import ModelError
from judge import CompileError, Judge, JudgeError, output, run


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
        result = ledger.saved(key)
        if not result:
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
        if result["verdict"] != "AC":
            return ("fail" if result["verdict"] in FAILURES else "infra"), result
    return "pass", {}


class Benchmark:
    def __init__(self, tasks, engine, directory, identity, *, judge_factory=Judge):
        self.tasks = tasks
        self.engine = engine
        self.ledger = engine.ledger
        self.directory = directory
        self.identity = identity
        self.context = digest(identity)
        self.judge_factory = judge_factory
        self.rows = {}
        self.errors = []
        self.stop = None
        self.augmented = {}
        self.valid_counts = []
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
        path = self.directory / "report.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temp.replace(path)

    def run(self):
        first = self.ledger.save(
            "start", {"at": time.time(), "identity": self.identity}
        )
        if first["identity"] != self.identity:
            raise ValueError("checkpoint identity mismatch")
        self.first_started_at = first["at"]
        prepared = []
        for task in self.tasks:
            pair = self.prepare(task)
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
        self.write_report()

    def prepare(self, task):
        pid = task["id"]
        try:
            judge = self.judge_factory(task)
            context = calibrate(self.engine, judge, digest([self.context, task]))
        except (BudgetStop, ModelError) as error:
            self.stop = str(error)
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

    def generate(self, task, judge, context):
        pid = task["id"]
        for solution in task["incorrect"]:
            if self.stop:
                break
            sid = solution["id"]
            if self.rows[pid, sid]["before"] != "pass":
                continue
            try:
                target = judge.compile(solution["code"])
                self.engine.run(
                    problem_id=pid,
                    solution_id=sid,
                    context_id=context,
                    statement=task["description"],
                    source=solution["code"],
                    evaluate=lambda text: judge.check(target, text),
                    run_generator=lambda source: output(run(judge.compile(source), "")),
                )
            except (BudgetStop, ModelError) as error:
                self.stop = str(error)
            except (JudgeError, OSError, ValueError) as error:
                self.errors.append(
                    {
                        "task": pid,
                        "id": sid,
                        "phase": "generation",
                        "detail": str(error)[:300],
                    }
                )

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
            for record in self.ledger.assessments(scope):
                if "input" not in record:
                    proposals.extend(record.get("proposal_hashes", []))
                    if record.get("issues"):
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
        return inputs

    def rejudge(self, task, judge, context, inputs):
        pid = task["id"]
        for solution in task["correct"] + task["incorrect"]:
            sid = solution["id"]
            row = self.rows[pid, sid]
            if row["before"] != "pass" or row["confirmed"]:
                continue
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
                self.errors.append({"task": pid, "id": sid, "detail": str(error)[:300]})
