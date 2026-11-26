"""Score the original code3 builders at the first successful gate, using no new LLM calls."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from experiments.validator_eval import dataset_tasks, lines, load, sha
from experiments.validator_score import archive, evaluate, history
from v2.sandbox import Sandbox
from v2.validators import remove_trailing_brace, save_json


def first_build(row, prior_run, output):
    task, kind = row["task"], row["kind"]
    trace = prior_run / "results" / task / kind / "events.jsonl"
    if sha(trace.read_bytes()) != row["trace_sha256"]:
        raise ValueError(f"Trace hash mismatch: {task}/{kind}")
    events = lines(trace)
    stage = next((i for i, e in enumerate(events) if e["name"] == "evaluator.review"), None)
    if stage is None:
        if row["status"] == "accepted":
            raise ValueError("Accepted baseline validator has no review call")
        return {**row, "source_code_sha256": None}

    iteration = events[stage]["input"]["iteration"]
    current = [e for e in events[:stage] if e["input"].get("iteration") == iteration]
    construction, = [e["output"] for e in current if e["name"] == "validator.construction"]
    syntax = [e for e in current if e["name"] == "validator.syntax"]
    fixtures = [e["output"] for e in current if e["name"] == "validator.fixture"]
    if not fixtures or not all(f["agrees"] for f in fixtures) or syntax[-1]["output"]["status"] != "ok":
        raise ValueError(f"Passing gates unverified: {task}/{kind}")

    code = construction["code"]
    if len(syntax) == 2 and syntax[-1]["input"]["automatic_repair"]:
        # The compiler reports the original source line, before the optional lexical guard.
        from v2.validator_checks import INTEGER_INPUT_GUARD
        suffix = INTEGER_INPUT_GUARD if construction["integer_input_guard"] else ""
        source = code.removesuffix(suffix) if suffix else code
        code = remove_trailing_brace(source, syntax[0]["output"]["error"]) + suffix
    digest = sha(code.encode())
    if digest != syntax[-1]["input"]["code_sha256"]:
        raise ValueError(f"Code differs from compiled source: {task}/{kind}")
    dest = output / "results" / task / kind
    dest.mkdir(parents=True)
    (dest / "events.jsonl").symlink_to(trace.resolve())
    # The scorer verifies artifact and trace hashes before starting isolated Docker executions.
    artifact = dest / "accepted-validator.json"
    save_json(artifact, {"code": code, "checks": {"integer_input_guard": construction["integer_input_guard"]},
                         "source": "historical_first_review", "iteration": iteration})
    return {**row, "status": "accepted", "artifact_sha256": sha(artifact.read_bytes()),
            "source_code_sha256": digest, "first_gated_attempt": iteration + 1}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "prior", "published", "output", "fixed", "clean", "history"):
        cli.add_argument("--" + name, type=Path, required=True)
    cli.add_argument("--workers", type=int, default=8)
    args = cli.parse_args()
    meta = load(args.published / "metadata.json")
    for filename in ("completion.json", "metadata.json"):
        if (args.prior / filename).read_bytes() != (args.published / filename).read_bytes():
            raise ValueError(f"Historical run differs from published {filename}")
    sandbox = Sandbox(meta["config"])
    if sandbox.validator_runtime_id() != meta["config"]["sandbox"]["image"]:
        raise ValueError("Historical sandbox image mismatch")
    for filename, expected in meta["dataset"].items():
        if sha((args.dataset / filename).read_bytes()) != expected:
            raise ValueError("Dataset mismatch")
    tasks = dataset_tasks(args.dataset)
    prior, panels = history(args.history)
    clean = archive(args.clean, tasks, "clean")
    fixed = archive(args.fixed, tasks, "fixed")
    panel = Path("experiments/validator_input_panel.json")
    scoring_policy = load(args.published / "summary.json")
    if (sha(panel.read_bytes()) != scoring_policy["input_negative_panel_sha256"] or
            sha(Path("experiments/validator_score.py").read_bytes()) != scoring_policy["scoring_source_sha256"]):
        raise ValueError("Scoring policy mismatch")
    input_panel = load(panel)
    args.output.mkdir(parents=True, exist_ok=False)
    records = [first_build(row, args.prior, args.output) for row in load(args.published / "completion.json")["results"]]
    if len({(r["task"], r["kind"]) for r in records}) != 100:
        raise ValueError("Incomplete published comparison")

    def check(record):
        score = evaluate(record, tasks, clean, fixed, panels, input_panel, prior, sandbox, args.output)
        score["first_gated_attempt"] = record.get("first_gated_attempt")
        score["source_code_sha256"] = record["source_code_sha256"]
        return score

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        results = list(executor.map(check, records))
    save_json(args.output / "first-build-external.json", results)


if __name__ == "__main__":
    main()
