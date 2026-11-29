"""Task-local, execution-based stagnation detection after complete native tool turns."""
from collections import Counter
from hashlib import sha256
from itertools import chain, islice
import json


SEARCH = {"test_input", "run_generator"}
NO_INPUT = {"ok", "duplicate_input", "duplicate_generator", "no_new_inputs"}
CANDIDATES = {"candidate_output_difference", "candidate_layout_difference", "candidate_runtime_failure"}


def action_facts(tools, name, raw, result, first_case):
    """Build a bounded factual record. Cached tool results describe no new execution."""
    replayed = bool(result.get("replayed"))
    tested = 0 if replayed else result.get("tested", 0)
    fact = {"tool": name, "status": result.get("status"), "replayed": replayed, "tested": tested,
            "duplicates": 0 if replayed else result.get("duplicates", 0), "samples": {}, "candidates": {},
            "tested_targets": [], "verification": []}
    for key in ("new_unique_inputs", "reference_successes", "executed_target_pairs", "reference_failures"):
        if key in result and not replayed:
            fact[key] = result[key]
    if replayed:
        return fact
    if name == "verify_candidates":
        for row in result.get("results", []):
            fact["verification"].append({k: row[k] for k in ("candidate_id", "target", "status", "checker_error",
                                                           "expected") if k in row})
        return fact
    if not tested or name not in SEARCH:
        return fact
    args = json.loads(raw)
    fact["family"] = ("direct" if name == "test_input" else
                      sha256(args["python_code"].encode("utf-8")).hexdigest())
    if name == "run_generator":
        fact.update(seed=args["seed"], count=args["count"], returned=result.get("returned"))
    engine = getattr(tools, "engine", None)
    if engine is None:
        # Synthetic adapters can supply the same outcome summary without Docker.
        fact["tested_targets"] = list(result.get("outcome_counts", {}))
        fact["candidates"] = {target: sorted(set(counts) & CANDIDATES)
                              for target, counts in result.get("outcome_counts", {}).items() if set(counts) & CANDIDATES}
        return fact

    limits = engine.task.limits
    targets = set()
    candidates = {}
    cases = []
    reused = (dict(engine.cases[cid], outcomes={a: engine.cases[cid]["outcomes"][a] for a in aliases})
              for cid, aliases in result.get("reused_case_pairs", {}).items())
    for case in chain(islice(engine.cases.values(), first_case, None), reused):
        cases.append(case["id"])
        if case["reference_issue"]:
            continue
        for target, row in case["outcomes"].items():
            if not row.get("executed"):
                continue
            targets.add(target)
            if row.get("candidate_id"):
                kind = row["status"] if row["status"] == "candidate_layout_difference" else row["failure_type"]
                candidates.setdefault(target, set()).add(kind)
            if row["status"] != "observed_match":
                continue
            for resource, key in (("cpu", "cpu_seconds"), ("memory", "peak_memory_bytes")):
                used = row.get("resources", {}).get(key)
                limit = limits.get(resource, {}).get("effective")
                if used is None or not limit:
                    continue
                sample = fact["samples"].setdefault(target, {})
                ratio = used / limit
                if ratio > sample.get(resource, {}).get("ratio", -1):
                    sample[resource] = {"ratio": ratio, "case_id": case["id"]}
    fact.update(first_case=cases[0] if cases else None, last_case=cases[-1] if cases else None,
                tested_targets=sorted(targets), candidates={k: sorted(v) for k, v in candidates.items()})
    return fact


