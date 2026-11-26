"""Read-only audit of selected TrickyBugs50 results and the official-sample adapter on main."""

import argparse
import base64
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from statistics import mean, median


def read(path):
    return json.loads(path.read_bytes())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def stream(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value.encode("utf-8")
    require(value.get("encoding") == "base64", "unexpected stream representation")
    return base64.b64decode(value["data"], validate=True)


def observation(directory, result):
    capture = result.get("artifacts", {}).get("program.stdout")
    if result.get("execution_count") == 0 or capture is None:
        return None
    return (directory / capture).read_bytes()


def clean_exit(result):
    execution = result.get("execute", {})
    return (result.get("status") == "normal" and result.get("execution_count") == 1
            and execution.get("exit_status") == 0 and execution.get("signal") in (None, 0)
            and not any(execution.get(key) for key in ("failure", "stdout_truncated", "stderr_truncated",
                                                       "wall_timeout", "oom_kill", "pids_exhausted")))


def execution_evidence(result):
    obs = result.get("execute", {})
    return {"status": result["status"], "breached_limit": result.get("breached_limit"),
            "execution_count": result.get("execution_count"),
            "exit_status": obs.get("exit_status"), "signal": obs.get("signal"),
            "peak_rss_kib": obs.get("peak_rss_kib"), "wall_seconds": obs.get("elapsed_seconds"),
            "oom_kill": obs.get("oom_kill"), "memory_limit": obs.get("limits", {}).get("memory_mib"),
            "time_limit": obs.get("limits", {}).get("time_seconds")}


def normalized(token):
    if re.fullmatch(rb"[+-]?[0-9]+", token):
        number = token.lstrip(b"+-").lstrip(b"0") or b"0"
        return b"-" + number if token.startswith(b"-") and number != b"0" else number
    return token


def compare(reference, submission):
    if reference == submission:
        return "identical_bytes"
    ref, sub = reference.split(), submission.split()
    if ref == sub:
        return "whitespace_only"
    if [normalized(t) for t in ref] == [normalized(t) for t in sub]:
        return "integer_spelling_only"
    return "different_tokens"


def digest(data):
    return {"bytes": len(data), "sha256": sha(data)} if data is not None else None


def collect_monitors(value, monitors):
    if isinstance(value, list):
        for item in value:
            collect_monitors(item, monitors)
    elif isinstance(value, dict):
        if isinstance(value.get("container"), str) and isinstance(value.get("phase"), str) and "limits" in value:
            monitors[value["container"]] = value
        else:
            for item in value.values():
                collect_monitors(item, monitors)


def monitor_summary(monitors):
    phases, flags, affected, states = Counter(), Counter(), Counter(), Counter()
    wall_seconds = []
    for obs in monitors.values():
        phases[obs["phase"]] += 1
        docker = obs.get("docker_state", {})
        states[str(docker.get("Status")) + "/" + str(docker.get("ExitCode"))] += 1
        for flag in ("wall_timeout", "oom_kill", "pids_exhausted", "stdout_truncated", "stderr_truncated",
                     "oversized_binary", "cleanup_error", "failure"):
            if obs.get(flag):
                flags[flag] += 1
                affected[obs["phase"] + "." + flag] += 1
        if docker.get("OOMKilled") or docker.get("Error"):
            flags["docker_oom_or_state_error"] += 1
        if obs.get("elapsed_seconds") is not None:
            wall_seconds.append(obs["elapsed_seconds"])
            if obs["elapsed_seconds"] > obs["limits"]["time_seconds"]["value"] and not obs.get("wall_timeout"):
                flags["over_wall_limit_without_flag"] += 1
    return {"phases": phases, "flags": flags, "by_phase": affected, "docker_states": states, "wall_measurements": len(wall_seconds),
            "max_child_wall_seconds": max(wall_seconds, default=0)}


def journal(path, run_id, monitors):
    names, outcomes, usage, failures = Counter(), Counter(), Counter(), Counter()
    events = covered = 0
    selections, failure_samples = [], []
    validator_checks = Counter()
    first_logic = first_logic_reply = None
    with path.open("rb") as log:
        for line in log:
            event = json.loads(line)
            require(event["run_id"] == run_id, f"mixed journal {path}")
            events += 1
            output = event.get("output", {})
            if event.get("kind") != "generation":
                collect_monitors(output, monitors)
            if event["name"] in {"validator.cache", "validator.syntax", "validator.fixture"}:
                kind = event["input"]["kind"]
                if event["name"] == "validator.fixture":
                    category = event["input"]["fixture"]["category"]
                    key = f"{kind}.fixture.{category}." + ("pass" if output["agrees"] else "fail")
                else:
                    key = kind + "." + event["name"].split(".")[1] + "." + output["status"]
                validator_checks[key] += 1
            if event["name"] == "validator.official_fixtures":
                require(output["source"] == "statement" and output["llm_review"] is False and
                        output["sample_count"] > 0, "fixture adapter provenance")
                validator_checks[event["input"]["kind"] + ".official_fixtures"] += 1
            if event["name"] == "validator.construction":
                validator_checks[event["input"]["kind"] + ".construction." + output["construction"]] += 1
            if event["name"] == "validator.syntax" and event["input"].get("automatic_repair"):
                validator_checks[event["input"]["kind"] + ".automatic_brace_repair." + output["status"]] += 1
            if event["name"] == "judge.selection":
                selections.append(output["selected_candidate_id"])
            if event.get("kind") == "generation":
                name = event["name"]
                names[name] += 1
                if name == "generator.generate" and first_logic is None:
                    response = output.get("response")
                    first_logic_reply = sha(response.encode("utf-8")) if isinstance(response, str) else None
                    request = event["input"]["request"]
                    first_logic = sha(json.dumps(request, sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=False).encode("utf-8"))
                status = output["status"]
                outcomes[status] += 1
                if status != "ok":
                    failures[name + ": " + status] += 1
                    detail = {"role": name, "status": status, "error": output.get("error"),
                              "finish_reason": output.get("finish_reason")}
                    try:
                        parsed = json.loads(output.get("response") or "")
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, dict):
                        detail["keys"] = sorted(parsed)
                        candidates = parsed.get("candidates", [parsed])
                        if isinstance(candidates, list):
                            detail["candidate_keys"] = [sorted(c) for c in candidates if isinstance(c, dict)]
                            texts = [c["hypothesis"] for c in candidates if isinstance(c, dict)
                                     and isinstance(c.get("hypothesis"), str)]
                            detail["hypothesis_lengths"] = [len(t) for t in texts]
                            detail["hypothesis_has_linebreaks"] = [bool(re.search(
                                r"[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]", t)) for t in texts]
                    failure_samples.append(detail)
                tokens = event.get("usage") or {}
                if "total_tokens" in tokens:
                    covered += 1
                usage.update({k: v for k, v in tokens.items() if k.endswith("_tokens") and type(v) is int})
    return {"events": events, "calls": names, "outcomes": outcomes, "failures": failures,
            "reported_usage": usage, "calls_with_total_tokens": covered, "judge_selections": selections,
            "failure_details": failure_samples, "validator_checks": validator_checks,
            "first_logic_request_sha256": first_logic, "first_logic_reply_sha256": first_logic_reply}


