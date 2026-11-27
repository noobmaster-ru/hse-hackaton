"""Offline baseline audit. Run with PYTHONPATH=. against the private raw batch and manifest."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from statistics import median

from experiments.validator_eval import official_pairs
from v2.baseline.metrics import compare_output, decode_stream, execution_status
from v2.roles import data_blocks


def read(path):
    return json.loads(path.read_bytes())


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def check(ok, context):
    if not ok:
        raise ValueError(context)


def inspect_case(base, manifest_path, manifest_row, index, public):
    case_dir = base / "cases" / f"{index:04d}"
    case = read(case_dir / "case.json")
    task = Path(manifest_row["statement"]).parent.name
    run = (case_dir / case["inference_report"]).parent
    inf = read(run / "report.json")
    obs = read(case_dir / "observation.jsonl")
    check(case["index"] == index and case["task"] == task and case["run_id"] == inf["run_id"], f"identity {index}")
    check(public is None or obs == public, f"exported observation {index}")
    check(set(obs) == {"statement", "hypothesis", "candidate_input", "submission_output", "reference_output"}, f"schema {index}")
    check(case["inference_status"] == inf["status"], f"inference state {index}")
    raw_sha = case["source_sha256"]
    source = (run / "submission.cpp").read_bytes()
    statement = (run / "statement.txt").read_bytes()
    check(raw_sha["statement"] == sha(statement) and statement == obs["statement"].encode(), f"statement {index}")
    check(raw_sha["submission"] == sha(source), f"submitted C++ {index}")
    for name, filepath in manifest_row.items():
        if name in raw_sha and (manifest_path.parent / filepath).is_file():
            check(sha((manifest_path.parent / filepath).read_bytes()) == raw_sha[name], f"dataset source {name} {index}")
    events = [event for ln in (run / "events.jsonl").read_bytes().splitlines()
              if (event := json.loads(ln)).get("kind") == "generation"]
    check(len(events) == 1 and inf["llm_calls"] == case["llm_calls"] == 1, f"model calls {index}")
    call, = events
    check(call["run_id"] == case["run_id"] and call["name"] == "generator.generate", f"generator identity {index}")
    request = call["input"]["request"]
    messages = request["messages"]
    check([m["role"] for m in messages] == ["system", "user"] and "tools" not in request, f"one-shot contract {index}")
    payload = json.dumps(messages, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    check(inf["prompt_sha256"] == sha(payload), f"prompt SHA {index}")
    framing = data_blocks({"Problem statement": obs["statement"], "Submitted C++ source": source.decode()})
    check(messages[1]["content"].endswith(framing), f"prompt inputs {index}")
    check((call.get("usage") or None) == case["usage"] == inf["usage"], f"usage {index}")
    result = {name: case[name] for name in ("index", "task", "run_id", "inference_status", "evaluation_status",
              "source_sha256", "generation_seconds", "evaluation_seconds", "usage")}
    result.update(call_id=call["id"], finish_reason=call["output"].get("finish_reason"), trace_status=inf["trace"]["status"],
                  inference_error=inf.get("error"), comparison="no_candidate")
    if obs["candidate_input"] is None:
        check(inf["status"] != "candidate_generated" and obs["reference_output"] is None and
              obs["submission_output"] is None and not (case_dir / "submission").exists() and
              not (case_dir / "reference").exists(), f"absent candidate {index}")
        return result
    value = obs["candidate_input"].encode()
    check((run / "candidate.input").read_bytes() == value and case["candidate_sha256"] == sha(value) and
          call["output"]["parsed"]["input"] == obs["candidate_input"], f"candidate bytes {index}")
    result["input_sha256"] = sha(value)
    result["input_bytes"] = len(value)
    streams, statuses = {}, {}
    for role in ("submission", "reference"):
        folder = case_dir / role
        record = read(folder / "report.json") if (folder / "report.json").is_file() else None
        data = decode_stream(obs[role + "_output"])
        statuses[role] = execution_status(record)
        if data is not None:
            check(record is not None and (folder / record["artifacts"]["program.output"]).read_bytes() == data,
                  f"{role} emitted bytes {index}")
        streams[role] = data
        result[role] = {"status": statuses[role], "output_sha256": None if data is None else sha(data),
                        "output_bytes": None if data is None else len(data)}
        if record and statuses[role] != "normal":
            info = record.get("execute", {})
            result[role].update({k: info.get(k) for k in ("exit_status", "signal", "wall_timeout", "oom_kill",
                                                          "wall_seconds", "stdout_truncated", "stderr_truncated")})
    a, b = streams["reference"], streams["submission"]
    result["comparison"] = compare_output(a, b, statuses["reference"], statuses["submission"])
    if result["comparison"] == "whitespace_only":
        result["whitespace"] = "trailing_ascii" if a.rstrip(b" \t\r\n\v\f") == b.rstrip(b" \t\r\n\v\f") else "interior"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--partial", action="store_true")
    args = parser.parse_args()
    batch = read(args.batch / "batch.json")
    manifest = read(args.manifest)
    check(len(manifest) == batch["expected_pairs"] and sha(args.manifest.read_bytes()) == batch["manifest_sha256"], "manifest")
    exported = {}
    if not args.partial:
        data = (args.batch / batch["observations"]).read_bytes()
        check(batch["status"] == "complete" and sha(data) == batch["observations_sha256"], "batch digest")
        exported = {i: json.loads(line) for i, line in enumerate(data.splitlines(), 1)}
        check(len(exported) == len(manifest), "line count")
    records = [inspect_case(args.batch, args.manifest, fields, i, exported.get(i))
               for i, fields in enumerate(manifest, 1)
               if not args.partial or (args.batch / "cases" / f"{i:04d}" / "case.json").exists()]
    passports = read(args.manifest.parent / "provenance.json")["pairs"]
    check(len(passports) == len(manifest), "provenance count")
    for row in records:
        i = row["index"]
        proof = passports[i - 1]
        check(proof["row"] == i and proof["task"] == row["task"] and proof["sha256"] == row["source_sha256"],
              f"original statement, submission and reference fingerprints {i}")
        if "input_sha256" in row:
            case_dir = args.batch / "cases" / f"{i:04d}"
            values = read(case_dir / "observation.jsonl")
            candidate = values["candidate_input"].encode()
            official = official_pairs(values["statement"].encode(), proof["sample_pairs"])
            row["public_sample_tokens"] = [j for j, (v, _) in enumerate(official, 1) if v.split() == candidate.split()]
            row["public_sample_bytes"] = [j for j, (v, _) in enumerate(official, 1) if v == candidate]
    check(len({r["run_id"] for r in records}) == len(records) == len({r["call_id"] for r in records}), "duplicate inference")
    summary = {k: dict(Counter(r[k] for r in records)) for k in
               ("inference_status", "comparison", "finish_reason", "trace_status")}
    times = sorted(r["generation_seconds"] for r in records)
    summary.update(expected=len(manifest), audited=len(records), manifest_sha256=batch["manifest_sha256"],
                   observations_sha256=batch.get("observations_sha256"),
                   generation_median=median(times) if times else None, cases=records)
    args.output.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