class ProgressTracker:
    def __init__(self, config):
        self.config = config
        self.evidence = set()
        self.verdicts = set()
        self.resources = {}
        self.last_signal = {}
        self.reset()

    def reset(self):
        self.turns = []
        self.hard = []
        self.soft = {}
        self.verify_stall = []
        self.invalid_turns = []
        self.search_turns = 0

    def resource_signals(self, fact):
        signals = set()
        if fact["tool"] != "run_generator" or not fact.get("family"):
            return signals
        for target, samples in fact["samples"].items():
            for name, sample in samples.items():
                key = (target, fact["family"], name)
                value = sample["ratio"]
                prev, streak, high = self.resources.get(key, (None, 0, 0))
                rising = prev is not None and value >= max(prev * 1.5, prev + .03)
                streak = streak + 1 if rising else 0
                if streak >= 2 and value >= .20 and value > high:
                    signals.add(target)
                    high = value
                self.resources[key] = value, streak, high
        return signals

    def observe(self, call, actions, before, after, open_targets):
        """One multi-tool turn yields at most one increment on either stagnation channel."""
        searched, tested, checked, signals = set(), set(), set(), set()
        search = False
        novel = False
        verify = False
        reasons = Counter()
        for fact in actions:
            name, status = fact["tool"], fact["status"]
            if name in SEARCH and (fact["tested"] or status in NO_INPUT):
                search = True
                novel |= bool(fact.get("executed_target_pairs", fact["tested"]))
                tested.update(fact["tested_targets"])
                searched.update(fact["candidates"])
                for target, kinds in fact["candidates"].items():
                    for kind in kinds:
                        key = (target, kind)
                        reopened = not before.get("hidden_pending_targets") and target not in before.get("pending_by_target", {})
                        if key not in self.evidence or reopened:
                            signals.add(target)
                            reasons["candidate"] += 1
                        self.evidence.add(key)
                growth = self.resource_signals(fact)
                signals.update(growth)
                reasons["resource_growth"] += len(growth)
            elif name == "verify_candidates" and status != "invalid_request":
                verify = True
                for row in fact["verification"]:
                    target = row.get("target")
                    if not target or "expected" not in row:
                        continue
                    checked.add(target)
                    key = (target, row["status"], row.get("checker_error"))
                    if key not in self.verdicts:
                        signals.add(target)
                        reasons["verification_outcome"] += 1
                    self.verdicts.add(key)
        closed = set(after.get("verified_targets", [])) - set(before.get("verified_targets", []))
        signals.update(closed)
        if closed:
            reasons["newly_verified"] = len(closed)
        for target in signals:
            self.last_signal[target] = call
            self.soft.pop(target, None)
        if search:
            self.search_turns += 1
            if novel or signals:
                self.hard.clear()
            else:
                self.hard.append(call)
            if novel:
                for target in tested & set(open_targets) - signals:
                    self.soft.setdefault(target, []).append(call)
        elif signals:
            self.hard.clear()
        if verify and not signals:
            self.verify_stall.append(call)
        else:
            self.verify_stall.clear()
        if actions and all(f["status"] == "invalid_request" and not f["tested"] for f in actions):
            self.invalid_turns.append(call)
        else:
            self.invalid_turns.clear()
        self.soft = {target: window for target, window in self.soft.items() if target in open_targets}
        self.turns.append({"call_id": call, "actions": actions, "new_inputs": sum(f["tested"] for f in actions),
                           "candidate_targets": sorted(searched), "attempted_targets": sorted(checked),
                           "signals": dict(+reasons), "signal_targets": sorted(signals)})
        if len(self.turns) < self.config["min_episode_turns"] or closed:
            return None
        if len(self.invalid_turns) >= self.config["hard_turns"]:
            return self.trigger("invalid_tool_arguments", open_targets, self.invalid_turns)
        if not self.search_turns:
            return None
        if len(self.hard) >= self.config["hard_turns"]:
            return self.trigger("hard_stagnation", open_targets, self.hard)
        if len(self.verify_stall) >= self.config["hard_turns"]:
            return self.trigger("verification_stall", open_targets, self.verify_stall)
        # Let productive targets continue briefly without masking another open
        # target forever. A fresh local confirmation always gets its own turn.
        threshold = self.config["soft_turns"] * (2 if signals else 1)
        stale = [target for target, window in self.soft.items() if len(window) >= threshold]
        if stale:
            window = sorted({n for target in stale for n in self.soft[target]})
            return self.trigger("soft_stagnation", stale, window)
        return None

    def trigger(self, reason, targets, window):
        return {"reason": reason, "targets": list(targets), "window": list(window),
                "hard_turns": len(self.hard), "soft_turns": {t: len(w) for t, w in self.soft.items()},
                "last_signal_by_target": dict(self.last_signal), "search_turns": self.search_turns,
                "native_turns": len(self.turns)}
