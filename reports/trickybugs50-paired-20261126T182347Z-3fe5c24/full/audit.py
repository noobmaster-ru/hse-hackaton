"""Audit full_eval artifacts, including recovery from a malformed generator response. Read-only by default."""

import argparse
from collections import Counter
import csv
from datetime import datetime
import importlib.util
import json
import re
from pathlib import Path
from statistics import mean, median
import sys


PRIOR = "reports/trickybugs50-full-no-review-20261126T164510Z"
ONE_SHOT = "reports/trickybugs50-single-llm-20261126T1651Z-GswP73"
MISMATCH = "different_tokens"
ABNORMAL = {"reference_not_normal", "submission_not_normal"}
VERDICTS = {"confirmed_hack", "invalid_input", "no_hack", "local_limit", "unknown"}


def stream_after_dispatch(directory, artifact, execution_count):
    if artifact is None or execution_count == 0:
        return None
    return (directory / artifact).read_bytes()


def clean(result):
    obs = result.get("execute", {})
    return (result["status"] == "normal" and result["execution_count"] == 1
            and obs.get("exit_status") == 0 and obs.get("signal") in (0, None)
            and not any(obs.get(k) for k in ("output_truncated", "stderr_truncated", "wall_timeout",
                                             "oom_kill", "pids_exhausted", "failure")))


def sandbox_evidence(result):
    values = A.execution_evidence(result)
    obs = result.get("execute", {})
    values.update({k: obs.get(k) for k in ("output_truncated", "stderr_truncated", "wall_timeout", "failure")})
    values["output_limit"] = obs.get("limits", {}).get("output_bytes_per_stream")
    return values


def trace_evidence(log, run_id):
    accepted, call_failures, handled, picks, exports = set(), {}, [], [], []
    syntax, syntax_errors, construction, fixtures, calls, usage = Counter(), [], Counter(), Counter(), Counter(), Counter()
    usage_known = event_count = 0
    llm_outcomes, llm_issues = Counter(), []
    observations = {}
    for line in log.open("rb"):
        event = json.loads(line)
        A.require(event["run_id"] == run_id, "mixed trace")
        event_count += 1
        name, inp, out = event["name"], event.get("input", {}), event.get("output", {})
        if name == "input.check" and out["status"] == "accept":
            accepted.add(inp["candidate_id"])
        if event.get("kind") == "generation":
            calls[name] += 1
            llm_outcomes[name + "/" + out["status"]] += 1
            if out["status"] != "ok":
                llm_issues.append({"name": name, "status": out["status"], "reason": out.get("error"),
                                   "finish": out.get("finish_reason"), "call_id": inp.get("call_id")})
            u = event.get("usage") or {}
            usage.update({k: v for k, v in u.items() if k.endswith("_tokens") and type(v) is int})
            usage_known += "total_tokens" in u
            if name.startswith("generator.") and out["status"] == "malformed_response":
                call_failures[inp["call_id"]] = out["error"]
        else:
            A.collect_monitors(out, observations)
        if name == "generator.proposal" and out["status"] == "malformed_response":
            A.require(out["count"] == 0 and out["reason"] == call_failures[inp["call_id"]], "unmatched proposal failure")
            handled.append({"call": inp["call_id"], "strategy": inp["strategy"], "round": inp["round"],
                            "reason": out["reason"], "eligible_before": sorted(accepted)})
        if name == "validator.syntax":
            syntax[inp["kind"] + "/" + out["status"]] += 1
            if out["status"] != "ok":
                syntax_errors.append({"kind": inp["kind"], "iteration": inp["iteration"], "error": out.get("error")})
        if name == "validator.construction":
            construction[inp["kind"] + "/" + out["construction"]] += 1
        if name == "validator.fixture":
            key = inp["kind"] + "/" + inp["fixture"]["category"] + ("/pass" if out["agrees"] else "/fail")
            fixtures[key] += 1
        if name == "judge.selection":
            picks.append((out["selected_candidate_id"], inp["eligible_candidate_ids"]))
        if name == "candidate.export":
            exports.append((inp["candidate_id"], out["sha256"], out["bytes"]))
    A.require({f["call"] for f in handled} == set(call_failures), "generator failure without recovery record")
    return ({"events": event_count, "calls": calls, "usage": usage, "usage_known": usage_known,
             "fixture_checks": fixtures, "construction": construction, "syntax": syntax,
             "syntax_errors": syntax_errors, "handled": handled, "llm_outcomes": llm_outcomes, "issues": llm_issues}, picks, exports, observations)


