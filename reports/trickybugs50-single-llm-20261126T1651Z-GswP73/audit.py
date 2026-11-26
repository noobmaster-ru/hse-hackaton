"""Audit the recorded requests and compare their dispositions without running any model."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from statistics import median

from v2.baseline.metrics import compare_output, decode_stream, execution_status


def read(path):
    return json.loads(path.read_bytes())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def events(path):
    return [e for line in path.read_bytes().splitlines() if (e := json.loads(line)).get("kind") == "generation"]


def timing(times):
    return {"mean": sum(times) / len(times), "median": median(times), "maximum": max(times)} if times else {}


def audit(base, full):
    batch, metadata = read(base / "batch.json"), read(full / "metadata.json")
    assert batch["manifest_sha256"] == metadata["dataset"]["manifest.json"]
    assert batch["config"] == metadata["config"]
    records, reasons, trace_delivery, extra_context = [], Counter(), Counter(), Counter()
    all_inference, all_evaluation = [], []
    rows = [json.loads(line) for line in (base / batch["observations"]).read_bytes().splitlines()]
    assert len(rows) == batch["expected_pairs"] == len(metadata["pairs"])
    for i, (row, pair) in enumerate(zip(rows, metadata["pairs"], strict=True), 1):
        directory = base / "cases" / f"{i:04d}"
        case = read(directory / "case.json")
        task, run_id = case["task"], case["run_id"]
        assert i == case["index"] == pair["row"] and pair["task"] == task
        for field, digest in case["source_sha256"].items():
            assert pair[field + "_sha256"] == digest
        run_dir = (directory / case["inference_report"]).parent
        report = read(run_dir / "report.json")
        assert sha((run_dir / "statement.txt").read_bytes()) == pair["statement_sha256"]
        assert sha((run_dir / "submission.cpp").read_bytes()) == pair["submission_sha256"]
        trace_delivery[report["trace"]["status"]] += 1
        call, = events(run_dir / "events.jsonl")
        assert call["name"] == "logic.generate" or call["name"] == "generator.generate"
        assert report["llm_calls"] == case["llm_calls"] == 1
        req = call["input"]["request"]
        messages = req["messages"]
        assert [m["role"] for m in messages] == ["system", "user"]
        assert report["prompt_sha256"] == sha(canonical(messages))
        if error := call["output"].get("error"):
            reasons[error] += 1
        fcase = read(full / "pairs" / task / "result.json")
        fdir = full / "state" / "runs" / fcase["run_id"]
        freport = read(fdir / "report.json")
        fcalls = events(fdir / "events.jsonl")
        first = next((e for e in fcalls if e["name"] in ("generator.generate", "logic.generate")), None)
        if first:
            freq = first["input"]["request"]
            assert {k:v for k,v in req.items() if k != "messages"} == {k:v for k,v in freq.items() if k != "messages"}
            assert freq["messages"][0] == messages[0] and len(freq["messages"]) == len(messages)
            assert freq["messages"][1]["content"].startswith(messages[1]["content"])
            suffix = freq["messages"][1]["content"][len(messages[1]["content"]):]
            extra_context[suffix] += 1
        comparison = "no_candidate"
        sub_status = ref_status = None
        if case["inference_status"] == "candidate_generated":
            candidate = (run_dir / "candidate.stdin").read_bytes()
            assert candidate == row["candidate_stdin"].encode()
            assert sha(candidate) == case["candidate_sha256"]
            assert candidate == call["output"]["parsed"]["stdin"].encode()
            states = {}
            for role in ("submission", "reference"):
                program = directory / role
                evidence = read(program / "report.json")
                states[role] = execution_status(evidence)
                observed = decode_stream(row[role + "_stdout"])
                if observed is not None:
                    assert observed == (program / evidence["artifacts"]["program.stdout"]).read_bytes()
            sub_status, ref_status = states["submission"], states["reference"]
            comparison = compare_output(decode_stream(row["reference_stdout"]), decode_stream(row["submission_stdout"]),
                                        ref_status, sub_status)
            all_evaluation.append(case["evaluation_seconds"])
        all_inference.append(case["generation_seconds"])
        same_drafts = [d["candidate_id"] for d in freport["drafts"]
                       if case.get("candidate_sha256") and d.get("sha256") == case["candidate_sha256"]]
        records.append({"index": i, "task": task, "run_id": run_id, "inference": report["status"],
                        "comparison": comparison, "submission": sub_status, "reference": ref_status,
                        "full_run_id": fcase["run_id"], "full_status": fcase["status"],
                        "full_calls": len(fcalls), "baseline_calls": case["llm_calls"],
                        "full_drafts_with_same_bytes": same_drafts,
                        "full_selected_same_bytes": freport.get("selected_candidate_id") in same_drafts,
                        "full_initial_logic_request_seen": first is not None,
                        "generation_seconds": case["generation_seconds"], "evaluation_seconds": case["evaluation_seconds"]})
    return {"pairs": len(records), "inference_seconds_per_pair": timing(all_inference),
            "evaluation_seconds_per_candidate": timing(all_evaluation), "provider_or_contract_errors": reasons,
            "trace_delivery": trace_delivery, "full_initial_logic_extra_context": extra_context, "cases": records}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "full", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    a = p.parse_args()
    a.output.write_text(json.dumps(audit(a.base, a.full), ensure_ascii=False, indent=2) + "\n")
