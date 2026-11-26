"""Compare the two runs without reaching the provider, reading archived tests or executing code."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re


def read(path):
    return json.loads(path.read_bytes())


def lines(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def sha(value):
    return hashlib.sha256(value).hexdigest()


def require(condition, description):
    if not condition:
        raise ValueError(description)


def public_sample_inputs(statement):
    # TrickyBugs50 statement files contain numbered input/output blocks.
    return re.findall(
        r"^Sample Input ([1-9][0-9]*)[ \t]*\n(.*?)^Sample Output \1[ \t]*$",
        statement,
        re.M | re.S,
    )


def score_map(path):
    result = {}
    for review in read(path):
        key = review["run_id"]
        require(key not in result, f"duplicate review for {key}")
        result[key] = review
    return result


def check_digest(path, expected):
    require(
        sha(path.read_bytes()) == expected, f"observation digest mismatch for {path}"
    )


def compare(full, baseline, full_reviews, baseline_reviews):
    md, end = read(full / "metadata.json"), read(full / "completion.json")
    batch = read(baseline / "batch.json")
    check_digest(full / "observations.jsonl", end["observations_sha256"])
    check_digest(baseline / batch["observations"], batch["observations_sha256"])
    require(
        md["dataset"]["manifest.json"] == batch["manifest_sha256"],
        "different manifests",
    )
    require(md["config"] == batch["config"], "different effective profiles")
    require(md["workers"] == batch["workers"] == 4, "unexpected worker count")
    require(not md["review_enabled"], "unexpected full validator review mode")
    require(end["finished_utc"] < batch["started_at"], "overlapping experiments")
    reviews = {"full": score_map(full_reviews), "baseline": score_map(baseline_reviews)}
    common = Counter()
    sample_count = 0
    categories = Counter()
    prompt_params = Counter()
    records = []
    rows = zip(
        md["pairs"],
        end["results"],
        lines(full / "observations.jsonl"),
        lines(baseline / batch["observations"]),
        strict=True,
    )
    for index, (pair, fr, fo, bo) in enumerate(rows, 1):
        task = pair["task"]
        case = read(baseline / "cases" / f"{index:04d}" / "case.json")
        require(
            case["index"] == fr["row"] == pair["row"] == index
            and case["task"] == fr["task"] == task,
            f"manifest order mismatch for {task}",
        )
        require(
            all(pair[k + "_sha256"] == v for k, v in case["source_sha256"].items()),
            f"source mismatch for {task}",
        )
        require(
            fo["statement"] == bo["statement"]
            and sha(fo["statement"].encode()) == pair["statement_sha256"],
            f"statement mismatch for {task}",
        )

        full_dir = full / "state" / "runs" / fr["run_id"]
        baseline_dir = (
            baseline / "cases" / f"{index:04d}" / case["inference_report"]
        ).parent
        full_report = read(full_dir / "report.json")
        fe = [
            e for e in lines(full_dir / "events.jsonl") if e.get("kind") == "generation"
        ]
        (be,) = [
            e
            for e in lines(baseline_dir / "events.jsonl")
            if e.get("kind") == "generation"
        ]
        require(
            case["llm_calls"] == 1 and be["name"] == "generator.generate",
            f"not one-shot: {task}",
        )
        require(
            not any(e["name"].startswith("evaluator.") for e in fe),
            f"unexpected review: {task}",
        )
        first = next((e for e in fe if e["name"] == "generator.generate"), None)
        if first:
            fq, bq = first["input"]["request"], be["input"]["request"]
            require(
                {k: v for k, v in fq.items() if k != "messages"}
                == {k: v for k, v in bq.items() if k != "messages"},
                f"different model parameters for {task}",
            )
            fm, bm = fq["messages"], bq["messages"]
            require(
                len(fm) == len(bm) == 2
                and fm[0] == bm[0]
                and fm[1]["content"].startswith(bm[1]["content"]),
                f"unexpected first generator prompt difference for {task}",
            )
            prompt_params[fm[1]["content"][len(bm[1]["content"]) :]] += 1
        fd = fo["candidate_input"]
        bd = bo["candidate_input"]
        samples = public_sample_inputs(fo["statement"])
        require(bool(samples), f"missing public samples for {task}")
        sample_count += len(samples)
        sample_matches = {
            mode: (
                [
                    int(number)
                    for number, raw in samples
                    if raw.rstrip("\n") == data.rstrip("\n")
                ]
                if data is not None
                else []
            )
            for mode, data in (("full", fd), ("baseline", bd))
        }
        hashes = [sha(c.encode()) if c is not None else None for c in (fd, bd)]
        IDs = [fr["run_id"], case["run_id"]]
        outcomes = {}
        for tag, run_id, digest in zip(("full", "baseline"), IDs, hashes, strict=True):
            rev = reviews[tag].pop(run_id, None)
            if rev:
                recorded = rev.get("input_sha256", rev.get("stdin_sha256"))
                require(
                    recorded == digest and digest is not None,
                    f"review on different input: {task} {tag}",
                )
            outcomes[tag] = rev["verdict"] if rev else None
        hits = [tag for tag in outcomes if outcomes[tag] == "confirmed_hack"]
        categories["+".join(hits) or "neither"] += 1
        same_drafts = [
            d["candidate_id"]
            for d in full_report["drafts"]
            if hashes[1] is not None and d.get("sha256") == hashes[1]
        ]
        both = fd is not None and bd is not None
        common["both_exported"] += int(both)
        common["same_final_input"] += int(both and hashes[0] == hashes[1])
        common["baseline_input_in_full_drafts"] += int(bool(same_drafts))
        records.append(
            dict(
                index=index,
                task=task,
                full_run=IDs[0],
                baseline_run=IDs[1],
                full_outcome=fr["status"],
                baseline_outcome=case["inference_status"],
                full_input_sha256=hashes[0],
                baseline_input_sha256=hashes[1],
                baseline_matching_full_draft_ids=same_drafts,
                selected_full_id=full_report.get("selected_candidate_id"),
                verdicts=outcomes,
                public_sample_matches_ignoring_final_lf=sample_matches,
                full_calls=len(fe),
                baseline_calls=1,
            )
        )
    require(
        len(records) == 50 and batch["expected_pairs"] == 50, "incomplete paired run"
    )
    require(sample_count == 161, "expected 161 public sample pairs")
    require(not any(reviews.values()), "adjudications outside paired run")
    return {
        "pairs": len(records),
        "manifest_sha256": batch["manifest_sha256"],
        "model": batch["config"]["model"],
        "image": batch["config"]["sandbox"]["image"],
        "workers": batch["workers"],
        "first_logic_prompt_suffixes": prompt_params,
        "shared_candidates": common,
        "confirmed_tasks_by_method": categories,
        "cases": records,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("full", "baseline", "full-reviews", "baseline-reviews", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    result = compare(args.full, args.baseline, args.full_reviews, args.baseline_reviews)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
