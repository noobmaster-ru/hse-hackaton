"""Task-scoped differential tests and verification of candidates with one checker."""
from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
import re
from itertools import islice, zip_longest
import time

from harness.runtime.sandbox import Docker, Failure, remaining
from .coverage import resources, summarize
from .execution import classify, perform, prepare, usable


FINDINGS = {"wrong_answer", "runtime_error", "time_limit", "memory_limit"}
VERIFIED = "locally_verified_under_generated_check"
PREVIEW_BYTES = 256
PREVIEW_TARGETS = 8


def preview(raw, truncated=False):
    return {"text": raw[:PREVIEW_BYTES].decode("utf-8", "backslashreplace"),
            "bytes": len(raw), "truncated": truncated or len(raw) > PREVIEW_BYTES}


def execution_preview(result):
    return {"execution_status": result.status, "resources": resources(result),
            "stdout": preview(result.stdout, bool(result.metrics.get("stdout_truncated"))),
            "stderr": preview(result.stderr, bool(result.metrics.get("stderr_truncated"))),
            **{key: result.metrics[key] for key in ("exit_code", "signal", "capture_incomplete")
               if key in result.metrics}}


class ExperimentEngine:
    def __init__(self, taskset, config, files, trace, *, max_cases=450, factory=Docker, deadline=None):
        self.task, self.files, self.trace = taskset, files, trace
        self.config, self.factory = config, factory
        self.started = time.monotonic()
        self.deadline = deadline if deadline is not None else float("inf")
        self.max_cases = max_cases
        self.stack = ExitStack()
        self.boxes = {}
        self.image_id = None
        self.by_digest = {}
        self.cases = {}
        self.candidates = {}
        self.attempts = Counter()
        self.checked = set()
        self.checker_sha256 = None
        self.checker_ready = False
        self.output_comparison = config.get("output_comparison", "tokens")
        self.counts = Counter()
        self.call_origin = None
        self.milestones = dict.fromkeys(("first_input", "first_candidate", "first_verification"))
        self.aliases = {sid: f"variant-{i}" for i, sid in enumerate(taskset.submissions, 1)}
        self.solutions = {}
        for sid in self.aliases:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", sid) or sid == "reference":
                raise ValueError("unsafe or reserved submission ID")
            self.solutions[sid] = {"status": "open", "observations": 0, "matches": 0, "raw_candidates": 0,
                                   "verification_attempts": 0}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return self.stack.__exit__(*exc)

    @property
    def context(self):
        def source(program):
            return {"language": program.language, "source": program.source.decode("utf-8")}
        return {"statement": self.task.statement.decode("utf-8"), "limits": self.task.limits,
                "output_comparison": self.output_comparison,
                "reference": source(self.task.reference), "submissions": {
                    self.aliases[sid]: source(program) for sid, program in self.task.submissions.items()}}

    @property
    def open_targets(self):
        return [self.aliases[sid] for sid, row in self.solutions.items() if row["status"] == "open"]

    @property
    def remaining_cases(self):
        return self.max_cases - len(self.cases)

    def pending(self, checker_hash=None):
        """Candidates still eligible for a given checker, ranked within each open target."""
        checker_hash = self.checker_sha256 if checker_hash is None else checker_hash
        groups = {}
        for cid, item in self.candidates.items():
            target = item["target"]
            if self.solutions[target]["status"] == "open" and (cid, checker_hash) not in self.checked:
                groups.setdefault(target, []).append(cid)

        def priority(cid):
            item = self.candidates[cid]
            status = item["status"]
            # Measured ordinary failures, substantive tokens, then possible row layout.
            return (status != "candidate_runtime_failure", status == "candidate_layout_difference",
                    self.cases[item["case_id"]]["stdin"]["bytes"], cid)

        return {target: sorted(groups[target], key=priority) for target in
                sorted(groups, key=lambda target: self.solutions[target]["verification_attempts"])}

    def recommended_ids(self, limit, checker_hash=None):
        # Round robin gives every open target in the group its first check before a second one.
        ranked = self.pending(checker_hash)
        order = (cid for group in zip_longest(*ranked.values()) for cid in group if cid is not None)
        return list(islice(order, limit))

    def state(self):
        pending = self.pending()
        selected, examples = {}, {}
        for target, ids in list(pending.items())[:PREVIEW_TARGETS]:
            cid = ids[0]
            item = self.candidates[cid]
            case = self.cases[item["case_id"]]
            alias = self.aliases[target]
            row = case["outcomes"].get(alias, {})
            rec = {"candidate_id": cid, "case_id": item["case_id"], "kind": item["status"],
                   "failure_type": item["failure_type"], "resources": row.get("resources", {})}
            if "stdout" in row:
                rec["submission_stdout"] = row["stdout"]
            if row.get("stderr", {}).get("bytes"):
                rec["submission_stderr"] = row["stderr"]
            selected[alias] = {"count": len(ids), "recommended": [rec]}
            examples[case["id"]] = {"stdin": case["stdin"], "reference_stdout": case["reference"]["stdout"]}
        verified = [self.aliases[sid] for sid, row in self.solutions.items() if row["status"] == "verified"]
        opened = self.open_targets
        visible = list(dict.fromkeys([*selected, *opened]))[:PREVIEW_TARGETS]
        return {"open_targets": visible, "open_target_count": len(opened),
                "verified_targets": verified[:PREVIEW_TARGETS], "verified_target_count": len(verified),
                "checker_ready": self.checker_ready, "remaining_cases": self.remaining_cases,
                "remaining_task_seconds": (None if self.deadline == float("inf") else
                                           max(0, round(self.deadline - time.monotonic(), 2))),
                "pending_count": sum(map(len, pending.values())), "pending_by_target": selected,
                "hidden_pending_targets": len(pending) - len(selected), "case_previews": examples}

    @property
    def complete(self):
        return not self.open_targets or (self.remaining_cases <= 0 and not self.pending())

    @property
    def stop_reason(self):
        if not self.open_targets:
            if any(row["status"] == "error" for row in self.solutions.values()):
                return "infrastructure_error"
            return "all_locally_verified"
        return "case_budget" if self.complete else None

    def summary(self, status="ok", **fields):
        return {"status": status, "tested": 0, "duplicates": 0, "reference_issues": 0,
                **fields, "state": self.state()}

    def _milestone(self, name):
        if self.milestones[name] is None:
            self.milestones[name] = {"elapsed_seconds": time.monotonic() - self.started,
                                     "physical_calls": (self.call_origin or {}).get("call_id")}

    def report(self, stop_reason=None):
        rows = {sid: dict(row) for sid, row in self.solutions.items()}
        pending = self.pending()
        for target, row in rows.items():
            row["pending_candidates"] = len(pending.get(target, []))
            if row["status"] == "open" and stop_reason:
                row.update(status="inconclusive", stop_reason=stop_reason)
        return {"problem_id": self.task.problem_id, "solutions": rows, "unique_inputs": len(self.cases),
                "planned_pairs": len(rows), "executed_pairs": sum(r["observations"] > 0 for r in rows.values()),
                "raw_candidate_pairs": sum(r["raw_candidates"] > 0 for r in rows.values()),
                "locally_verified_pairs": sum(r["status"] == "verified" for r in rows.values()),
                "externally_verified_pairs": None, "reference_executions": self.counts["search_reference_executions"],
                "submission_executions": self.counts["search_submission_executions"],
                "verification_pairs": self.counts["verification_pairs"],
                "pairs_with_verification_attempt": sum(r["verification_attempts"] > 0 for r in rows.values()),
                "pending_count": sum(map(len, pending.values())),
                "checker_sha256": self.checker_sha256, "checker_ready": self.checker_ready,
                "helper_executions": self.counts["helper_executions"], "counts": dict(self.counts),
                "milestones": self.milestones}

    def _box(self, stack, directory):
        remaining(self.deadline)
        settings = self.config["sandbox"]
        if self.image_id:
            settings = {**settings, "image": self.image_id}
        box = stack.enter_context(self.factory(settings, self.task.limits, self.deadline))
        self.files.json(directory / "environment.json", box.metadata)
        self.image_id = box.metadata.get("image_id")
        return box

    def _program(self, target):
        return self.task.reference if target is None else self.task.submissions[target]

    def _search_box(self, target):
        if target not in self.boxes:
            directory = Path("build") / (target or "reference")
            box = self._box(self.stack, directory)
            remaining(self.deadline)
            prepare(box, "submission" if target else "reference", self._program(target), self.files, directory)
            self.boxes[target] = box
        return self.boxes[target]

    def _run(self, box, target, data, directory, phase):
        remaining(self.deadline)
        role = "submission" if target else "reference"
        result = perform(box, "run", role, self._program(target), data, self.files, directory)
        if result.metrics.get("executed", True):
            self.counts[f"{phase}_{role}_executions"] += 1
            if phase == "search":
                self._milestone("first_input")
                if target is not None:
                    self.solutions[target]["observations"] += 1
        if result.status == "cancelled":
            raise KeyboardInterrupt
        if result.status == "wall_budget":
            raise Failure("wall_budget", "task deadline reached")
        if result.status == "sandbox_error":
            self.counts["technical_errors"] += 1
            raise Failure("infrastructure_error", result.metrics.get("diagnostic", "sandbox error"))
        return result

    def _candidate(self, info, target, status, failure_type):
        candidate_id = f"candidate-{len(self.candidates) + 1:04}"
        candidate = {"candidate_id": candidate_id, "case_id": info["id"], "target": target,
                     "status": status, "failure_type": failure_type, "artifact": info["artifact"],
                     "sha256": info["sha256"], "call_origin": info["call_origin"]}
        self.files.json(f"candidates/{candidate_id}.json", candidate)
        self.candidates[candidate_id] = candidate
        self.solutions[target]["raw_candidates"] += 1
        self._milestone("first_candidate")
        return candidate_id

    def _test(self, data, digest, origin):
        case = f"case-{len(self.cases) + 1:04}"
        base = Path("observations") / case
        info = {"id": case, "artifact": str(base / "input.txt"), "sha256": digest,
                "call_origin": origin, "size": len(data)}
        self.files.bytes(info["artifact"], data)
        self.files.json(base / "origin.json", info)
        self.by_digest[digest] = case
        obs = {"id": case, "stdin": preview(data), "outcomes": {}, "reference_issue": False}
        self.cases[case] = obs
        ref = self._run(self._search_box(None), None, data, base / "reference", "search")
        obs["reference"] = execution_preview(ref)
        if ref.status != "success" or not usable(ref):
            obs["reference_issue"] = True
            self.counts["reference_issues"] += 1
        else:
            for target, row in self.solutions.items():
                if row["status"] != "open":
                    continue
                try:
                    box = self._search_box(target)
                except Failure as exc:
                    if exc.status != "compilation_error":
                        raise
                    self.counts["technical_errors"] += 1
                    row.update(status="error", stop_reason=exc.status)
                    obs["outcomes"][self.aliases[target]] = {"status": exc.status}
                    continue
                sub = self._run(box, target, data, base / target, "search")
                status, failure_type = classify(ref, sub, self.output_comparison)
                decision = {**execution_preview(sub), "status": status, "failure_type": failure_type,
                            "executed": sub.metrics.get("executed", True)}
                if failure_type:
                    candidate_id = self._candidate(info, target, status, failure_type)
                    decision["candidate_id"] = candidate_id
                elif status == "observed_match":
                    row["matches"] += 1
                    if ref.stdout != sub.stdout:
                        decision["whitespace_equivalent"] = True
                        self.counts["whitespace_equivalent"] += 1
                else:
                    self.counts["inconclusive_observations"] += 1
                self.files.json(base / target / "comparison.json", decision)
                obs["outcomes"][self.aliases[target]] = decision
        self.files.json(base / "comparison.json", obs)
        self.trace.event("case_completed", info, obs)
        return obs

    def test_inputs(self, inputs, *, detailed=False):
        if self.remaining_cases <= 0 and not detailed:
            return self.summary("case_budget_exhausted")
        observations = []
        duplicates = 0
        errors = []
        last = None
        for index, stdin in enumerate(inputs):
            remaining(self.deadline)
            try:
                data = stdin.encode("utf-8")
                if len(data) > self.config["sandbox"]["max_input_bytes"]:
                    raise ValueError(f"stdin exceeds {self.config['sandbox']['max_input_bytes']} UTF-8 bytes; reduce size")
            except ValueError as exc:
                errors.append(f"input[{index}]: {exc}")
                continue
            digest = sha256(data).hexdigest()
            if digest in self.by_digest:
                duplicates += 1
                self.counts["duplicates"] += 1
                self.counts["known_inputs_skipped"] += 1
                last = self.cases[self.by_digest[digest]]
                continue
            if self.remaining_cases <= 0 or not self.open_targets:
                break
            origin = self.call_origin
            if origin and "generator_manifest" in origin:
                origin = {**origin, "generator_index": index}
            last = self._test(data, digest, origin)
            observations.append(last)
        if detailed and not observations and not errors:
            if duplicates:
                result = self.summary("duplicate_input", case_id=last["id"], duplicates=duplicates,
                                      known_inputs_skipped=duplicates)
                self.files.json("progress.json", self.report())
                return result
            if self.remaining_cases <= 0:
                return self.summary("case_budget_exhausted")
        stats = summarize(observations)
        result = self.summary(tested=len(observations), duplicates=duplicates, known_inputs_skipped=duplicates,
                              reference_issues=sum(obs["reference_issue"] for obs in observations),
                              **{k: dict(list(v.items())[:PREVIEW_TARGETS]) for k, v in stats.items()},
                              previews_truncated=len(self.aliases) > PREVIEW_TARGETS)
        if errors:
            self.counts["argument_errors"] += 1
            result.update(status="invalid_request", error=errors[0], rejected_inputs=len(errors))
        if detailed and last is not None:
            state = result["state"]
            observation = {"id": last["id"], "reference_issue": last["reference_issue"], "outcomes": {}}
            if last["id"] not in state["case_previews"]:
                observation.update(stdin=last["stdin"], reference=last.get("reference"))
            else:
                observation["reference"] = {k: v for k, v in last["reference"].items() if k != "stdout"}
            for target, row in list(last["outcomes"].items())[:PREVIEW_TARGETS]:
                entries = state["pending_by_target"].get(target, {}).get("recommended", [])
                in_state = any(rec["candidate_id"] == row.get("candidate_id") for rec in entries)
                if in_state or row["status"] == "observed_match":
                    observation["outcomes"][target] = {k: v for k, v in row.items() if k not in ("stdout", "stderr")}
                    if row.get("stderr", {}).get("bytes") and not in_state:
                        observation["outcomes"][target]["stderr"] = row["stderr"]
                else:
                    observation["outcomes"][target] = row
            result["observation"] = observation
        self.files.json("progress.json", self.report())
        return result

    def replay(self, data, target, expected, checker, directory):
        """Run the original programs afresh; checker is the isolated helper's callable."""
        if expected not in FINDINGS or target not in self.solutions:
            raise ValueError("invalid replay target or class")
        directory = Path(directory)
        self.files.bytes(directory / "input.in", data)
        report = {"status": "inconclusive", "verified": False, "expected": expected, "observed": [],
                  "input_sha256": sha256(data).hexdigest()}
        def check(entry, *args):
            try:
                return checker(entry, *args)
            except ValueError:
                # Distinguish a broken checker invocation from a valid uncertain verdict.
                report["checker_error"] = entry
                raise

        repeats = self.config["verification"]["repetitions"]
        if expected == "time_limit":
            repeats = max(3, repeats)
        try:
            remaining(self.deadline)
            stdin = data.decode("utf-8")
            valid = check("validate_input", stdin)
            if valid is not True:
                report["status"] = "invalid_input" if valid is False else "inconclusive"
                report["diagnostic"] = "validate_input returned " + repr(valid)[:100]
                return report
            with ExitStack() as stack:
                box = self._box(stack, directory / "build")
                for role, program in (("reference", self.task.reference), ("submission", self._program(target))):
                    remaining(self.deadline)
                    prepare(box, role, program, self.files, directory / "build" / role)
                for i in range(1, repeats + 1):
                    dest = directory / str(i)
                    self.files.bytes(dest / "input.txt", data)
                    ref = self._run(box, None, data, dest / "reference", "verification")
                    if ref.status != "success" or not usable(ref):
                        report["diagnostic"] = "fresh reference failed or produced incomplete output"
                        break
                    sub = self._run(box, target, data, dest / "submission", "verification")
                    if sub.metrics.get("executed", True):
                        self.counts["verification_pairs"] += 1
                    observed, kind = classify(ref, sub, self.output_comparison)
                    decision = kind or observed
                    if kind == expected == "wrong_answer":
                        ref_text = ref.stdout.decode("utf-8")
                        if check("compare_outputs", stdin, ref_text, ref_text) != "match":
                            decision = "inconclusive"
                            report["diagnostic"] = "comparator rejected reference self-comparison"
                        else:
                            verdict = check("compare_outputs", stdin, ref_text, sub.stdout.decode("utf-8"))
                            decision = {"wrong_answer": "wrong_answer", "match": "semantic_match"}.get(verdict, "inconclusive")
                    report["observed"].append(decision)
                    self.files.json(dest / "comparison.json", {"status": decision})
                    if decision != expected:
                        report["status"] = decision if decision in ("inconclusive", "semantic_match") else "not_reproduced"
                        break
            if report["observed"] == [expected] * repeats:
                report.update(status=VERIFIED, verified=True)
        except Failure as exc:
            if exc.status in ("infrastructure_error", "sandbox_error", "wall_budget"):
                raise
            report["diagnostic"] = f"fresh build or execution failed: {exc}"
        except ValueError as exc:
            report["diagnostic"] = str(exc)
        return report

    def verify_one(self, candidate_id, checker, checker_sha256, checker_path, *, group):
        if candidate_id not in self.candidates:
            raise ValueError("unknown candidate_id")
        candidate = self.candidates[candidate_id]
        data = (self.files.root / candidate["artifact"]).read_bytes()
        if sha256(data).hexdigest() != candidate["sha256"]:
            raise Failure("infrastructure_error", "saved candidate input hash mismatch")
        self.attempts[candidate_id] += 1
        directory = Path("verification") / candidate_id / f"attempt-{self.attempts[candidate_id]:03}"
        manifest = {key: candidate[key] for key in ("candidate_id", "case_id", "target")}
        manifest.update(origin=self.call_origin, checker=checker_path, checker_sha256=checker_sha256, group=group,
                        status="interrupted", verified=False, input_sha256=candidate["sha256"])
        summary = str(directory / "summary.json")
        self.files.json(summary, manifest)
        target = candidate["target"]
        self.solutions[target]["verification_attempts"] += 1
        self.counts["candidate_checks"] += 1
        report = self.replay(data, target, candidate["failure_type"], checker, directory)
        self.checked.add((candidate_id, checker_sha256))
        manifest.update(report)
        self.files.json(summary, manifest)
        solution = self.solutions[target]
        if report["verified"] and solution["status"] != "verified":
            artifact = f"solutions/{target}/final_counterexample.in"
            self.files.bytes(artifact, data)
            solution.update(status="verified", artifact=artifact, failure_type=candidate["failure_type"],
                            evidence_status=VERIFIED, candidate_id=candidate_id, case_id=candidate["case_id"],
                            verification=summary, stop_reason="confirmed_in_fresh_sandbox")
            self.files.json(f"solutions/{target}/result.json", solution)
            self._milestone("first_verification")
        self.trace.event("verification_completed", {"candidate_id": candidate_id}, report)
        self.files.json("progress.json", self.report())
        return {**report, "candidate_id": candidate_id, "target": self.aliases[target]}
