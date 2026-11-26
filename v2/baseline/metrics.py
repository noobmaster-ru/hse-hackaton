"""Recalculate one-shot metrics from a completed batch without calling models or Docker."""

import argparse
import base64
from collections import Counter
import hashlib
import json
from pathlib import Path

from v2.validators import save_json


TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
VERDICTS = {"confirmed_hack", "invalid_input", "no_hack", "unresolved"}


def read_json(path):
    return json.loads(path.read_bytes())


def decode_stream(value):
    if value is None or isinstance(value, str):
        return None if value is None else value.encode("utf-8")
    if set(value) != {"encoding", "data"} or value["encoding"] != "base64":
        raise ValueError("Invalid encoded output stream")
    return base64.b64decode(value["data"], validate=True)


def execution_status(report):
    if report is None:
        return "unavailable"
    status = report["status"]
    if status == "normal":
        obs = report.get("execute") or {}
        if (report.get("execution_count") != 1 or obs.get("exit_status") != 0
                or obs.get("signal") or obs.get("wall_timeout") or obs.get("oom_kill")
                or obs.get("output_truncated", obs.get("stdout_truncated")) or obs.get("stderr_truncated") or obs.get("failure")):
            return "incomplete_execution"
    if status in ("local_limit", "contest_limit"):
        return status + "." + str(report.get("breached_limit") or "unspecified")
    return status


def compare_output(reference, submission, ref_status, sub_status):
    if ref_status != "normal" or sub_status != "normal":
        return "execution_unavailable"
    if reference is None or submission is None:
        return "stream_unavailable"
    if reference == submission:
        return "identical_bytes"
    if reference.split() == submission.split():
        return "whitespace_only"
    return "different_tokens"


def load_reviews(path):
    rows = [] if path is None else read_json(path)
    if not isinstance(rows, list):
        raise ValueError("Adjudications must be a JSON array")
    reviews = {}
    for row in rows:
        index = row["index"]
        if index in reviews or row["verdict"] not in VERDICTS or not row["evidence"].strip():
            raise ValueError(f"Invalid adjudication at row {index}")
        reviews[index] = row
    return reviews


def fraction(count, denominator):
    return count / denominator if denominator else None