def known_inputs(repo):
    known = {}
    for method, subdir in (("previous_full", PRIOR), ("previous_baseline", ONE_SHOT)):
        records = A.read(repo / subdir / "adjudications.json")
        rows = [json.loads(line) for line in (repo / subdir / "observations.jsonl").open("rb")]
        for record in records:
            if record["verdict"] != "confirmed_hack":
                continue
            row = rows[record["index"] - 1]
            # Baseline sidecar identifies the claim by row, run and input SHA. Task comes from the shared manifest.
            raw = row["candidate_stdin"].encode()
            A.require(A.sha(raw) == record["stdin_sha256"], "historical input digest")
            known[(record["index"], A.sha(raw))] = {
                "method": method, "run_id": record["run_id"], "input_tokens": raw.split(),
                "reference": A.stream(row["reference_stdout"]),
                "submission": A.stream(row["submission_stdout"]), "statement_sha256": A.sha(row["statement"].encode()),
            }
    historical = repo / "reports/trickybugs50-20261124T212259Z-ykm09fx_"
    row_hashes = A.read(historical / "observations-summary.json")["row_index"]
    with (historical / "cases.csv").open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            if row["comparison"] != "different_tokens":
                continue
            i = int(row["row"])
            hashes = row_hashes[i - 1]
            ref, sub = row["reference_stdout"].encode(), row["submission_stdout"].encode()
            A.require(A.sha(row["stdin"].encode()) == hashes["stdin_sha256"] and A.sha(ref) == hashes["reference_sha256"]
                      and A.sha(sub) == hashes["submission_sha256"], "historical published witness")
            known[(i, hashes["stdin_sha256"])] = {
                "method": "first_full_nov24", "run_id": row["run_id"], "input_tokens": row["stdin"].encode().split(),
                "reference": ref, "submission": sub,
                "statement_sha256": hashes["statement_sha256"],
            }
    return known


def official_blocks(statement, sample_count):
    headings = list(re.finditer(r"^Sample (Input|Output) ([0-9]+)[ \t]*\n", statement, re.M))
    A.require([(m[1], int(m[2])) for m in headings] == [(k, i) for i in range(1, sample_count + 1)
                                                        for k in ("Input", "Output")], "official sample headings")
    blocks = []
    for i, m in enumerate(headings):
        if i + 1 < len(headings):
            end = headings[i + 1].start()
            A.require(statement[end - 2:end] == "\n\n", "sample display separator")
            blocks.append(statement[m.end():end - 1])
        else:
            blocks.append(statement[m.end():])
    return list(zip(blocks[::2], blocks[1::2]))


def verify_validator(artifact, kind, official):
    sample_count = len(official)
    fixtures = [f for f in artifact["fixtures"] if f["category"] == "official_sample"]
    A.require(len(fixtures) == sample_count and artifact["checks"]["review_enabled"] is False, "validator evidence")
    for i, (fixture, (data, output)) in enumerate(zip(fixtures, official), 1):
        A.require(fixture["number"] == i and fixture["input"] == data and fixture["expected"] is True
                  and fixture["observed"] == "accept" and (kind == "input" or fixture["output"] == output),
                  "validator fixture differs from official text")
    return 1 + artifact["iteration"]


