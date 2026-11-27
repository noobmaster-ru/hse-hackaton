"""Read-only full-arm audit. Input files and program/model traces are never executed."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import importlib.util
import json
import re
from pathlib import Path
from statistics import mean, median


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


FIELDS = ("statement", "submission", "reference")
OBS_FIELDS = {"statement", "hypothesis", "candidate_input", "reference_output", "submission_output"}
REVIEW = {"different_tokens", "integer_spelling_only", "reference_not_normal", "submission_not_normal"}
COUNT_FIELDS = ("model_calls", "judge_calls", "unique_inputs", "submission_jobs", "completed_executions",
                "python_jobs", "diagnostic_builds")
TOKEN_FIELDS = ("total_tokens", "completion_tokens", "prompt_tokens")


def bundle_from_request(inputs):
    """Identify the exact emitted JSON by its recorded byte size and SHA, even if evidence contains marker text."""
    text = inputs["request"]["messages"][-1]["content"].encode()
    header = rb"^Retrieved Knowledge bundles \(([0-9]+) UTF-8 bytes\)\n(===DATA===+)\n"
    for match in re.finditer(header, text, re.M):
        size = int(match[1])
        raw = text[match.end():match.end() + size]
        if A.sha(raw) != inputs["bundle_id"] or not text[match.end() + size:].startswith(b"\n" + match[2]):
            continue
        return {p["pattern"]["id"]: {
            "case_ids": [c["id"] for c in p["cases"]] + p.get("case_refs", []),
            "recipe_ids": [r["id"] for r in p["recipes"]] + p.get("recipe_refs", []),
        } for p in json.loads(raw)["bundles"]}
    raise ValueError("Missing rendered Knowledge bundle or byte/hash mismatch")


def trace(path, run_id):
    calls, issues, duplicates, proposed, outcomes, syntax, repairs, registered = (Counter() for _ in range(8))
    usage = defaultdict(Counter)
    with_usage = Counter()
    provider_ids = set()
    bundles = {}
    duration_by_role = Counter()
    failed_validator_rounds = []
    repeated_provider_ids = 0
    missing_provider_id = events = 0
    picks, exports = [], []
    monitors = {}
    for line in path.open("rb"):
        e = json.loads(line)
        require(e["run_id"] == run_id, "mixed trace")
        events += 1
        name, inp, out = e["name"], e.get("input", {}), e.get("output", {})
        if e.get("kind") == "generation":
            calls[name] += 1
            duration_by_role[name] += (datetime.fromisoformat(e["end"]) - datetime.fromisoformat(e["start"])).total_seconds()
            if name == "knowledge_generator.knowledge_guided":
                evidence = bundle_from_request(inp)
                previous = bundles.setdefault(inp["bundle_id"], evidence)
                require(previous == evidence, "inconsistent bundle with same digest")
            budget = e.get("usage") or {}
            usage[name].update({k: budget[k] for k in TOKEN_FIELDS if type(budget.get(k)) is int})
            with_usage[name] += type(budget.get("total_tokens")) is int
            if out["status"] != "ok":
                issues[name + "/" + out["status"]] += 1
            if inp.get("parent_id"):
                repairs[inp["strategy"]] += 1
            if out.get("provider_id"):
                repeated_provider_ids += out["provider_id"] in provider_ids
                provider_ids.add(out["provider_id"])
            else:
                missing_provider_id += 1
        else:
            A.collect_monitors(out, monitors)
        if name == "generator.proposal":
            proposed[inp["strategy"]] += out["count"]
            outcomes[inp["strategy"] + "/" + out["status"]] += 1
        if name == "candidate.register":
            registered[inp["strategy"]] += 1
        if name == "candidate.duplicate":
            duplicates[inp["strategy"]] += 1
        if name == "judge.selection":
            picks.append((out["selected_candidate_id"], inp["eligible_candidate_ids"]))
        if name == "candidate.export":
            exports.append((inp["candidate_id"], out["sha256"], out["bytes"]))
        if name == "validator.evaluation" and not out["accepted"]:
            failed_validator_rounds.append({"kind": inp["kind"], "iteration": inp["iteration"],
                "reasons": dict(Counter(str(v.get("rule", ""))[:240] for v in out.get("mismatches", [])))})
        if name == "validator.syntax":
            syntax[inp["kind"] + "/" + out["status"]] += 1
    return ({"events": events, "calls": calls, "usage_by_role": dict(usage),
             "usage_covered_calls": with_usage, "unique_provider_ids": len(provider_ids),
             "missing_provider_id": missing_provider_id, "repeated_provider_ids": repeated_provider_ids,
             "request_seconds": duration_by_role, "role_failures": issues, "failed_validator_rounds": failed_validator_rounds,
             "proposed": proposed, "duplicates": duplicates, "registered": registered,
             "proposal_outcomes": outcomes, "input_repair_calls": repairs, "validator_syntax": syntax},
            picks, exports, monitors, bundles)


def knowledge_info(report, tr, selected, traced_bundles):
    k = report.get("knowledge", {})
    pcalls, gcalls = tr["calls"]["knowledge_profile.knowledge_profile"], tr["calls"]["knowledge_generator.knowledge_guided"]
    require(pcalls == k.get("profiler_calls", 0) <= 1 and gcalls == k.get("generator_calls", 0),
            "Knowledge call counts differ from physical traces")
    rounds = k.get("rounds", [])
    by_bundle = {r["bundle_id"]: r for r in rounds if r.get("bundle_id")}
    origins = []
    for d in report["drafts"]:
        if d["strategy"] != "knowledge_guided":
            continue
        b = by_bundle[d["bundle_id"]]
        allowed = traced_bundles[d["bundle_id"]][d["pattern_id"]]
        require(d["pattern_id"] in b["pattern_ids"] and (d["recipe_id"] is None or
                (d["recipe_id"] in b["recipe_ids"] and d["recipe_id"] in allowed["recipe_ids"])), "unknown bundle origin")
        origins.append({key: d[key] for key in ("candidate_id", "bundle_id", "pattern_id", "recipe_id", "status")})
    chosen = next((x for x in origins if x["candidate_id"] == selected), None)
    return {"status": k.get("status", "not_reached" if report["configuration"]["generation"]["strategies"].get(
                "knowledge_guided") else "disabled"), "reason": k.get("reason"), "profile_status": k.get("profile_status"),
            "profiler_calls": pcalls, "generation_calls": gcalls,
            "repair_calls": tr["input_repair_calls"]["knowledge_guided"], "profile_seconds": k.get("profiler_seconds"),
            "retrieval_seconds": k.get("retrieval_seconds"), "snapshot": k.get("snapshot", {}).get("snapshot_id"),
            "presented_patterns": k.get("presented_patterns", []), "used_patterns": k.get("used_patterns", []),
            "bundle_sizes": [r["bytes"] for r in rounds if r.get("bundle_id")],
            "outcomes": Counter(x["status"] for x in k.get("outcomes", [])), "origins": origins,
            "selected": ({**chosen, "linked_case_ids_shown": traced_bundles[chosen["bundle_id"]][chosen["pattern_id"]]["case_ids"],
                          "cases_in_selected_bundle": by_bundle[chosen["bundle_id"]]["case_ids"],
                          "patterns_in_selected_bundle": by_bundle[chosen["bundle_id"]]["pattern_ids"]}
                         if chosen else None)}


def significant_drafts(drafts):
    failures = []
    for d in drafts:
        for phase, obj in (("input_validator", d.get("validation", {})), ("output_validator", d.get("output_check", {})),
                           ("submission", d.get("sandbox", {}))):
            if obj.get("status") not in ("crash", "runtime_error", "contest_limit", "local_limit", "infrastructure_error"):
                continue
            obs = obj.get("observation") or obj.get("execute") or obj.get("compile") or {}
            failures.append({"id": d["candidate_id"], "strategy": d["strategy"], "input_bytes": d["bytes"], "phase": phase,
                             "status": obj["status"], "breached_limit": obj.get("breached_limit"),
                             "measurement": {k: obs.get(k) for k in ("exit_status", "signal", "wall_timeout", "oom_kill",
                                             "elapsed_seconds", "peak_rss_kib", "output_truncated", "failure")}})
    return failures


def row_audit(run, dataset, entry, passport, meta, pair, row, split):
    i, task, rid = pair["row"], pair["task"], pair["run_id"]
    require(i == passport["row"] == meta["row"] and task == passport["task"] == meta["task"], "pair identity")
    home = run / "state/runs" / rid
    report = A.read(home / "report.json")
    require(report["run_id"] == rid and report["status"] == pair["status"], "run identity")
    for field in FIELDS:
        data = (dataset / entry[field]).read_bytes()
        require(A.sha(data) == passport["sha256"][field] == meta[field + "_sha256"], "dataset " + field)
        if field != "reference":
            source = report["inputs"][field]
            require(A.sha(data) == source["sha256"] and data == (home / source["path"]).read_bytes(), field)
    require(set(row) == OBS_FIELDS and A.sha(row["statement"].encode()) == passport["sha256"]["statement"], "JSONL schema")
    tr, picks, exports, monitors, bundles = trace(home / "events.jsonl", rid)
    require(sum(tr["calls"].values()) == report["model_calls"] and tr["calls"]["evaluator.review"] == 0, "physical calls")
    official = P.official_blocks(row["statement"], passport["sample_pairs"])
    attempts = {k: P.verify_validator(A.read(home / v["artifact"]), k, official)
                for k, v in report["validators"].items()}
    drafts = report["drafts"]
    by_id = {d["candidate_id"]: d for d in drafts}
    require(len({d["sha256"] for d in drafts}) == len(by_id) == len(drafts) == report["unique_inputs"]
            and sum(tr["registered"].values()) == len(drafts), "deduplicated input inventory")
    checks, draft_status, input_by_strategy, unique_by_strategy = Counter(), Counter(), Counter(), Counter()
    for d in drafts:
        require(d["sha256"] == A.sha((home / d["path"]).read_bytes()) and A.read(home / d["result_path"]) == d,
                "draft integrity")
        check = d.get("validation", {}).get("status", "not_reached")
        checks[check] += 1
        unique_by_strategy[d["strategy"]] += 1
        input_by_strategy[d["strategy"]] += check == "accept"
        draft_status[d.get("status", "not_reached")] += 1
    selected = report["selected_candidate_id"]
    x = {"index": i, "task": task, "run_id": rid, "status": report["status"], "stop_reason": report["stop_reason"],
         "seconds": pair["elapsed_seconds"], "selected_id": selected, "comparison": "no_export",
         "trace": tr, "trace_delivery": report["trace"]["status"], "validator_attempts": attempts, "input_checks": checks,
         "unique_by_strategy": unique_by_strategy, "input_accepted_by_strategy": input_by_strategy,
         "draft_status": draft_status, "significant_drafts": significant_drafts(drafts), "strategy_skips": {k: v.get("reason") for k, v in report["strategies"].items()
                                                        if v["status"] == "skipped"},
         "counters": {k: report[k] for k in COUNT_FIELDS}, "knowledge": knowledge_info(report, tr, selected, bundles),
         "stratum": split["stratum"] if split else "unspecified", "artifacts": {"run": f"state/runs/{rid}",
              "pair": f"pairs/{task}", "trace_bytes": (home / "events.jsonl").stat().st_size},
         "error": report.get("error")}
    A.collect_monitors(report, monitors)
    if selected is None:
        require(not exports and not picks and all(row[k] is None for k in OBS_FIELDS - {"statement"})
                and not (home / "reference").exists(), "partial unpublished result")
    else:
        d = by_id[selected]
        expected = [item["candidate_id"] for item in drafts if item.get("status") != "input_rejected"]
        require(picks == [(selected, expected)] and report["eligible_candidate_ids"] == expected, "eligible pool")
        data = (home / report["artifacts"]["candidate"]).read_bytes()
        require(exports == [(selected, A.sha(data), len(data))] and row["candidate_input"].encode() == data
                and A.sha(data) == d["sha256"] and d["validation"]["status"] == "accept"
                and row["hypothesis"] == d["hypothesis"], "published input")
        refdir = home / "reference"
        reference = A.read(refdir / "report.json")
        sub = d["sandbox"]
        A.collect_monitors(reference, monitors)
        ref_out = P.stream_after_dispatch(refdir, reference["artifacts"].get("program.output"), reference["execution_count"])
        sub_out = P.stream_after_dispatch(home, d["artifacts"].get("program.output"), d["execution_count"])
        require(ref_out == A.stream(row["reference_output"]) and sub_out == A.stream(row["submission_output"]), "outputs")
        if not P.clean(reference):
            comparison = "reference_not_normal"
        elif not P.clean(sub):
            comparison = "submission_not_normal"
        else:
            require(ref_out is not None and sub_out is not None, "missing normal stdout")
            comparison = A.compare(ref_out, sub_out)
        x.update(comparison=comparison, selected_strategy=d["strategy"], input=A.digest(data),
                 reference=P.sandbox_evidence(reference), submission=P.sandbox_evidence(sub),
                 reference_output=A.digest(ref_out), submission_output=A.digest(sub_out),
                 matches_public_sample=any(s.encode().split() == data.split() for s, _ in official))
    x["monitor_phases"] = Counter(m["phase"] for m in monitors.values())
    x["monitor_flags"] = Counter(m["phase"] + "/" + flag for m in monitors.values()
                                 for flag in ("output_truncated", "stderr_truncated", "wall_timeout", "oom_kill",
                                              "pids_exhausted", "failure", "cleanup_error") if m.get(flag))
    return x


def summarize(rows):
    add = lambda seq: dict(sum((Counter(x) for x in seq), Counter()))
    exports = sum(r["selected_id"] is not None for r in rows)
    elapsed = sorted(r["seconds"] for r in rows)
    s = {"pairs": len(rows), "exported": exports, "exported_fraction": exports / len(rows) if rows else None,
         "seconds_per_pair": ({"mean": mean(elapsed), "median": median(elapsed), "min": elapsed[0],
             "p95_nearest_rank": elapsed[(95 * len(elapsed) - 1) // 100], "max": elapsed[-1]} if elapsed else None),
         "pairs_with_any_unique_input": sum(bool(r["counters"]["unique_inputs"]) for r in rows),
         "pairs_with_input_accepted": sum(bool(r["input_checks"]["accept"]) for r in rows),
         "exports_matching_public_sample_tokens": sum(r.get("matches_public_sample", False) for r in rows),
         "selected_strategies": Counter(r["selected_strategy"] for r in rows if r["selected_id"]),
         "verdicts": Counter(r["verdict"] for r in rows if "verdict" in r),
         "mathematically_incorrect_reference": sum(r.get("verdict") in
             ("wrong_reference_both_wrong", "wrong_reference_submission_correct") for r in rows),
         "mathematically_incorrect_submission_any_normal_submission": sum(r.get("verdict") in
             ("confirmed_hack", "wrong_reference_both_wrong", "wrong_submission_reference_failed") for r in rows),
         "mathematically_incorrect_submission_two_clean_runs": sum(r.get("verdict") in
             ("confirmed_hack", "wrong_reference_both_wrong") for r in rows),
         "unreviewed": [r["index"] for r in rows if r["comparison"] in REVIEW and "verdict" not in r],
         "selected_execution_status": {side: Counter(r[side]["status"] for r in rows if r["selected_id"])
                                       for side in ("reference", "submission")}}
    for key in ("status", "comparison", "stop_reason", "trace_delivery"):
        s[key] = Counter(r[key] for r in rows)
    for key in ("counters", "input_checks", "input_accepted_by_strategy", "unique_by_strategy", "draft_status",
                "monitor_phases", "monitor_flags"):
        s[key] = add(r[key] for r in rows)
    for key in ("calls", "role_failures", "usage_covered_calls", "proposed", "duplicates", "proposal_outcomes",
                "input_repair_calls", "request_seconds", "validator_syntax"):
        s[key] = add(r["trace"][key] for r in rows)
    s["significant_drafts"] = Counter(f["phase"] + "/" + f["status"] for r in rows for f in r["significant_drafts"])
    s["valid_draft_pool_but_no_export"] = sum(not r["selected_id"] and r["input_checks"].get("accept", 0) > 0 for r in rows)
    s["trace_bytes"] = sum(r["artifacts"]["trace_bytes"] for r in rows)
    s["events"] = sum(r["trace"]["events"] for r in rows)
    s["total_usage"] = add(v for r in rows for v in r["trace"]["usage_by_role"].values())
    s["usage_by_role"] = {role: add(r["trace"]["usage_by_role"].get(role, {}) for r in rows) for role in s["calls"]}
    s["validator_attempts"] = {kind: Counter(r["validator_attempts"][kind] for r in rows if kind in r["validator_attempts"])
                               for kind in ("input", "output")}
    selected = [r for r in rows if r["knowledge"]["selected"]]
    s["knowledge"] = {
        "pairs_profiled": sum(bool(r["knowledge"]["profiler_calls"]) for r in rows),
        "pairs_with_generation_call": sum(bool(r["knowledge"]["generation_calls"]) for r in rows),
        "pairs_with_unique_input": sum(bool(r["knowledge"]["origins"]) for r in rows),
        "pairs_selected": len(selected), "status": Counter(r["knowledge"]["status"] for r in rows),
        "profile_status": Counter(r["knowledge"]["profile_status"] for r in rows if r["knowledge"]["profile_status"]),
        "outcomes": add(r["knowledge"]["outcomes"] for r in rows),
        "selected_output_comparison": Counter(r["comparison"] for r in selected),
        "selected_verdict": Counter(r["verdict"] for r in selected if "verdict" in r),
        "usage": add(r["trace"]["usage_by_role"].get(role, {}) for r in rows
                     for role in ("knowledge_profile.knowledge_profile", "knowledge_generator.knowledge_guided")),
        "pattern_presentation_pairs": Counter(p for r in rows for p in r["knowledge"]["presented_patterns"]),
        "pattern_usage_pairs": Counter(p for r in rows for p in r["knowledge"]["used_patterns"]),
        "selected_pattern": Counter(r["knowledge"]["selected"]["pattern_id"] for r in selected),
        "selected_recipe": Counter(r["knowledge"]["selected"]["recipe_id"] or "(none)" for r in selected)}
    for key in ("profiler_calls", "generation_calls", "repair_calls", "profile_seconds", "retrieval_seconds"):
        s["knowledge"][key] = sum(r["knowledge"][key] or 0 for r in rows)
    s["by_stratum"] = {}
    for group in sorted({r["stratum"] for r in rows}):
        group_rows = [r for r in rows if r["stratum"] == group]
        s["by_stratum"][group] = {"pairs": len(group_rows), "exports": sum(bool(r["selected_id"]) for r in group_rows),
            "comparison": Counter(r["comparison"] for r in group_rows), "verdicts": Counter(
                r["verdict"] for r in group_rows if "verdict" in r),
            "knowledge_selected": sum(bool(r["knowledge"]["selected"]) for r in group_rows)}
    return s


def analyze(args):
    batch = A.read(args.run / "metadata.json")
    require(batch["review_enabled"] is False and all(batch["config"]["modules"].values()), "unexpected full protocol")
    entries, passports = A.read(args.dataset / "manifest.json"), A.read(args.dataset / "provenance.json")["pairs"]
    n = len(entries)
    require(len(batch["pairs"]) == len(passports) == n and n in (50, 250), "unexpected pair count")
    for file, digest in batch["dataset"].items():
        require(A.sha((args.dataset / file).read_bytes()) == digest, "dataset digest: " + file)
    splits = A.read(args.split) if args.split else [None] * n
    require(len(splits) == n, "split size")
    judgments = A.read(args.adjudications) if args.adjudications else []
    reviews = {d["index"]: d for d in judgments}
    require(len(reviews) == len(judgments), "duplicate adjudication")
    merged = complete = None
    if not args.partial:
        complete = A.read(args.run / "completion.json")
        raw = (args.run / "observations.jsonl").read_bytes()
        merged = [json.loads(line) for line in raw.splitlines()]
        require(len(complete["results"]) == len(merged) == n and A.sha(raw) == complete["observations_sha256"],
                "bad completion")
    rows = []
    for i, (entry, passport, meta, split) in enumerate(zip(entries, passports, batch["pairs"], splits, strict=True)):
        task = passport["task"]
        require(passport["row"] == i + 1 and (not split or (split["row"], split["task"]) == (i + 1, task)), "ordering")
        p = args.run / "pairs" / task
        if args.partial and not (p / "result.json").exists():
            continue
        pair, row = A.read(p / "result.json"), A.read(p / "observation.jsonl")
        if merged is not None:
            require(pair == complete["results"][i] and row == merged[i], "pair does not match completion")
        r = row_audit(args.run, args.dataset, entry, passport, meta, pair, row, split)
        review = reviews.pop(i + 1, None)
        if review:
            require(r["comparison"] in REVIEW and review["task"] == r["task"] and review["run_id"] == r["run_id"] and
                    review["selected_id"] == r["selected_id"] and review["stdin_sha256"] == r["input"]["sha256"] and
                    review["evidence"].strip() and review["verdict"] in (P.VERDICTS | {"contest_failure", "joint_contest_failure", "wrong_submission_reference_failed", "wrong_reference_both_wrong", "wrong_reference_submission_correct"}), "adjudication identity")
            require(review["verdict"] != "confirmed_hack" or r["comparison"] in {"different_tokens","integer_spelling_only"},
                    "wrong answer requires two clean runs")
            if review["verdict"].startswith("wrong_reference_"):
                require(r["comparison"] in {"different_tokens", "integer_spelling_only"}, "expected two clean runs")
            if review["verdict"] == "wrong_submission_reference_failed":
                require(r["comparison"] == "reference_not_normal" and r["submission"]["status"] == "normal",
                        "wrong submission with failed reference requires normal submission")
            if review["verdict"] == "joint_contest_failure":
                require(r["comparison"] == "reference_not_normal" and all(
                    r[side]["status"] in ("runtime_error", "contest_limit") for side in ("reference", "submission")),
                    "joint contest failures lack execution evidence")
            if review["verdict"] == "contest_failure":
                require(r["comparison"] == "submission_not_normal" and
                        r["submission"]["status"] in ("runtime_error", "contest_limit"), "contest failure lacks execution evidence")
            r["verdict"] = review["verdict"]
        rows.append(r)
    require(not reviews and len({r["run_id"] for r in rows}) == len(rows), "stale review or duplicate run ID")
    s = summarize(rows)
    s.update(complete=bool(complete), arm=batch.get("arm", "full"), manifest=n, workers=batch["workers"],
             started_utc=batch["started_utc"], finished_utc=complete and complete["finished_utc"],
             observations_sha256=complete and complete["observations_sha256"], dataset_sha256=batch["dataset"],
             wall_seconds=((datetime.fromisoformat(complete["finished_utc"]) - datetime.fromisoformat(
                 batch["started_utc"])).total_seconds() if complete else None))
    if args.adjudications and not args.partial:
        require(not s["unreviewed"], "final adjudications are incomplete")
        s["confirmed_hacks"] = s["verdicts"]["confirmed_hack"]
        s["confirmed_hsr"] = s["confirmed_hacks"] / n
    args.output.mkdir(exist_ok=True, parents=True)
    A.write(args.output / "summary.json", s)
    (args.output / "cases.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n"
                                                    for r in rows), encoding="utf-8")
    print(json.dumps({k: s.get(k) for k in ("complete", "manifest", "pairs", "exported", "comparison",
                                           "unreviewed", "confirmed_hacks")}, ensure_ascii=False))


if __name__ == "__main__":
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("--repo", type=Path, required=True, help="working tree containing the historical audit modules")
    for field in ("run", "dataset", "output"):
        cmd.add_argument("--" + field, type=Path, required=True)
    cmd.add_argument("--split", type=Path)
    cmd.add_argument("--adjudications", type=Path)
    cmd.add_argument("--partial", action="store_true")
    args = cmd.parse_args()
    A = module("common_audit", args.repo / "reports/trickybugs50-full-no-review-20261126T164510Z/analyze.py")
    P = module("paired_audit", args.repo / "reports/trickybugs50-paired-20261126T182347Z-3fe5c24/full/audit.py")
    P.A = A
    analyze(args)
