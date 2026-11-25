"""Summarize validator-only production traces without exporting prompts or generated code."""

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path


SIDES = ("input", "output")
MODEL_OPERATIONS = {"builder.extract", "builder.build", "evaluator.review"}


def read_json(path):
    return json.loads(path.read_bytes())


def json_lines(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def model_call(event):
    out = event["output"]
    call = {"operation": event["name"], "status": out["status"]}
    if out.get("finish_reason"):
        call["finish_reason"] = out["finish_reason"]
    if call["status"] != "ok":
        # Application contract exceptions contain fixed text, field names, HTTP codes
        # or parser diagnostics. No provider message content is needed for the export.
        message = out["error"]
        if "Malformed OpenRouter" in message or "OpenRouter connection failed" in message:
            message = message.split("(")[0].strip()
        if message.startswith("Invalid JSON constant:"):
            message = "Invalid JSON constant"
        require(len(message) <= 220 and "\n" not in message and "://" not in message,
                "Unexpected model error format; inspect privately before publishing")
        call["error"] = message
    if call["status"] == "ok":
        raw = out["response"]
        try:
            json.loads(raw)
        except json.JSONDecodeError:
            call["recovered_json_wrapper"] = True
            call["trailing_end_response"] = raw.strip().endswith("END_RESPONSE")
    return call


def evaluation(out):
    return {"accepted": out["accepted"], "retained_fixtures": out["retained"],
            "reviewer_findings": len(out["findings"]),
            "fixture_mismatches": len(out["mismatches"]), "bad_labels": len(out["label_errors"])}


def fixture_check(event):
    fixture = event["input"]["fixture"]
    out = event["output"]
    check = {"category": fixture["category"], "expected": fixture["expected"],
             "observed": out["observed"]["status"], "agrees": out["agrees"]}
    rule = out["observed"].get("rule")
    if not out["agrees"] and rule:
        # Publish short rule messages only. Exclude source snippets and paths.
        if re.fullmatch(r"[\w .,()'+≤≥<>=-]{1,160}", rule):
            check["violated_rule"] = rule
        else:
            check["violated_rule_sha256"] = hashlib.sha256(rule.encode()).hexdigest()
    if out["observed"]["status"] == "crash":
        diagnostic = out["observed"].get("diagnostics", "")
        exceptions = re.findall(r"^([A-Za-z_][\w.]*(?:Error|Exception)):", diagnostic, re.M)
        check["exception"] = exceptions[-1] if exceptions else "unclassified"
    if event["input"]["kind"] == "input":
        check["nonempty_stdout"] = bool(fixture["stdout"])
    return check


def read_case(directory):
    result = read_json(directory / "result.json")
    events = json_lines(directory / "events.jsonl")
    attempts = {}
    extract = []
    cache, delivery = [], []
    for e in events:
        name = e["name"]
        inp, out = e.get("input", {}), e.get("output", {})
        require(not name.startswith(("generator.", "submission.", "reference.", "sandbox.dispatch", "sandbox.result")),
                f"Unexpected stage {name}")
        if name == "validator.cache":
            cache.append(out["status"])
        if name == "trace.delivery":
            delivery.append(out["status"])
        if name != "builder.extract" and (name in MODEL_OPERATIONS or name in
                {"validator.construction", "validator.syntax", "validator.fixture", "validator.evaluation"}):
            require(inp.get("validator_kind", inp.get("kind")) == result["kind"], f"Trace role differs in {directory}")
            n = inp["iteration"] + 1
            a = attempts.setdefault(n, {"attempt": n, "calls": [], "syntax": [], "fixtures": []})
        if name == "builder.extract":
            extract.append(model_call(e))
        elif name in MODEL_OPERATIONS:
            call = model_call(e)
            if name == "builder.build":
                last_message = inp["request"]["messages"][-1]["content"]
                call["syntax_feedback"] = last_message.startswith("Fix the syntax error reported below.")
            a["calls"].append(call)
        elif name == "validator.construction":
            a["construction"] = out["construction"]
            a["original_code_sha256"] = out["code_sha256"]
        elif name == "validator.syntax":
            error = out.get("error") or {}
            checks = {"status": out["status"], "automatic_repair": inp["automatic_repair"],
                      "code_sha256": inp["code_sha256"]}
            if error:
                checks.update(message=error["message"], line=error["line"], column=error["column"])
            a["syntax"].append(checks)
        elif name == "validator.fixture":
            a["fixtures"].append(fixture_check(e))
        elif name == "validator.evaluation":
            a["evaluation"] = evaluation(out)

    iterations = list(attempts.values())
    require(list(attempts) == list(range(1, len(iterations) + 1)), f"Iteration gap in {directory}")
    passed = [a["attempt"] for a in iterations if a.get("evaluation", {}).get("accepted")]
    n = result["accepted_iteration"]
    expected_attempt = n + 1 if n is not None else None
    require(cache == ["miss"], f"Expected one fresh generation in {directory}")
    require(passed == ([expected_attempt] if result["status"] == "accepted" else []),
            f"Acceptance differs between result and trace in {directory}")
    src_hash = None
    if result["status"] == "accepted":
        artifact_file = directory / "accepted-validator.json"
        require(hashlib.sha256(artifact_file.read_bytes()).hexdigest() == result["artifact_sha256"],
                f"Invalid artifact hash in {directory}")
        artifact = read_json(artifact_file)
        src_hash = hashlib.sha256(artifact["code"].encode()).hexdigest()
        checked = [s["code_sha256"] for a in iterations for s in a["syntax"] if s["status"] == "ok"]
        require(src_hash == checked[-1], f"Accepted source was not syntax-checked in {directory}")
    last_evaluation = next((a["evaluation"] for a in reversed(iterations) if "evaluation" in a), {})
    calls = extract + [c for a in iterations for c in a["calls"]]
    failed_calls = [c for c in calls if c["status"] != "ok"]
    if failed_calls:
        reason = failed_calls[-1]["operation"] + " / " + failed_calls[-1]["error"]
    elif result["status"] == "validator_failure":
        if iterations and iterations[-1]["syntax"] and iterations[-1]["syntax"][-1]["status"] == "syntax_error":
            reason = "syntax_error_at_budget"
        elif last_evaluation:
            reason = "evaluation_rejected_at_budget"
        else:
            reason = "validator_failure_before_evaluation"
    else:
        reason = result["status"]
    trace_hash = hashlib.sha256((directory / "events.jsonl").read_bytes()).hexdigest()
    require(trace_hash == result["trace_sha256"], f"Invalid trace hash in {directory}")
    return {"row": result["row"], "task": result["task"], "kind": result["kind"],
            "statement_sha256": result["statement_sha256"],
            "status": result["status"], "reason": reason, "accepted_attempt": expected_attempt,
            "accepted_code_sha256": src_hash, "extract": extract, "cache": cache, "trace_delivery": delivery,
            "attempts": iterations,
            "events_sha256": trace_hash}


def summarize(cases):
    counts = defaultdict(Counter)
    total_syntax_affected = 0
    for case in cases:
        counts["terminal_status"][case["status"]] += 1
        counts["terminal_reason"][case["reason"]] += 1
        counts["cache"].update(case["cache"])
        counts["trace_delivery"].update(case["trace_delivery"])
        affected = False
        nonempty_stdout = False
        source = None
        constructions = 0
        for call in case["extract"]:
            tally_call(counts, call)
        for a in case["attempts"]:
            n = str(a["attempt"])
            counts["attempts_started"][n] += 1
            if a.get("construction"):
                source = a["construction"]
                constructions += 1
                counts["constructions"][source] += 1
            else:
                counts["iterations_without_new_construction"][n] += 1
            for c in a["calls"]:
                tally_call(counts, c)
            for s in a["syntax"]:
                prefix = "automatic_recheck" if s["automatic_repair"] else "initial_check"
                counts["syntax_results"][prefix + "/" + s["status"]] += 1
                if "message" in s:
                    counts["syntax_errors"][s["message"]] += 1
                    affected = True
            if a["fixtures"]:
                for f in a["fixtures"]:
                    counts["fixture_calls"][f["observed"]] += 1
                    if f.get("nonempty_stdout"):
                        nonempty_stdout = True
                        counts["input_fixtures_with_nonempty_stdout"][str(f["agrees"])] += 1
                    if not f["agrees"]:
                        label = "accept" if f["expected"] else "reject"
                        counts["fixture_disagreements"][label + "_expected/" + f["observed"]] += 1
                    if "exception" in f:
                        counts["fixture_crashes"][f["exception"]] += 1
            if "evaluation" in a:
                e = a["evaluation"]
                counts["evaluation_rounds"]["accepted" if e["accepted"] else "rejected"] += 1
                for reason in ("reviewer_findings", "fixture_mismatches", "bad_labels"):
                    if e[reason]:
                        counts["evaluation_rounds_with_reason"][reason] += 1
                if e["accepted"]:
                    counts["accepted_on_attempt"][n] += 1
                    counts["accepted_by_last_construction"][source] += 1
                    counts["accepted_by_number_of_constructed_candidates"][str(constructions)] += 1
        if nonempty_stdout:
            counts["validators_with_nonempty_stdout_in_input_fixture"][case["status"]] += 1
        total_syntax_affected += affected
    syntax = counts["syntax_results"]
    return {"requested": len(cases), "validators_with_syntax_error": total_syntax_affected,
            "unmatched_closing_brace_diagnostics": counts["syntax_errors"]["unmatched '}'"],
            "successful_automatic_repairs": syntax["automatic_recheck/ok"],
            "model_calls_with_syntax_feedback": sum(counts["syntax_feedback_model_calls"].values()),
            "successful_model_calls_requiring_json_wrapper_recovery": sum(counts["wrapper_recoveries"].values()),
            **{k: dict(sorted(v.items())) for k, v in sorted(counts.items())}}


def tally_call(counts, c):
    op = c["operation"]
    counts["model_calls"][op + "/" + c["status"]] += 1
    if c.get("finish_reason"):
        counts["model_finish_reasons"][c["finish_reason"]] += 1
    if c.get("recovered_json_wrapper"):
        counts["wrapper_recoveries"][op] += 1
    if c.get("trailing_end_response"):
        counts["trailing_end_response_recoveries"][op] += 1
    if c.get("syntax_feedback"):
        counts["syntax_feedback_model_calls"][c["status"]] += 1


def aggregate(cases):
    require(len(cases) == 100, "Expected 100 validator tasks")
    pairs = defaultdict(dict)
    for c in cases:
        require(c["kind"] not in pairs[c["task"]], "Duplicate validator")
        pairs[c["task"]][c["kind"]] = c
    require(len(pairs) == 50 and all(set(p) == set(SIDES) for p in pairs.values()), "Incomplete pairs")
    pair_counts = Counter()
    for sides in pairs.values():
        accepted = [k for k in SIDES if sides[k]["status"] == "accepted"]
        pair_counts["+".join(accepted) or "neither"] += 1
    return {"task_pairs": len(pairs), "accepted_roles_by_task": dict(pair_counts),
            "all": summarize(cases), **{k: summarize([c for c in cases if c["kind"] == k]) for k in SIDES}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", nargs="?", type=Path, help="run root containing results and completion.json")
    parser.add_argument("out", nargs="?", type=Path)
    parser.add_argument("--verify", type=Path, metavar="REPORT", help="recount public cases and compare summary")
    args = parser.parse_args()
    if args.verify:
        counts = aggregate(json_lines(args.verify / "cases.jsonl"))
        published = read_json(args.verify / "summary.json")
        require(all(published[k] == v for k, v in counts.items()), "Counts differ from published summary")
        print("Verified 50 pairs and 100 outcome records.")
        return
    if not args.raw or not args.out:
        parser.error("provide RAW OUT to export or --verify REPORT to recount")
    meta = read_json(args.raw / "metadata.json")
    done = read_json(args.raw / "completion.json")
    result_files = list((args.raw / "results").glob("*/*/result.json"))
    require(done["records"] == 100 and sorted(done["results"]) ==
            sorted(f.relative_to(args.raw).as_posix() for f in result_files), "Incomplete completion marker")
    cases = sorted((read_case(p.parent) for p in result_files),
                   key=lambda c: (c["row"], SIDES.index(c["kind"])))
    expected = [(row["row"], row["task"], row["statement_sha256"], kind)
                for row in meta["ordered_tasks"] for kind in SIDES]
    require(expected == [(c["row"], c["task"], c["statement_sha256"], c["kind"]) for c in cases],
            "Ordered tasks differ from the recorded input snapshot")
    result = {**aggregate(cases),
              "source_git_revision": meta["source_git_revision"], "model": meta["config"]["model"],
              "validator_repair_budget": meta["config"]["repairs"]["validator"],
              "prompt_schema_sha256": meta["prompt_schema_sha256"], "sandbox_image": meta["image"],
              "started_utc": meta["started_utc"], "finished_utc": done["finished_utc"],
              "dataset_manifest_sha256": meta["manifest_sha256"], "dataset_provenance_sha256": meta["provenance_sha256"]}
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "cases.jsonl").open("w", encoding="utf-8") as stream:
        for case in cases:
            print(json.dumps(case, ensure_ascii=False, sort_keys=True, separators=(",", ":")), file=stream)
    (args.out / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