def official_samples(statement, count):
    headings = list(re.finditer(r"^Sample (Input|Output) ([0-9]+)[ \t]*\n", statement, re.MULTILINE))
    require([(h[1], int(h[2])) for h in headings] == [(k, i) for i in range(1, count + 1)
                                                        for k in ("Input", "Output")], "sample headings")
    blocks = []
    for i, h in enumerate(headings):
        if i + 1 < len(headings):
            end = headings[i + 1].start()
            require(statement[end - 2:end] == "\n\n", "sample separator")
            block = statement[h.end():end - 1]
        else:
            block = statement[h.end():]
        require(block.endswith("\n"), "official sample ending")
        blocks.append(block)
    return list(zip(blocks[::2], blocks[1::2]))


def audit_pair(run, dataset, entry, passport, metadata, result, row):
    task, run_id = result["task"], result["run_id"]
    path = run / "state" / "runs" / run_id
    r = read(path / "report.json")
    require(r["run_id"] == run_id and result["status"] == r["status"], task + ": run mismatch")
    require(result["row"] == passport["row"] == metadata["row"] and
            task == passport["task"] == metadata["task"], task + ": manifest order")
    for field in ("statement", "submission", "reference"):
        source = (dataset / entry[field]).read_bytes()
        require(sha(source) == passport["sha256"][field] == metadata[field + "_sha256"], task + ": " + field)
        if field in r["inputs"]:
            source_record = r["inputs"][field]
            require(source == (path / source_record["path"]).read_bytes() and sha(source) == source_record["sha256"],
                    task + ": archived " + field)
        if field == "statement":
            require(row["statement"].encode() == source, task + ": statement mismatch")
    monitors = {}
    events = journal(path / "events.jsonl", run_id, monitors)
    collect_monitors(r, monitors)
    require(r["model_calls"] == sum(events["calls"].values()), task + ": call count")
    drafts = r["drafts"]
    selected = r["selected_candidate_id"]
    ref_dir = path / "reference"
    data = {
        "row": result["row"], "task": task, "run_id": run_id, "status": r["status"],
        "elapsed_seconds": result["elapsed_seconds"], "stop_reason": r["stop_reason"],
        "error": r.get("error"), "selected_id": selected, "comparison": "no_export",
        "failed_stages": {name: s["status"] for name, s in r["stages"].items()
                          if s["status"] in ("malformed_response", "provider_error", "validator_failure",
                                             "infrastructure_error", "interrupted")},
        "counters": {key: r[key] for key in ("model_calls", "python_jobs", "submission_jobs",
                     "unique_inputs", "completed_executions", "diagnostic_builds", "judge_calls")},
        "draft_status": Counter(d["status"] for d in drafts),
        "strategy_calls": {name: s.get("calls", 0) for name, s in r["strategies"].items()},
        "strategy_skip": {name: s.get("reason") for name, s in r["strategies"].items() if s["status"] == "skipped"},
        "trace_delivery": r["trace"]["status"], "journal": events,
        "validator_artifacts": sorted(r["validators"]), "monitors": monitor_summary(monitors),
    }
    data["acceptance_attempts"] = {
        kind: read(path / artifact["artifact"])["iteration"] + 1 for kind, artifact in r["validators"].items()
    }
    samples = official_samples(row["statement"], passport["sample_pairs"])
    for kind, info in r["validators"].items():
        artifact = read(path / info["artifact"])
        expected = {(stdin, stdout if kind == "output" else None) for stdin, stdout in samples}
        fixtures = artifact["fixtures"]
        observed = {(f["stdin"], f.get("stdout")) for f in fixtures}
        require(observed == expected and all(f["category"] == "official_sample" and
                f["expected"] is True for f in fixtures), task + ": accepted validator fixtures")
    require(events["calls"]["evaluator.review"] == 0, task + ": unexpected LLM reviewer")
    data["official_sample_pairs"] = len(samples)
    data["drafts"] = []
    for draft in drafts:
        raw = (path / draft["path"]).read_bytes()
        require(sha(raw) == draft["sha256"], task + ": incorrect draft SHA")
        data["drafts"].append({k: draft[k] for k in ("candidate_id", "strategy", "sha256", "status")})
    if not selected:
        require(not events["judge_selections"] and not ref_dir.exists() and
                "candidate" not in r["artifacts"] and
                all(value is None for key, value in row.items() if key != "statement"),
                task + ": inconsistent empty export")
        return data
    matches = [d for d in drafts if d["candidate_id"] == selected]
    require(len(matches) == 1 and selected in r["eligible_candidate_ids"] and
            events["judge_selections"] == [selected], task + ": selected candidate identity")
    draft = matches[0]
    require(draft == read(path / draft["result_path"]), task + ": selected attempt copy")
    stdin = (path / r["artifacts"]["candidate"]).read_bytes()
    require(draft["validation"]["status"] == "accept" and stdin == row["candidate_stdin"].encode() ==
            (path / draft["path"]).read_bytes() and sha(stdin) == draft["sha256"] and
            row["hypothesis"] == draft["hypothesis"], task + ": exported candidate")
    reference = read(ref_dir / "report.json")
    collect_monitors(reference, monitors)
    data["monitors"] = monitor_summary(monitors)
    submission = draft["sandbox"]
    ref_out = observation(ref_dir, reference)
    sub_out = observation(path, draft)
    require(ref_out == stream(row["reference_stdout"]) and sub_out == stream(row["submission_stdout"]),
            task + ": collected streams")
    data.update(selected_strategy=draft["strategy"], reference_status=reference["status"],
                reference_execution=execution_evidence(reference), submission_execution=execution_evidence(submission),
                submission_status=submission["status"], selected_input=digest(stdin),
                reference_stdout=digest(ref_out), submission_stdout=digest(sub_out),
                input_check=draft["validation"]["status"], output_check=draft["output_check"]["status"])
    if not clean_exit(reference):
        data["comparison"] = "reference_not_normal"
    elif not clean_exit(submission):
        data["comparison"] = "submission_not_normal"
    else:
        require(ref_out is not None and sub_out is not None, task + ": missing stream after normal exit")
        data["comparison"] = compare(ref_out, sub_out)
    if data["comparison"] in ("different_tokens", "submission_not_normal", "reference_not_normal"):
        for key, value in (("reference_preview", ref_out), ("submission_preview", sub_out), ("input_preview", stdin)):
            data[key] = None if value is None else value[:200].decode("utf-8", errors="replace")
    return data


