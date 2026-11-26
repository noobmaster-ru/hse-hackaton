"""Read the paired raw runs, verify model events and emitted bytes, print aggregate evidence."""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
from statistics import median

from v2.baseline.metrics import compare_output, decode_stream, execution_status
from v2.roles import data_blocks


def load(path):
    return json.loads(path.read_bytes())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def generations(directory):
    return [e for line in (directory / "events.jsonl").read_bytes().splitlines()
            if (e := json.loads(line)).get("kind") == "generation"]


def audit(base, full):
    batch, metadata = load(base / "batch.json"), load(full / "metadata.json")
    observations = (base / batch["observations"]).read_bytes()
    assert batch["observations_sha256"] == sha(observations)
    assert batch["manifest_sha256"] == metadata["dataset"]["manifest.json"]
    rows = [json.loads(line) for line in observations.splitlines()]
    assert len(rows) == batch["expected_pairs"] == len(metadata["pairs"]) == 50
    physical_counts, outcomes, reasons, endings = Counter(), Counter(), Counter(), Counter()
    delivery, comparisons, full_suffixes = Counter(), Counter(), Counter()
    provider_ids, call_ids = set(), set()
    observed_dispatches_after_inference = 0
    per_case = []
    for i, (row, passport) in enumerate(zip(rows, metadata["pairs"], strict=True), 1):
        assert set(row) == {"statement", "candidate_input", "hypothesis", "submission_output", "reference_output"}
        case_dir = base / "cases" / f"{i:04d}"
        case = load(case_dir / "case.json")
        assert i == case["index"] == passport["row"] and case["task"] == passport["task"]
        for field, digest in case["source_sha256"].items():
            assert passport[field + "_sha256"] == digest
        directory = (case_dir / case["inference_report"]).parent
        report = load(directory / "report.json")
        assert report["run_id"] == case["run_id"]
        assert load(case_dir / "observation.jsonl") == row
        assert sha((directory / "submission.cpp").read_bytes()) == passport["submission_sha256"]
        assert (directory / "statement.txt").read_bytes() == row["statement"].encode()
        assert sha(row["statement"].encode()) == passport["statement_sha256"]
        calls = generations(directory)
        assert len(calls) == report["llm_calls"] == case["llm_calls"] == 1
        physical_counts[len(calls)] += 1
        call, = calls
        assert call["run_id"] == case["run_id"] and call["id"] not in call_ids
        call_ids.add(call["id"])
        assert call["name"] == "generator.generate" and call["input"]["iteration"] == 0
        assert (call["usage"] or None) == case["usage"] == report["usage"]
        req = call["input"]["request"]
        assert req["response_format"]["json_schema"]["name"] == "generate"
        assert "tools" not in req
        messages = req["messages"]
        assert [m["role"] for m in messages] == ["system", "user"]
        assert report["prompt_sha256"] == sha(json.dumps(messages, sort_keys=True, ensure_ascii=False,
                                                          separators=(",", ":")).encode())
        source = (directory / "submission.cpp").read_bytes().decode()
        framing = data_blocks({"Problem statement": row["statement"], "Submitted C++ source": source})
        assert messages[-1]["content"].endswith(framing)
        outputs = call["output"]
        if provider_id := outputs.get("provider_id"):
            assert provider_id not in provider_ids
            provider_ids.add(provider_id)
        endings[str(outputs.get("finish_reason"))] += 1
        if error := outputs.get("error"):
            reasons[error] += 1
        delivery[report["trace"]["status"]] += 1
        full_case = load(full / "pairs" / passport["task"] / "result.json")
        full_calls = generations(full / "state/runs" / full_case["run_id"])
        first = next((e for e in full_calls if e["name"] == "generator.generate"
                      and e["input"].get("round") == 1 and not e["input"].get("parent_id")), None)
        if first:
            other = first["input"]["request"]
            assert {k:v for k,v in other.items() if k != "messages"} == {k:v for k,v in req.items() if k != "messages"}
            left, right = messages[1]["content"], other["messages"][1]["content"]
            assert other["messages"][0] == messages[0] and len(other["messages"]) == 2 and right.startswith(left)
            full_suffixes[right[len(left):]] += 1
        status = report["status"]
        outcomes[status] += 1
        assert status == case["inference_status"]
        comparison = "no_candidate"
        if row["candidate_input"] is not None:
            value = row["candidate_input"].encode()
            assert status == "candidate_generated"
            assert outputs["parsed"]["input"].encode() == value == (directory / "candidate.input").read_bytes()
            assert outputs["parsed"]["hypothesis"] == row["hypothesis"]
            assert sha(value) == case["candidate_sha256"]
            data, states = {}, {}
            for role in ("submission", "reference"):
                run = case_dir / role
                evidence = load(run / "report.json")
                states[role] = execution_status(evidence)
                started_at = evidence.get("compile", {}).get("docker_state", {}).get("StartedAt")
                if started_at and not started_at.startswith("0001-"):
                    sandbox_started = datetime.fromisoformat(started_at.replace("Z", "+00:00")).timestamp()
                    assert sandbox_started >= datetime.fromisoformat(call["end"]).timestamp()
                    assert sandbox_started >= (directory / "report.json").stat().st_mtime
                    observed_dispatches_after_inference += 1
                data[role] = decode_stream(row[role + "_output"])
                if data[role] is not None:
                    assert data[role] == (run / evidence["artifacts"]["program.output"]).read_bytes()
            comparison = compare_output(data["reference"], data["submission"], states["reference"], states["submission"])
        else:
            assert status != "candidate_generated" and not (directory / "candidate.input").exists()
            assert not (case_dir / "reference").exists() and not (case_dir / "submission").exists()
            assert all(row[k] is None for k in ["hypothesis", "submission_output", "reference_output"])
        comparisons[comparison] += 1
        per_case.append({"index": i, "task": case["task"], "run_id": case["run_id"], "status": status,
                         "comparison": comparison, "generation_seconds": case["generation_seconds"],
                         "evaluation_seconds": case["evaluation_seconds"], "full_first_logic_seen": first is not None})
    times = [r["generation_seconds"] for r in per_case]
    return {"rows": len(rows), "physical_calls_per_pair": physical_counts, "unique_generation_event_ids": len(call_ids),
            "unique_provider_receipts": len(provider_ids),
            "sandbox_compile_starts_after_inference_report": observed_dispatches_after_inference, "finish_reasons": endings, "inference": outcomes,
            "contract_or_provider_errors": reasons, "trace_delivery": delivery, "comparisons": comparisons,
            "full_first_logic_user_message_suffixes": full_suffixes, "median_generation_seconds": median(times),
            "mean_generation_seconds": sum(times)/len(times), "observations_sha256": sha(observations), "cases": per_case}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("full", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.baseline, args.full), ensure_ascii=False, indent=2))
