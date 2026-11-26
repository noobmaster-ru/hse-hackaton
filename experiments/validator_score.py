"""Offline checks for an immutable validator_eval run against the fa361e6 panels."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime

from experiments.validator_eval import dataset_tasks, lines, load, sha
from v2.sandbox import Sandbox
from v2.validators import save_json


HISTORY = "trickybugs50-validator-evaluation-fa361e6"
HISTORICAL_FILES = {
    f"{HISTORY}/external-checks.jsonl": "74418349f81b151a9d157f70eb2855a52a52676c6ea8e66dc7157e19bbd34f49",
    f"{HISTORY}/output_checks.json": "f3277895ccc2f23915dbd0f81da1d1d1dc9f9f51f98e88c4f4afbefbdf19a6b2",
    "trickybugs50-followup-20261126/output_checks.json": "03f1cdda6c6b6434a61ce0f7b6b85946e5e8bfb7d2200aa834e1a13ddefafd62",
}
ARCHIVE_DIGESTS = {
    "clean": "e1dfb2ca1dc3214736bf3ae77db600ea311cc98e4b34be9b3bc5c5f0767725f5",
    "fixed": "46ae10ad6ade3607c31c5fe86e17318a26da8a6017e57bd31d07382518cc4a98",
}


def archive(directory, tasks, version):
    manifest_path = directory / "manifest.json"
    if sha(manifest_path.read_bytes()) != ARCHIVE_DIGESTS[version]:
        raise ValueError(f"Unexpected {version} archive")
    result = {}
    for row in load(manifest_path)["pairs"]:
        task = row["task"]
        pair = tuple((directory / task / stream).read_bytes() for stream in ("stdin", "stdout"))
        if (tuple(map(sha, pair)) != (row["input_sha256"], row["output_sha256"])
                or any(pair[0].split() == inp.split() for inp, _ in tasks[task][1])):
            raise ValueError(f"Invalid archived pair for {task}")
        result[task] = pair
    if result.keys() != tasks.keys():
        raise ValueError("Incomplete archive")
    return result


def history(directory):
    for filename, digest in HISTORICAL_FILES.items():
        if sha((directory / filename).read_bytes()) != digest:
            raise ValueError(f"Changed historical evidence: {filename}")
    old = {(r["task"], r["kind"]): r for r in lines(directory / HISTORY / "external-checks.jsonl")}
    panels = defaultdict(dict)
    for filename in ("trickybugs50-followup-20261126/output_checks.json", f"{HISTORY}/output_checks.json"):
        recent = filename.startswith(HISTORY)
        for row in load(directory / filename)["results"]:
            case = {k: row[k] for k in ("official_stdin_sha256", "stdout", "expected")}
            task, name = row["task"], row["case"]
            if name in panels[task] and panels[task][name] != case:
                raise ValueError(f"Historical case changed between runs: {task}/{name}")
            panels[task][name] = case
            if recent:
                case["previous_observed"] = row["observed"]
    return old, panels


def evaluate(record, tasks, clean, fixed, panels, input_panel, old, sandbox, directory):
    task, kind = record["task"], record["kind"]
    statement, official = tasks[task]
    prior = old[task, kind]
    if record["statement_sha256"] != sha(statement.encode()) or prior["statement_sha256"] != record["statement_sha256"]:
        raise ValueError(f"Statement mismatch: {task}")
    prev_positive = (prior["stage_status"] == "accepted"
                     and all(t["status"] == "accept" for t in prior["official"])
                     and prior["clean_archive"]["status"] == "accept")
    prior_nbsp = prior["nbsp"]["status"] if prior["nbsp"] else None
    output = {"task": task, "kind": kind, "positive": False, "old_positive": prev_positive,
              "old_nbsp": prior_nbsp, "checks": [], "stage_status": record["status"],
              "sandbox_executions": 0}
    if record["status"] != "accepted":
        return output
    role_dir = directory / "results" / task / kind
    artifact = role_dir / "accepted-validator.json"
    if sha(artifact.read_bytes()) != record["artifact_sha256"] or sha((role_dir / "events.jsonl").read_bytes()) != record["trace_sha256"]:
        raise ValueError(f"Changed validator or trace: {task}/{kind}")
    accepted = load(artifact)
    code = accepted["code"]
    if kind == "input":
        output["integer_input_guard"] = accepted["checks"]["integer_input_guard"]
    targets = [(f"official/{i}", "accept", pair, None) for i, pair in enumerate(official, 1)]
    targets.append(("clean_archive", "accept", clean[task], None))
    targets.append(("fixed_archive", "accept", fixed[task], None))
    if kind == "input" and b" " in fixed[task][0]:
        edited = fixed[task][0].replace(b" ", "\u00a0".encode(), 1)
        targets.append(("nbsp", None, (edited, b""), prior_nbsp))
    if kind == "input" and task in input_panel:
        for name, input in input_panel[task]["reject"].items():
            targets.append((f"input_negative/{name}", "reject", (input.encode(), b""), None))
    if kind == "output":
        first_input = official[0][0]
        for name, case in panels[task].items():
            if sha(first_input) != case["official_stdin_sha256"]:
                raise ValueError(f"Different panel input for {task}")
            targets.append((f"format/{name}", case["expected"], (first_input, case["stdout"].encode()),
                            case.get("previous_observed")))
    memo = {}
    observed_dir = directory / "external-evidence" / task / kind
    observed_dir.mkdir(parents=True, exist_ok=True)
    for name, expected, (input_data, output_data), previous in targets:
        arguments = (sha(input_data), sha(output_data) if kind == "output" else None)
        if arguments not in memo:
            obs = (sandbox.validate_input(code, input_data) if kind == "input"
                   else sandbox.validate(code, input_data, output_data))
            file = observed_dir / f"observation-{len(memo)+1}.json"
            save_json(file, obs)
            memo[arguments] = {"observed": obs["status"], "observation": str(file.relative_to(directory)),
                               "evidence_sha256": sha(file.read_bytes())}
        output["checks"].append({"case": name, "expected": expected, "previous": previous,
                                 "input_sha256": arguments[0], "output_sha256": arguments[1],
                                 **memo[arguments]})
    output["sandbox_executions"] = len(memo)
    output["positive"] = all(c["observed"] == "accept" for c in output["checks"]
                             if c["case"].startswith("official/") or c["case"] == "clean_archive")
    return output


def summarize(records, external):
    result = {"selected_roles": len(records), "per_kind": {}, "external": {}}
    good = defaultdict(set)
    for kind in ("input", "output"):
        rows = [r for r in records if r["kind"] == kind]
        vals = [r for r in external if r["kind"] == kind]
        usage = Counter()
        for row in rows:
            usage.update(row["usage"])
        result["per_kind"][kind] = {
            "status": dict(Counter(r["status"] for r in rows)),
            "accepted_by_attempt": dict(Counter(r["accepted_attempt"] for r in rows if r["accepted_attempt"])),
            "delivery": dict(Counter(r["delivery"] for r in rows)), "usage": dict(usage),
            **{f: sum(r[f] for r in rows) for f in ("calls", "calls_without_usage", "response_retries",
               "operations_retried", "retry_recoveries", "code_repairs", "automatic_syntax_repairs",
               "sandbox_executions", "elapsed_seconds")},
            "terminal_malformed_operations": dict(Counter(op for r in rows for op in r["malformed_operations_exhausted"])),
        }
        good[kind] = {r["task"] for r in vals if r["positive"]}
        checks = [c for r in vals for c in r["checks"]]
        result["external"][kind] = {
            "official": dict(Counter(c["observed"] for c in checks if c["case"].startswith("official/"))),
            "clean_archive": dict(Counter(c["observed"] for c in checks if c["case"] == "clean_archive")),
            "positive_roles": len(good[kind]), "external_executions": sum(r["sandbox_executions"] for r in vals),
            "previous_pass_now_fail": sorted(r["task"] for r in vals if r["old_positive"] and not r["positive"]),
            "previous_fail_now_pass": sorted(r["task"] for r in vals if not r["old_positive"] and r["positive"]),
        }
    controls = [c for r in external for c in r["checks"] if c["case"].startswith("format/")]
    result["output_controls"] = dict(Counter(f"{c['expected']}/{c['observed']}" for c in controls))
    result["paired_output_controls"] = dict(Counter(f"{c['expected']}/{c['previous']}/{c['observed']}"
                                                     for c in controls if c["previous"]))
    result["control_mismatches"] = [[r["task"], c["case"], c["expected"], c["observed"]] for r in external
                                    for c in r["checks"] if c["case"].startswith("format/")
                                    and c["expected"] != c["observed"]]
    input_controls = [(r["task"], c) for r in external for c in r["checks"]
                      if c["case"].startswith("input_negative/")]
    result["input_negative"] = dict(Counter(c["observed"] for _, c in input_controls))
    result["input_negative_mismatches"] = [[t, c["case"], c["observed"]] for t, c in input_controls
                                            if c["observed"] != "reject"]
    nbsp = Counter()
    paired = Counter()
    paired_by_guard = defaultdict(Counter)
    for r in external:
        if r["kind"] == "input":
            obs = {c["case"]: c["observed"] for c in r["checks"]}
            outcome = obs.get("nbsp", "no_artifact") if obs.get("fixed_archive") == "accept" else "no_passing_control"
            if obs.get("fixed_archive") == "accept" and "nbsp" in obs:
                nbsp[obs["nbsp"]] += 1
            if r["old_nbsp"]:
                transition = f"{r['old_nbsp']}/{outcome}"
                paired[transition] += 1
                group = {True: "guarded", False: "other_accepted", None: "no_artifact"}[r.get("integer_input_guard")]
                paired_by_guard[group][transition] += 1
    result["nbsp_on_accepted_original"], result["paired_nbsp"] = dict(nbsp), dict(paired)
    result["paired_nbsp_by_guard"] = dict(paired_by_guard)
    result["tasks_with_both"] = sorted(good["input"] & good["output"])
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "run", "history", "clean", "fixed"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--workers", type=int, default=6)
    args = p.parse_args()
    meta, done = load(args.run / "metadata.json"), load(args.run / "completion.json")
    rows = done["results"]
    if ([(r["task"], r["kind"]) for r in rows] != [tuple(v) for v in meta["selected_roles"]]
            or len(rows) != done["selected"]):
        raise ValueError("Incomplete role set")
    for filename, digest in meta["dataset"].items():
        if sha((args.dataset / filename).read_bytes()) != digest:
            raise ValueError("Dataset differs from build")
    tasks = dataset_tasks(args.dataset)
    clean = archive(args.clean, tasks, "clean")
    fixed = archive(args.fixed, tasks, "fixed")
    previous, panels = history(args.history)
    sandbox = Sandbox(meta["config"])
    if sandbox.validator_runtime_id() != meta["config"]["sandbox"]["image"]:
        raise ValueError("Sandbox image differs from build")
    input_panel = load(Path(__file__).with_name("validator_input_panel.json"))
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        checks = list(pool.map(lambda r: evaluate(r, tasks, clean, fixed, panels, input_panel, previous, sandbox, args.run), rows))
    save_json(args.run / "external.json", checks)
    metrics = summarize(rows, checks)
    metrics["started_utc"] = meta["started_utc"]
    metrics["finished_utc"] = done["finished_utc"]
    metrics["build_wall_seconds"] = (datetime.fromisoformat(done["finished_utc"]) -
                                     datetime.fromisoformat(meta["started_utc"])).total_seconds()
    metrics["input_negative_panel_sha256"] = sha(Path(__file__).with_name("validator_input_panel.json").read_bytes())
    metrics["scoring_source_sha256"] = sha(Path(__file__).read_bytes())
    save_json(args.run / "summary.json", metrics)


if __name__ == "__main__":
    main()