def counts(rows, key):
    return Counter(row[key] for row in rows if key in row)


def totals(records):
    result = Counter()
    for record in records:
        result.update(record)
    return result


def analyze(args):
    run, dataset = args.run, args.dataset
    metadata = read(run / "metadata.json")
    manifest = read(dataset / "manifest.json")
    passports = read(dataset / "provenance.json")["pairs"]
    require(metadata["dataset"] == {name: sha((dataset / name).read_bytes())
                                   for name in ("manifest.json", "provenance.json")}, "dataset checksum")
    require(len(manifest) == len(passports) == len(metadata["pairs"]) == 50, "expected 50 rows")
    merged, complete = None, None
    if not args.partial:
        complete = read(run / "completion.json")
        merged_bytes = (run / "observations.jsonl").read_bytes()
        require(sha(merged_bytes) == complete["observations_sha256"], "observations digest")
        merged = [json.loads(line) for line in merged_bytes.split(b"\n") if line]
        require(len(merged) == len(complete["results"]) == 50, "incomplete run")
    cases = []
    for i, entry in enumerate(manifest):
        task = Path(entry["statement"]).parent.name
        pair_dir = run / "pairs" / task
        if args.partial and not (pair_dir / "result.json").exists():
            continue
        result = read(pair_dir / "result.json")
        row = read(pair_dir / "observation.jsonl")
        if merged is not None:
            require(result == complete["results"][i] and row == merged[i], task + ": merged observation")
        cases.append(audit_pair(run, dataset, entry, passports[i], metadata["pairs"][i], result, row))
    require(len({c["run_id"] for c in cases}) == len(cases), "duplicate run ID")
    times = [c["elapsed_seconds"] for c in cases]
    summary = {
        "base_commit": metadata["base_commit"], "profile_sha256": metadata["profile_sha256"],
        "fixture_source": metadata["fixture_source"],
        "official_sample_pairs": sum(c["official_sample_pairs"] for c in cases),
        "complete": complete is not None, "pairs": len(cases), "dataset_files_checked": 3 * len(cases),
        "observation_sha256": None if not complete else complete["observations_sha256"],
        "manifest_sha256": metadata["dataset"]["manifest.json"], "workers": metadata["workers"],
        "model": metadata["config"]["model"], "review_enabled": metadata["review_enabled"],
        "started_utc": metadata["started_utc"], "finished_utc": None if not complete else complete["finished_utc"],
        "status": counts(cases, "status"), "comparisons": counts(cases, "comparison"),
        "llm_usage": totals(c["journal"]["reported_usage"] for c in cases),
        "calls_with_total_tokens": sum(c["journal"]["calls_with_total_tokens"] for c in cases),
        "role_calls": totals(c["journal"]["calls"] for c in cases),
        "role_errors": totals(c["journal"]["failures"] for c in cases),
        "terminal_errors": Counter(c["error"]["detail"] for c in cases if c["error"]),
        "monitor_phases": totals(c["monitors"]["phases"] for c in cases),
        "monitor_flags": totals(c["monitors"]["flags"] for c in cases),
        "monitor_flags_by_phase": totals(c["monitors"]["by_phase"] for c in cases),
        "monitor_docker_states": totals(c["monitors"]["docker_states"] for c in cases),
        "wall_measurements": sum(c["monitors"]["wall_measurements"] for c in cases),
        "max_child_wall_seconds": max((c["monitors"]["max_child_wall_seconds"] for c in cases), default=0),
        "failed_boundary_with_input_key": sum(
            f["role"] == "generator.boundary" and any("input" in fields and "stdin" not in fields
                                                       for fields in f.get("candidate_keys", []))
            for c in cases for f in c["journal"]["failure_details"]),
        "validator_checks": totals(c["journal"]["validator_checks"] for c in cases),
        "accepted_by_attempt": {
            kind: Counter(c["acceptance_attempts"][kind] for c in cases if kind in c["acceptance_attempts"])
            for kind in ("input", "output")
        },
        "accepted_validators": totals(Counter(c["validator_artifacts"]) for c in cases),
        "executions_in_pairs_without_export": sum(c["counters"]["completed_executions"] for c in cases
                                                 if not c["selected_id"]),
        "pairs_with_executions_but_no_export": sum(c["counters"]["completed_executions"] > 0 and
                                                  not c["selected_id"] for c in cases),
        "local_events": sum(c["journal"]["events"] for c in cases), "trace_delivery": counts(cases, "trace_delivery"),
        "drafts_by_status": totals(c["draft_status"] for c in cases),
        "strategy_calls": totals(c["strategy_calls"] for c in cases),
        "skipped_strategies": Counter(name + "." + reason for c in cases
                                      for name, reason in c["strategy_skip"].items()),
        "counters": totals(c["counters"] for c in cases),
        "selected_strategies": counts(cases, "selected_strategy"), "stop_reasons": counts(cases, "stop_reason"),
        "reference_status": counts(cases, "reference_status"), "submission_status": counts(cases, "submission_status"),
        "pair_elapsed_seconds": {} if not times else {"min": min(times), "median": median(times),
                                                     "mean": mean(times), "max": max(times)},
    }
    if args.adjudications:
        by_row = {c["row"]: c for c in cases}
        reviewed = set()
        for review in read(args.adjudications):
            index = review["index"]
            case = by_row[index]
            require(index not in reviewed and case["comparison"] == "different_tokens" and
                    review["run_id"] == case["run_id"] and review["selected_id"] == case["selected_id"] and
                    review["task"] == case["task"] and review["stdin_sha256"] == case["selected_input"]["sha256"] and
                    review["evidence"].strip() and review["verdict"] in {"confirmed_hack", "invalid_input", "no_hack"},
                    "Adjudication does not match query and selected evidence")
            case["adjudication"] = review["verdict"]
            reviewed.add(index)
        summary["adjudications"] = counts(cases, "adjudication")
        summary["unreviewed_different_tokens"] = summary["comparisons"]["different_tokens"] - len(reviewed)
        summary["confirmed_hacks"] = summary["adjudications"]["confirmed_hack"]
    if complete:
        summary["wall_seconds"] = (datetime.fromisoformat(complete["finished_utc"]) -
                                   datetime.fromisoformat(metadata["started_utc"])).total_seconds()
    if args.output is None:
        json.dump({"summary": summary, "cases": cases}, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return
    args.output.mkdir(exist_ok=True, parents=True)
    write(args.output / "summary.json", summary)
    with (args.output / "cases.jsonl").open("w", encoding="utf-8") as output:
        for case in cases:
            output.write(json.dumps(case, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("run", "dataset"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--output", type=Path, help="Write two local files; default is one JSON object on stdout")
    parser.add_argument("--adjudications", type=Path, help="Independent assessments bound to selected input hashes")
    parser.add_argument("--partial", action="store_true", help="Audit completed pairs while a run is active")
    analyze(parser.parse_args())