def inspect_pair(run, dataset, entry, passport, meta_pair, result, row, known):
    task, rid, index = result["task"], result["run_id"], result["row"]
    home = run / "state/runs" / rid
    report = A.read(home / "report.json")
    A.require(index == passport["row"] == meta_pair["row"] and task == passport["task"] == meta_pair["task"]
              and rid == report["run_id"] and report["status"] == result["status"], "row identity")
    for f in ("statement", "submission", "reference"):
        data = (dataset / entry[f]).read_bytes()
        A.require(A.sha(data) == passport["sha256"][f] == meta_pair[f + "_sha256"], task + ": input digest")
        if f != "reference":
            archived = report["inputs"][f]
            A.require(archived["sha256"] == A.sha(data) and (home / archived["path"]).read_bytes() == data,
                      task + ": pipeline inputs")
    A.require(set(row) == {"statement", "hypothesis", "candidate_input", "reference_output", "submission_output"}
              and A.sha(row["statement"].encode()) == passport["sha256"]["statement"], task + ": JSONL schema")
    tr, picks, exports, monitors = trace_evidence(home / "events.jsonl", rid)
    A.require(sum(tr["calls"].values()) == report["model_calls"] and tr["calls"]["evaluator.review"] == 0,
              task + ": call count")
    A.collect_monitors(report, monitors)
    drafts = report["drafts"]
    selected = report.get("selected_candidate_id")
    official = official_blocks(row["statement"], passport["sample_pairs"])
    row_data = {
        "index": index, "task": task, "run_id": rid, "status": report["status"], "error": report.get("error"),
        "seconds": result["elapsed_seconds"], "selected_id": selected, "comparison": "no_export",
        "stop_reason": report["stop_reason"], "trace_delivery": report["trace"]["status"], "trace": tr,
        "counters": {k: report[k] for k in ("model_calls", "judge_calls", "unique_inputs", "submission_jobs",
                                            "completed_executions", "python_jobs", "diagnostic_builds")},
        "acceptance_attempt": {k: verify_validator(A.read(home / v["artifact"]), k, official)
                               for k, v in report["validators"].items()},
        "draft_status": Counter(d["status"] for d in drafts), "known_drafts": [], "token_equivalent_historical_inputs": [],
        "strategies": {k: v for k, v in report["strategies"].items()},
    }
    pool = {d["candidate_id"] for d in drafts if d["status"] != "input_rejected"}
    for d in drafts:
        data = (home / d["path"]).read_bytes()
        A.require(A.sha(data) == d["sha256"] and A.read(home / d["result_path"]) == d, task + ": draft artifact")
        possibilities = [(digest, past) for (i, digest), past in known.items() if i == index and digest != d["sha256"]]
        if possibilities:
            tokens = data.split()
            for digest, item in possibilities:
                if tokens == item["input_tokens"]:
                    row_data["token_equivalent_historical_inputs"].append({
                        "previous_method": item["method"], "previous_input_sha256": digest,
                        "candidate_id": d["candidate_id"], "input_sha256": d["sha256"],
                        "selected": selected == d["candidate_id"],
                    })
        past = known.get((index, d["sha256"]))
        if past:
            artifact = d["artifacts"].get("program.output")
            sub_out = stream_after_dispatch(home, artifact, d["execution_count"])
            A.require(past["statement_sha256"] == passport["sha256"]["statement"], task + ": historical identity")
            row_data["known_drafts"].append({
                "previous_method": past["method"], "previous_run": past["run_id"], "candidate_id": d["candidate_id"],
                "input_sha256": d["sha256"], "strategy": d["strategy"], "selected": d["candidate_id"] == selected,
                "normal_submission": clean(d["sandbox"]) if d.get("sandbox") else False,
                "same_observed_wrong_output": sub_out is not None and sub_out == past["submission"],
                "previous_reference": past["reference"].decode(), "previous_submission": past["submission"].decode(),
            })
    if selected is None:
        A.require(not picks and not exports and "candidate" not in report["artifacts"] and not (home / "reference").exists()
                  and all(v is None for k, v in row.items() if k != "statement"), task + ": partial export")
    else:
        A.require(len(picks) == 1 and picks[0][0] == selected and set(picks[0][1]) == pool ==
                  set(report["eligible_candidate_ids"]), task + ": judge pool or pick")
        for failure in tr["handled"]:
            A.require(set(failure["eligible_before"]) <= pool, task + ": eligible draft disappeared after malformed proposal")
        d, = [d for d in drafts if d["candidate_id"] == selected]
        data = (home / report["artifacts"]["candidate"]).read_bytes()
        A.require(exports == [(selected, A.sha(data), len(data))] and d["validation"]["status"] == "accept"
                  and d["sha256"] == A.sha(data) and row["candidate_input"].encode() == data and
                  row["hypothesis"] == d["hypothesis"], task + ": selected input")
        ref_home = home / "reference"
        ref, sub = A.read(ref_home / "report.json"), d["sandbox"]
        A.collect_monitors(ref, monitors)
        ref_out = stream_after_dispatch(ref_home, ref["artifacts"].get("program.output"), ref["execution_count"])
        sub_out = stream_after_dispatch(home, d["artifacts"].get("program.output"), d["execution_count"])
        A.require(ref_out == A.stream(row["reference_output"]) and sub_out == A.stream(row["submission_output"]),
                  task + ": chosen output capture")
        if not clean(ref):
            outcome = "reference_not_normal"
        elif not clean(sub):
            outcome = "submission_not_normal"
        else:
            A.require(ref_out is not None and sub_out is not None, task + ": missing output after normal exit")
            outcome = A.compare(ref_out, sub_out)
        same_bytes, same_tokens = [], []
        for number, (example, _) in enumerate(official, 1):
            ex = example.encode()
            if data == ex:
                same_bytes.append(number)
            if data.split() == ex.split():
                same_tokens.append(number)
        row_data.update(official_inputs_same_bytes=same_bytes, official_inputs_same_tokens=same_tokens, comparison=outcome, selected_strategy=d["strategy"], input=A.digest(data),
                        reference_output=A.digest(ref_out), submission_output=A.digest(sub_out),
                        reference=sandbox_evidence(ref), submission=sandbox_evidence(sub),
                        selected_eligible_before_error=any(selected in f["eligible_before"] for f in tr["handled"]))
    row_data["monitor_phases"] = Counter(m["phase"] for m in monitors.values())
    row_data["monitor_flags"] = Counter(m["phase"] + "/" + f for m in monitors.values()
                                        for f in ("output_truncated", "stderr_truncated", "wall_timeout", "oom_kill",
                                                  "pids_exhausted", "failure", "cleanup_error") if m.get(f))
    return row_data


