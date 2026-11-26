"""Join the new audit with the two archived experiments by manifest row and source hashes."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path


def load(path):
    return json.loads(path.read_bytes())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def first_request(directory):
    with (directory / "events.jsonl").open("rb") as stream:
        for line in stream:
            event = json.loads(line)
            if event.get("kind") == "generation" and event["name"] == "generator.generate":
                canonical = json.dumps(event["input"]["request"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                reply = event.get("output", {}).get("response")
                return sha(canonical.encode("utf-8")), sha(reply.encode("utf-8")) if isinstance(reply, str) else None
    return None, None


def compare(args):
    current = load(args.current / "metadata.json")
    prior = load(args.prior_full / "metadata.json")
    baseline = load(args.baseline / "batch.json")
    require(current["dataset"] == prior["dataset"] and
            current["dataset"]["manifest.json"] == baseline["manifest_sha256"], "Different manifests")
    cases = [json.loads(line) for line in (args.current / "cases.jsonl").open("rb")]
    require(len(cases) == len(current["pairs"]) == len(prior["pairs"]) == 50, "Missing rows")
    old_results = load(args.prior_full / "completion.json")["results"]
    verdicts = {}
    for name, file in (("prior_full", args.prior_verdicts), ("baseline", args.baseline_verdicts)):
        verdicts[name] = {row["index"]: row for row in load(file) if row["verdict"] == "confirmed_hack"}
    counters = {"initial_logic": Counter(), "prior_full": Counter(), "baseline": Counter()}
    confirmed = []
    for index, case in enumerate(cases, 1):
        task = case["task"]
        cur, old, result = current["pairs"][index - 1], prior["pairs"][index - 1], old_results[index - 1]
        base_dir = args.baseline / "cases" / f"{index:04d}"
        base_case = load(base_dir / "case.json")
        require(index == case["row"] == cur["row"] == old["row"] == result["row"] == base_case["index"] and
                task == cur["task"] == old["task"] == result["task"] == base_case["task"], "Case identity mismatch")
        for field in ("statement", "submission", "reference"):
            require(cur[field + "_sha256"] == old[field + "_sha256"] == base_case["source_sha256"][field],
                    task + ": source digest mismatch")
        before, before_reply = first_request(args.prior_full / "state" / "runs" / result["run_id"])
        after = case["journal"]["first_logic_request_sha256"]
        status = "identical" if before and before == after else (
            "different" if before and after else "missing_current" if before else "missing_prior_or_both")
        counters["initial_logic"][status] += 1
        if status == "identical" and before_reply and case["journal"]["first_logic_reply_sha256"]:
            same = before_reply == case["journal"]["first_logic_reply_sha256"]
            counters["initial_logic"]["same_reply_bytes" if same else "different_reply_bytes"] += 1
        for name, obs_path, run_id in (
            ("baseline", base_dir / "observation.jsonl", base_case["run_id"]),
            ("prior_full", args.prior_full / "pairs" / task / "observation.jsonl", result["run_id"]),
        ):
            obs = load(obs_path)
            require(sha(obs["statement"].encode()) == cur["statement_sha256"], task + ": statement mismatch")
            candidate = obs["candidate_stdin"]
            if candidate is None:
                continue
            digest = sha(candidate.encode())
            matches = [d for d in case["drafts"] if d["sha256"] == digest]
            selected = case.get("selected_input", {}).get("sha256") == digest
            counters[name]["issued"] += 1
            counters[name]["appeared_in_current_drafts"] += bool(matches)
            counters[name]["selected_again"] += selected
            if index in verdicts[name]:
                review = verdicts[name][index]
                require(review["run_id"] == run_id and review["stdin_sha256"] == digest, "Stale adjudication")
                confirmed.append({"previous_method": name, "task": task, "row": index, "stdin_sha256": digest,
                                  "matches": matches, "selected_again": selected, "current_run": case["run_id"],
                                  "current_comparison": case["comparison"]})
    return {"rows": len(cases), "identical_sources": len(cases) * 3, "counts": counters,
            "previously_confirmed_inputs": confirmed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("current", "prior-full", "baseline", "prior-verdicts", "baseline-verdicts"):
        parser.add_argument("--" + name, type=Path, required=True)
    print(json.dumps(compare(parser.parse_args()), ensure_ascii=False, indent=2))