def write_summary(batch_dir, adjudications=None):
    directory = Path(batch_dir)
    batch = read_json(directory / "batch.json")
    total = batch["expected_pairs"]
    reviews = load_reviews(Path(adjudications) if adjudications else None)
    inference, evaluation, comparisons, verdicts = Counter(), Counter(), Counter(), Counter()
    statuses = {"submission": Counter(), "reference": Counter()}
    reported, missing_usage = Counter(), Counter()
    calls = candidates = processed = calls_without_usage = pending = 0
    generation_seconds = evaluation_seconds = 0.0
    observation_digest = hashlib.sha256()
    with (directory / batch.get("observations", "observations.jsonl")).open("rb") as stream:
        for index, line in enumerate(stream, 1):
            observation_digest.update(line)
            obs = json.loads(line)
            if "candidate_input" not in obs:
                # Published batches retain their original field names and byte digest.
                obs.update(candidate_input=obs["candidate_stdin"], reference_output=obs["reference_stdout"],
                           submission_output=obs["submission_stdout"])
            case_dir = directory / "cases" / f"{index:04d}"
            case = read_json(case_dir / "case.json")
            if case["index"] != index:
                raise ValueError(f"Case order mismatch at row {index}")
            status = case["inference_status"]
            inference[status] += 1
            evaluation[case["evaluation_status"]] += 1
            processed += 1
            case_calls = case["llm_calls"]
            calls += case_calls
            generation_seconds += case["generation_seconds"]
            evaluation_seconds += case["evaluation_seconds"]
            usage = case.get("usage") or {}
            if case_calls and not any(usage.get(k) is not None for k in TOKEN_FIELDS):
                calls_without_usage += case_calls
            for field in TOKEN_FIELDS:
                if usage.get(field) is None:
                    missing_usage[field] += case_calls
                else:
                    reported[field] += usage[field]

            candidate = obs["candidate_input"]
            if (candidate is not None) != (status == "candidate_generated"):
                raise ValueError(f"Candidate and inference status disagree at row {index}")
            if candidate is None:
                comparisons["no_candidate"] += 1
                continue
            candidates += 1
            candidate_hash = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
            if candidate_hash != case["candidate_sha256"]:
                raise ValueError(f"Candidate digest mismatch at row {index}")
            execution = {}
            for role in statuses:
                filename = case_dir / role / "report.json"
                disposition = execution_status(read_json(filename) if filename.exists() else None)
                execution[role] = disposition
                statuses[role][disposition] += 1
            reference = decode_stream(obs["reference_output"])
            submission = decode_stream(obs["submission_output"])
            compared = compare_output(reference, submission, execution["reference"], execution["submission"])
            comparisons[compared] += 1
            review = reviews.pop(index, None)
            if review is not None:
                if review["run_id"] != case["run_id"] or review.get("input_sha256", review.get("stdin_sha256")) != candidate_hash:
                    raise ValueError(f"Adjudication belongs to another candidate at row {index}")
                if review["verdict"] == "confirmed_hack" and (
                    execution["reference"] != "normal" or reference is None
                    or not (compared in ("different_tokens", "whitespace_only")
                            or execution["submission"] == "runtime_error")
                ):
                    raise ValueError(f"Missing comparable execution evidence at row {index}")
                verdicts[review["verdict"]] += 1
            if compared != "identical_bytes" and (review is None or review["verdict"] == "unresolved"):
                pending += 1
    if observation_digest.hexdigest() != batch["observations_sha256"]:
        raise ValueError("Published observations digest differs from batch metadata")
    if processed != total or reviews:
        raise ValueError("Incomplete batch or adjudications with no candidate")

    both_normal = sum(comparisons[key] for key in ("identical_bytes", "whitespace_only",
                                                  "different_tokens", "stream_unavailable"))
    confirmed = verdicts["confirmed_hack"] if adjudications is not None else None
    complete_review = confirmed is not None and not pending
    summary = {
        "expected_pairs": total, "processed_pairs": processed, "candidates": candidates,
        "inference_status": dict(inference), "evaluation_status": dict(evaluation),
        "llm_calls": calls, "calls_without_usage": calls_without_usage,
        "reported_tokens": {field: reported.get(field) for field in TOKEN_FIELDS},
        "calls_missing_token_field": {field: missing_usage[field] for field in TOKEN_FIELDS},
        "generation_seconds_sum": generation_seconds, "evaluation_seconds_sum": evaluation_seconds,
        "wall_seconds": batch["wall_seconds"], "execution_status": statuses, "both_normal": both_normal,
        "comparisons": dict(comparisons), "raw_mismatches": comparisons["whitespace_only"] + comparisons["different_tokens"],
        "observed_mismatches": comparisons["different_tokens"], "proxy_hsr": fraction(comparisons["different_tokens"], total),
        "adjudications": dict(verdicts), "candidates_needing_review": pending,
        "confirmed_hacks": confirmed,
        "confirmed_lower_bound": fraction(confirmed, total) if confirmed is not None else None,
        "hsr": fraction(confirmed, total) if complete_review else None,
        "confirmed_fraction_of_candidates": fraction(confirmed, candidates) if complete_review else None,
    }
    save_json(directory / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch_directory", type=Path)
    parser.add_argument("--adjudications", type=Path,
                        help="Reviewed JSON rows with index, run_id, input_sha256, verdict and evidence")
    args = parser.parse_args()
    summary = write_summary(args.batch_directory, args.adjudications)
    print(f"{summary['candidates']}/{summary['expected_pairs']} candidates, "
          f"{summary['both_normal']} pairs completed normally, "
          f"{summary['observed_mismatches']} token mismatches, "
          f"confirmed HSR = {summary['hsr'] if summary['hsr'] is not None else 'unknown'}. "
          f"Full metrics in {args.batch_directory / 'summary.json'}")


if __name__ == "__main__":
    main()