def analyze(args):
    m = A.read(args.run / "metadata.json")
    manifest, passports = A.read(args.dataset / "manifest.json"), A.read(args.dataset / "provenance.json")["pairs"]
    previous = A.read(args.repo / PRIOR / "metadata.json")
    A.require(len(manifest) == len(passports) == len(m["pairs"]) == len(previous["pairs"]) == 50
              and m["review_enabled"] is False and m["dataset"] == previous["dataset"], "batch provenance")
    for name, digest in m["dataset"].items():
        A.require(A.sha((args.dataset / name).read_bytes()) == digest, "changed " + name)
    known = known_inputs(args.repo)
    rows, complete, merged = [], None, None
    if not args.partial:
        complete = A.read(args.run / "completion.json")
        raw = (args.run / "observations.jsonl").read_bytes()
        merged = [json.loads(line) for line in raw.split(b"\n") if line]
        A.require(len(merged) == len(complete["results"]) == 50 and A.sha(raw) == complete["observations_sha256"],
                  "incomplete observations")
    for i, (entry, passport, meta_pair, historic) in enumerate(zip(manifest, passports, m["pairs"], previous["pairs"])):
        A.require(all(passport["sha256"][f] == historic[f + "_sha256"] for f in ("statement", "reference", "submission")),
                  "historical source mismatch")
        p = args.run / "pairs" / passport["task"]
        if args.partial and not (p / "result.json").exists():
            continue
        record, row = A.read(p / "result.json"), A.read(p / "observation.jsonl")
        if merged is not None:
            A.require(row == merged[i] and record == complete["results"][i], "case-to-batch mismatch")
        rows.append(inspect_pair(args.run, args.dataset, entry, passport, meta_pair, record, row, known))
    A.require(len({r["run_id"] for r in rows}) == len(rows), "duplicate run IDs")
    times = [r["seconds"] for r in rows]
    handled = [f for r in rows for f in r["trace"]["handled"]]
    review_list = [] if args.adjudications is None else A.read(args.adjudications)
    reviews = {r["index"]: r for r in review_list}
    A.require(len(reviews) == len(review_list), "duplicate adjudications")
    for row in rows:
        v = reviews.pop(row["index"], None)
        if v:
            A.require(row["comparison"] in {MISMATCH, *ABNORMAL} and v["task"] == row["task"] and
                      v["run_id"] == row["run_id"] and v["selected_id"] == row["selected_id"] and
                      v["stdin_sha256"] == row["input"]["sha256"] and v["evidence"].strip() and
                      v["verdict"] in VERDICTS, "unmatched adjudication")
            if v["verdict"] == "confirmed_hack":
                A.require(row["comparison"] == MISMATCH, "confirmed output mismatch requires two clean runs")
            row["verdict"] = v["verdict"]
    A.require(not reviews, "unused adjudications")
    summary = {
        "complete": complete is not None, "pairs": len(rows), "source_files_verified": 3 * len(rows),
        "manifest_sha256": m["dataset"]["manifest.json"], "review_enabled": m["review_enabled"],
        "observations_sha256": complete and complete["observations_sha256"], "start": m["started_utc"],
        "finish": complete and complete["finished_utc"], "workers": m["workers"],
        "status": Counter(r["status"] for r in rows), "comparison": Counter(r["comparison"] for r in rows),
        "terminal_errors": Counter(r["error"]["detail"] for r in rows if r["error"]),
        "selected_strategies": Counter(r["selected_strategy"] for r in rows if r["selected_id"]),
        "trace_delivery": Counter(r["trace_delivery"] for r in rows), "local_events": sum(r["trace"]["events"] for r in rows),
        "usage_covered_calls": sum(r["trace"]["usage_known"] for r in rows),
        "generator_malformed_by_strategy": Counter(f["strategy"] for f in handled),
        "generator_malformed_reason": Counter(f["reason"] for f in handled),
        "pairs_with_malformed_proposal": sum(bool(r["trace"]["handled"]) for r in rows),
        "pairs_exported_after_malformed": sum(bool(r["selected_id"] and r["trace"]["handled"]) for r in rows),
        "exports_with_preexisting_pool_at_error": sum(bool(r["selected_id"]) and
            any(f["eligible_before"] for f in r["trace"]["handled"]) for r in rows),
        "pairs_with_malformed_and_no_export": sum(bool(r["trace"]["handled"]) and not r["selected_id"] for r in rows),
        "malformed_calls_with_eligible_input": sum(bool(f["eligible_before"]) for f in handled),
        "pairs_with_eligible_at_any_error": sum(any(f["eligible_before"] for f in r["trace"]["handled"]) for r in rows),
        "exports_eligible_before_malformed": sum(r.get("selected_eligible_before_error", False) for r in rows),
        "validator_attempts": {k: Counter(r["acceptance_attempt"][k] for r in rows if k in r["acceptance_attempt"])
                               for k in ("input", "output")},
        "verdicts": Counter(r["verdict"] for r in rows if "verdict" in r),
        "unreviewed_disagreements_or_abnormal": [r["index"] for r in rows if
                r["comparison"] in {MISMATCH, *ABNORMAL} and "verdict" not in r],
        "mean_seconds_per_pair": mean(times) if times else None, "median_seconds_per_pair": median(times) if times else None,
        "exports_matching_official_input_bytes": sum(bool(r.get("official_inputs_same_bytes")) for r in rows),
        "exports_matching_official_input_tokens": sum(bool(r.get("official_inputs_same_tokens")) for r in rows),
        "known_draft_matches": sum(len(r["known_drafts"]) for r in rows),
        "known_draft_matches_selected": sum(d["selected"] for r in rows for d in r["known_drafts"]),
    }
    for key in ("counters", "draft_status", "monitor_phases", "monitor_flags"):
        summary[key] = A.totals(r[key] for r in rows)
    for key in ("calls", "usage", "fixture_checks", "construction", "syntax", "llm_outcomes"):
        summary[key] = A.totals(r["trace"][key] for r in rows)
    summary["selected_execution_status"] = {
        side: Counter(r[side]["status"] for r in rows if r["selected_id"])
        for side in ("reference", "submission")
    }
    summary["strategy_calls"] = A.totals({k: v["calls"] for k, v in r["strategies"].items()} for r in rows)
    summary["strategy_skips"] = Counter(k + "/" + v["reason"] for r in rows
                                        for k, v in r["strategies"].items() if v.get("status") == "skipped")
    if complete and args.adjudications is not None:
        count = summary["verdicts"]["confirmed_hack"]
        exports = sum(bool(r["selected_id"]) for r in rows)
        summary["confirmed_hacks"] = count
        summary["confirmed_fraction_of_manifest"] = count / len(rows)
        summary["confirmed_fraction_of_exports"] = count / exports if exports else None
    if complete:
        summary["wall_seconds"] = (datetime.fromisoformat(summary["finish"]) - datetime.fromisoformat(summary["start"])).total_seconds()
    if args.output:
        args.output.mkdir(exist_ok=True, parents=True)
        A.write(args.output / "summary.json", summary)
        with (args.output / "cases.jsonl").open("w", encoding="utf-8") as out:
            for r in rows:
                out.write(json.dumps(r, ensure_ascii=False) + "\n")
    else:
        json.dump({"summary": summary, "cases": rows}, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("repo", "run", "dataset"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--adjudications", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    shared = importlib.util.spec_from_file_location("prior_audit", args.repo / PRIOR / "analyze.py")
    A = importlib.util.module_from_spec(shared)
    shared.loader.exec_module(A)
    analyze(args)
