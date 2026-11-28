"""A task-scoped service for testing actual algorithms with semantic checks."""
from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
from itertools import islice
from pathlib import Path
import re
import subprocess
import time

from harness.runtime.sandbox import Docker, Failure
from .contracts import ValidationInconclusive
from .coverage import resources, summarize
from .execution import classify, perform, prepare, reference_issue


FINDINGS = {"wrong_answer", "runtime_error", "time_limit", "memory_limit"}


def bounded_int(value, lo, hi, label):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f"{label} must be an integer in [{lo}, {hi}]")
    return value


class ExperimentEngine:
    def __init__(self, taskset, config, files, trace, *, contract, factory=Docker,
                 max_shared=200, max_target=50, deadline=None):
        self.task = taskset
        self.config = config
        self.files, self.trace = files, trace
        self.factory, self.contract = factory, contract
        self.max_shared, self.max_target = max_shared, max_target
        self.target_limits = dict.fromkeys(taskset.submissions, max_target)
        self.call_origin = None
        self.deadline = deadline if deadline is not None else float("inf")
        self.stack = ExitStack()
        self.boxes = {}
        self.checked = None
        self.by_digest = {}
        self.cases = {}
        self.matrix = {}
        self.families = 0
        self.shared = 0
        self.shared_tested = 0
        self.target_counts = Counter()
        self.counts = Counter()
        self.solutions = {}
        for target in taskset.submissions:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", target):
                raise ValueError("unsafe submission ID")
            self.solutions[target] = {"status": "open", "failure_type": None, "artifact": None,
                                      "observations": 0, "inconclusive": 0, "reference_issues": 0,
                                      "unreproduced": 0, "matches": 0}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return self.stack.__exit__(*exc)

    @property
    def context(self):
        return {"problem_id": self.task.problem_id, "statement": self.task.statement.decode(),
                "limits": self.task.limits, "contract": self.contract.describe(),
                "targets": list(self.solutions), "max_shared_inputs": self.max_shared,
                "max_inputs_per_target": self.max_target}

    @property
    def case_budget_exhausted(self):
        return self.shared >= self.max_shared and (self.shared_tested == 0 or all(
            self.target_counts[sid] >= self.target_limits[sid] for sid, row in self.solutions.items()
            if row["status"] == "open"))

    @property
    def complete(self):
        return all(row["status"] != "open" for row in self.solutions.values()) or self.case_budget_exhausted

    def report(self, stop_reason=None):
        rows = {sid: row.copy() for sid, row in self.solutions.items()}
        for row in rows.values():
            if row["status"] == "verified":
                row["stop_reason"] = "confirmed_in_fresh_sandbox"
            elif row["status"] == "error":
                row["stop_reason"] = row["reason"]
            elif stop_reason:
                row["stop_reason"] = "case_budget" if self.case_budget_exhausted else stop_reason
                row["status"] = "inconclusive"
                if self.checked is None:
                    row["evidence_status"] = "contract_not_qualified"
                elif not self.checked["ok"]:
                    row.update(status="inconclusive", evidence_status="contract_controls_failed")
                elif row["observations"] == 0:
                    row["evidence_status"] = "no_valid_reference" if row["reference_issues"] else "no_execution"
                elif row.get("reference_disagreement"):
                    row.update(status="inconclusive", evidence_status="reproduced_reference_disagreement")
                elif row["unreproduced"]:
                    row.update(status="inconclusive", evidence_status="candidate_not_reproduced")
                elif row["inconclusive"] and not row["matches"]:
                    row.update(status="inconclusive", evidence_status="only_inconclusive_observations")
                else:
                    row["evidence_status"] = "no_confirmed_discrepancy"
        return {"problem_id": self.task.problem_id, "solutions": rows,
                "shared_inputs": self.shared, "shared_tested": self.shared_tested,
                "target_inputs": {sid: self.target_counts[sid] for sid in rows if sid in self.target_counts},
                "unique_inputs": len(self.cases), "counts": dict(self.counts),
                "reference_executions": self.counts["search_reference_executions"],
                "submission_executions": self.counts["search_submission_executions"],
                "verification_pairs": self.counts["verification_pairs"],
                "contract": self.checked}

    def dispatch(self, name, arguments):
        routes = {"check_contract": self.check_contract, "run_family": self.run_family,
                  "screen_families": self.screen_families,
                  "read_submission": self.read_submission, "inspect_observation": self.inspect_observation,
                  "shrink_case": self.shrink_case}
        try:
            if name not in routes or not isinstance(arguments, dict):
                raise ValueError("unknown tool or malformed arguments")
            if time.monotonic() >= self.deadline:
                raise Failure("wall_budget", "experiment deadline reached")
            return routes[name](**arguments)
        except (ValueError, TypeError) as exc:
            return {"error": str(exc), "status": "invalid_request"}

    def _box(self, stack, directory):
        box = stack.enter_context(self.factory(self.config["sandbox"], self.task.limits, self.deadline))
        self.files.json(directory / "environment.json", box.metadata)
        return box

    def _program(self, target):
        return self.task.reference if target is None else self.task.submissions[target]

    def _search_box(self, target):
        if target not in self.boxes:
            role = "submission" if target is not None else "reference"
            directory = Path("build") / (target or "reference")
            box = self._box(self.stack, directory)
            prepare(box, role, self._program(target), self.files, directory)
            self.boxes[target] = box
        return self.boxes[target]

    def _run(self, box, target, data, path, phase):
        role = "submission" if target is not None else "reference"
        result = perform(box, "run", role, self._program(target), data, self.files, path)
        if result.metrics.get("executed", True):
            self.counts[f"{phase}_{role}_executions"] += 1
        if result.status == "wall_budget":
            raise Failure("wall_budget", "experiment deadline reached")
        return result

    def _validate(self, data):
        if not isinstance(data, bytes) or len(data) > self.config["sandbox"]["max_input_bytes"]:
            raise ValidationInconclusive("candidate exceeds input byte budget or is not bytes")
        data.decode("utf-8")
        self.contract.validate(data)

    def check_contract(self):
        if self.checked is not None:
            return self.checked
        if not self.contract.registered:
            raise ValueError("register a contract before qualification")
        base = Path("contract/versions") / self.contract.version / "checks"
        results = []
        for i, (data, positive, negative, *alternatives) in enumerate(self.contract.controls(), 1):
            directory = base / f"{i:03}"
            outcomes = {"passed": False, "artifacts": str(directory)}
            self.files.bytes(directory / "input.txt", data)
            try:
                self._validate(data)
                box = self._search_box(None)
                ref = self._run(box, None, data, directory / "reference", "control")
                outcomes["execution"] = ref.status
                issue = reference_issue(self.contract, data, ref)
                if issue:
                    outcomes["reference"] = issue
                else:
                    samples = {"positive": positive, "negative": negative}
                    if alternatives:
                        samples["alternative"] = alternatives[0]
                    outcomes["reference"] = {"status": "match"}
                    for label, output in samples.items():
                        self.files.bytes(directory / (label + ".txt"), output)
                        outcomes[label] = self.contract.judge(data, ref.stdout, output)
                    outcomes["passed"] = all(outcomes[label]["status"] == (
                        "wrong_answer" if label == "negative" else "match") for label in samples)
            except Failure as exc:
                if exc.status != "compilation_error":
                    raise
                outcomes.update(execution=exc.status, diagnostic=str(exc))
                results.append(outcomes)
                break
            except ValueError as exc:
                outcomes["diagnostic"] = str(exc)
            results.append(outcomes)
        good = bool(results) and all(row["passed"] for row in results)
        self.checked = {"ok": good, "status": "qualified" if good else "inconclusive", "controls": results}
        self.files.json(base / "result.json", self.checked)
        self.files.json("contract/result.json", self.checked)
        self.trace.event("contract_checked", {}, self.checked)
        return self.checked

    def read_submission(self, target):
        if target not in self.solutions:
            raise ValueError("unknown submission ID")
        if self.solutions[target]["status"] != "open":
            return {"status": "already_closed", "target": target,
                    "open": [sid for sid, row in self.solutions.items() if row["status"] == "open"]}
        if not self.shared_tested:
            raise ValueError("run a shared experiment before inspecting a submission")
        program = self._program(target)
        return {"target": target, "language": program.language, "source": program.source.decode()}

    def _remaining(self, target):
        return self.max_shared - self.shared if target is None else self.target_limits[target] - self.target_counts[target]

    def _record_input(self, data, family, target):
        case_id = f"case-{len(self.cases) + 1:04}"
        directory = Path("observations") / case_id
        digest = sha256(data).hexdigest()
        info = {"id": case_id, "family": family, "target": target, "sha256": digest, "size": len(data),
                "artifact": str(directory / "input.txt"), "call_origin": self.call_origin}
        self.files.bytes(directory / "input.txt", data)
        self.files.json(directory / "origin.json", info)
        self.by_digest[digest] = case_id
        self.cases[case_id] = info
        self.matrix[case_id] = {}
        if target is None:
            self.shared += 1
        else:
            self.target_counts[target] += 1
        return case_id

    def _prepare_pair(self, stack, target, directory):
        box = self._box(stack, directory)
        for role, program in (("reference", self.task.reference), ("submission", self._program(target))):
            prepare(box, role, program, self.files, directory / role)
        return box

    def _replay_ambiguity(self, data, case_id, target, initial_ref, initial_sub):
        directory = Path("diagnostics") / target / case_id
        self.files.bytes(directory / "input.in", data)
        summary = {"status": "not_reproduced", "case_id": case_id, "artifact": str(directory / "input.in"),
                   "verification": str(directory / "summary.json")}
        try:
            with ExitStack() as stack:
                box = self._prepare_pair(stack, target, directory / "build")
                ref = self._run(box, None, data, directory / "reference", "diagnostic")
                sub = self._run(box, target, data, directory / "submission", "diagnostic")
                self.counts["diagnostic_replay_pairs"] += 1
                decision = classify(self.contract, data, ref, sub)
                summary["decision"] = decision
                if (decision.get("ambiguity") and ref.stdout == initial_ref.stdout
                        and sub.stdout == initial_sub.stdout):
                    summary["status"] = "reproduced_reference_disagreement"
        except (Failure, subprocess.SubprocessError, OSError) as exc:
            if isinstance(exc, Failure) and exc.status == "wall_budget":
                raise
            summary["diagnostic"] = str(exc)
        self.files.json(directory / "summary.json", summary)
        self.trace.event("ambiguity_replayed", {"target": target, "id": case_id}, summary)
        return summary

    def _verify(self, data, case_id, target, expected):
        repeats = 3 if expected == "time_limit" else max(1, self.config["verification"]["repetitions"])
        directory = Path("verification") / target / case_id
        report = {"expected": expected, "observed": [], "verified": False, "artifact": str(directory)}
        with ExitStack() as stack:
            box = self._prepare_pair(stack, target, directory / "build")
            for i in range(1, repeats + 1):
                root = directory / str(i)
                self.files.bytes(root / "input.txt", data)
                ref = self._run(box, None, data, root / "reference", "verification")
                sub = self._run(box, target, data, root / "submission", "verification")
                self.counts["verification_pairs"] += 1
                decision = classify(self.contract, data, ref, sub)
                self.files.json(root / "comparison.json", decision)
                report["observed"].append(decision["status"])
                if decision["status"] != expected:
                    break
        report["verified"] = report["observed"] == [expected] * repeats
        self.files.json(directory / "summary.json", report)
        self.trace.event("verification_completed", {"target": target, "id": case_id}, report)
        if report["verified"]:
            artifact = f"solutions/{target}/final_counterexample.in"
            self.files.bytes(artifact, data)
            self.solutions[target].update(status="verified", failure_type=expected, artifact=artifact,
                                          case_id=case_id, verification=str(directory / "summary.json"),
                                          evidence_status="locally_verified_under_generated_contract")
            self.files.json(f"solutions/{target}/result.json", self.solutions[target])
        return report

    def _check_target(self, data, case_id, target, ref, expected=None, ambiguity=None):
        directory = Path("observations") / case_id / target
        row = self.solutions[target]
        row["observations"] += 1
        try:
            box = self._search_box(target)
        except (Failure, subprocess.SubprocessError, OSError) as exc:
            if isinstance(exc, Failure) and exc.status == "wall_budget":
                raise
            row.update(status="error", reason=getattr(exc, "status", "sandbox_error"), diagnostic=str(exc))
            result = {"status": "inconclusive", "detail": str(exc)}
        else:
            sub = self._run(box, target, data, directory, "search")
            if ambiguity is None:
                result = classify(self.contract, data, ref, sub, reference_checked=True)
            else:
                result = {**ambiguity, "submission_status": sub.status}
                if sub.status == "success" and not (sub.metrics.get("capture_incomplete") or sub.metrics.get("stdout_truncated")):
                    reference_tokens = ref.stdout.split()
                    result["outputs_equal_tokens"] = sub.stdout.split(None, len(reference_tokens)) == reference_tokens
                    if not result["outputs_equal_tokens"]:
                        row["ambiguous_disagreements"] = row.get("ambiguous_disagreements", 0) + 1
                        row.setdefault("first_ambiguous_disagreement", str(directory / "comparison.json"))
                        if "reference_disagreement" not in row:
                            replay = self._replay_ambiguity(data, case_id, target, ref, sub)
                            result["diagnostic_replay"] = replay
                            if replay["status"] == "reproduced_reference_disagreement":
                                row["reference_disagreement"] = replay
            result.update(executed=sub.metrics.get("executed", True), resources=resources(sub))
            if result["status"] in FINDINGS and (expected is None or expected == result["status"]):
                self.files.bytes(directory / "candidate.in", data)
                try:
                    verification = self._verify(data, case_id, target, result["status"])
                except (Failure, subprocess.SubprocessError, OSError) as exc:
                    if isinstance(exc, Failure) and exc.status == "wall_budget":
                        raise
                    verification = {"verified": False, "diagnostic": str(exc), "observed": []}
                    self.files.json(Path("verification") / target / case_id / "summary.json", verification)
                if not verification["verified"]:
                    row["unreproduced"] += 1
                result = {**result, "verification": verification}
        if result["status"] == "match":
            row["matches"] += 1
        if result["status"] == "inconclusive":
            row["inconclusive"] += 1
        self.files.json(directory / "comparison.json", result)
        self.matrix[case_id][target] = result
        return result

    def _evaluate(self, data, family, target, *, reduction=False):
        digest = sha256(data).hexdigest()
        existing = self.by_digest.get(digest)
        if existing is not None:
            self.counts["duplicates"] += 1
            return existing, False
        case_id = self._record_input(data, family, target)
        directory = Path("observations") / case_id
        ref = self._run(self._search_box(None), None, data, directory / "reference", "search")
        self.cases[case_id]["reference_resources"] = resources(ref)
        issue = reference_issue(self.contract, data, ref)
        if issue:
            self.matrix[case_id]["reference"] = issue
            self.counts["reference_inconclusive"] += 1
        for sid, row in self.solutions.items():
            if row["status"] != "open" and not (reduction and sid == target):
                continue
            if issue:
                row["reference_issues"] += 1
                if not issue.get("ambiguity"):
                    continue
            self._check_target(data, case_id, sid, ref, row["failure_type"] if reduction else None, ambiguity=issue)
        if target is None and not issue and any(row.get("executed") for row in self.matrix[case_id].values()):
            self.shared_tested += 1
        self.files.json(directory / "comparison.json", self.matrix[case_id])
        self.trace.event("case_completed", self.cases[case_id], self.matrix[case_id])
        return case_id, True

    def inspect_observation(self, id, target=None):
        if id not in self.cases or (target is not None and target not in self.solutions):
            raise ValueError("unknown observation or target")
        row = self.cases[id]
        directory = self.files.root / "observations" / id
        detail = {"case": row, "outcomes": self.matrix[id]}
        def preview(path):
            with path.open("rb") as stream:
                return stream.read(1024).decode("utf-8", "backslashreplace")
        detail["input_preview"] = preview(directory / "input.txt")
        roles = ("reference", target) if target is not None else ("reference",)
        for role in roles:
            streams = {}
            for name in ("stdout", "stderr"):
                p = directory / role / (name + ".txt")
                if p.exists():
                    streams[name] = preview(p)
            detail[role] = streams
        return detail

    def run_family(self, family, seed=0, count=None, scale=1, target=None, inputs=None):
        if target is not None and (target not in self.solutions or self.solutions[target]["status"] != "open"):
            raise ValueError("target must be an open submission")
        if not self.checked or not self.checked["ok"]:
            return {"status": "inconclusive", "error": "qualify the contract before experiments"}
        if target is not None and not self.shared_tested:
            raise ValueError("run a shared experiment before targeting a submission")
        if family == "explicit":
            if not isinstance(inputs, list) or not 1 <= len(inputs) <= 200 or not all(type(s) is str for s in inputs):
                raise ValueError("explicit family needs 1 to 200 UTF-8 input strings")
        elif inputs is not None:
            raise ValueError("inputs are accepted only for the explicit family")
        elif family not in self.contract.describe()["families"]:
            raise ValueError("unknown family")
        count = bounded_int(count if count is not None else len(inputs) if inputs else 16, 1, 200, "count")
        bounded_int(seed, 0, 2**32-1, "seed")
        bounded_int(scale, 1, 100, "scale")
        allowance = self._remaining(target)
        if allowance <= 0:
            return {"status": "budget_exhausted", "target": target}
        count = min(count, allowance)
        self.families += 1
        campaign = f"family-{self.families:03}"
        spec = {"family": family, "count": count, "scale": scale, "seed": seed, "target": target}
        self.files.json(f"families/{campaign}/request.json", dict(spec, inputs=inputs, call_origin=self.call_origin))
        candidates = (s.encode() for s in inputs) if family == "explicit" else self.contract.generate(family, seed, count, scale)
        before = {key for key, val in self.solutions.items() if val["status"] == "verified"}
        observations, invalid, inconclusive = [], [], []
        duplicates = 0
        for data in islice(candidates, count):
            if time.monotonic() >= self.deadline:
                raise Failure("wall_budget", "experiment deadline reached")
            if self.complete or self._remaining(target) <= 0:
                break
            try:
                self._validate(data)
            except ValidationInconclusive as exc:
                inconclusive.append(str(exc))
                self.counts["validation_inconclusive"] += 1
                continue
            except ValueError as exc:
                invalid.append(str(exc))
                self.counts["invalid_inputs"] += 1
                continue
            case_id, fresh = self._evaluate(data, campaign, target)
            if fresh:
                observations.append(case_id)
            else:
                duplicates += 1
        after = [k for k,v in self.solutions.items() if v["status"] == "verified" and k not in before]
        # Reduce only after recording and independently verifying the original.
        for sid in after:
            self.shrink_case(self.solutions[sid]["case_id"], sid)
        # A smaller case may also confirm a previously open sibling.
        after = [k for k, v in self.solutions.items() if v["status"] == "verified" and k not in before]
        coverage = summarize(self.cases, self.matrix, observations)
        result = {"family_id": campaign, "tested": coverage["tested_inputs"], "duplicates": duplicates,
                  "coverage": coverage, "invalid": len(invalid), "invalid_example": next(iter(invalid), None),
                  "validation_inconclusive": len(inconclusive),
                  "validation_diagnostic": next(iter(inconclusive), None),
                  "verified": after, "open": [k for k,v in self.solutions.items() if v["status"] == "open"],
                  "observation_ids": observations, "shared_remaining": self._remaining(None)}
        if observations:
            selected = observations[-1]
            selected_target = next((sid for sid in self.solutions if sid in self.matrix[selected]), None)
            if after:
                selected_target = after[0]
                selected = self.solutions[selected_target]["case_id"]
            else:
                selected, selected_target = next(
                    ((cid, sid) for cid in observations for sid, evidence in self.matrix[cid].items()
                     if evidence.get("outputs_equal_tokens") is False), (selected, selected_target))
            result["example"] = self.inspect_observation(selected, selected_target)
        result["verdict_counts"] = dict(Counter(outcome["status"] for cid in observations
                                                for sid, outcome in self.matrix[cid].items() if sid != "reference"))
        result["reference_issues"] = sum("reference" in self.matrix[cid] for cid in observations)
        self.files.json(f"families/{campaign}/result.json", result)
        self.files.json("progress.json", self.report())
        return result

    def screen_families(self, families=None, count_per_family=16, scale=1, seed=0):
        registered = self.contract.describe()["families"]
        names = list(registered) if families is None else families
        if not isinstance(names, list) or not names or not all(isinstance(name, str) and name in registered for name in names):
            raise ValueError("expected a nonempty list of advertised family names")
        if len(set(names)) != len(names):
            raise ValueError("family names must be unique")
        bounded_int(count_per_family, 1, 200, "count_per_family")
        bounded_int(scale, 1, 100, "scale")
        bounded_int(seed, 0, 2**32-1, "seed")
        summaries = []
        for i, name in enumerate(names):
            remaining = self._remaining(None)
            if remaining == 0 or self.complete:
                break
            count = min(count_per_family, max(1, remaining // (len(names) - i)))
            result = self.run_family(name, seed=seed, scale=scale, count=count)
            if "error" in result:
                return result
            summaries.append({"family": name, **{k: v for k, v in result.items() if k != "observation_ids"}})
        return {"families": summaries, "shared_remaining": self._remaining(None),
                "open": [sid for sid, row in self.solutions.items() if row["status"] == "open"]}

    def shrink_case(self, id, target, inputs=None):
        if id not in self.cases or target not in self.solutions or self.solutions[target].get("case_id") != id:
            raise ValueError("expected the currently verified case for this target")
        if inputs is not None and (not isinstance(inputs, list) or not 1 <= len(inputs) <= 8
                                   or not all(isinstance(v, str) for v in inputs)):
            raise ValueError("inputs must be 1 to 8 strings")
        source = (self.files.root / self.cases[id]["artifact"]).read_bytes()
        if inputs is None:
            candidates = []
            if len(source) <= 2048:
                for m in re.finditer(rb"(?<!\S)[1-9][0-9]+(?!\S)", source):
                    candidates.append(source[:m.start()] + b"1" + source[m.end():])
                    if len(candidates) == 3:
                        break
        else:
            candidates = [v.encode() for v in inputs]
        best_length = len(source)
        for data in candidates:
            if len(data) >= best_length or self._remaining(target) <= 0:
                continue
            try:
                self._validate(data)
            except ValueError:
                continue
            new_id, fresh = self._evaluate(data, f"shrink-{id}", target, reduction=True)
            if fresh and self.solutions[target].get("case_id") == new_id:
                best_length = len(data)
        return {"original": id, "selected": self.solutions[target]["case_id"], "bytes": best_length}
