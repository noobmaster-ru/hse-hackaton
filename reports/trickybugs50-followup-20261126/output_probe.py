"""Replay labeled output-format controls using the frozen 513069b validator sandbox."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys


# These groups were assigned from the statements' Output sections.
ENUMS = {
    "abc164_b": ("Yes", "No"), "abc157_b": ("Yes", "No"),
    "agc034_a": ("Yes", "No"), "arc090_b": ("Yes", "No"), "agc038_d": ("Yes", "No"),
    "abc100_a": ("Yay!", ":("),
}
SPACE_PAIR = {"abc154_a", "arc088_d"}
INTEGER_LINES = {"abc159_d", "abc160_d", "abc119_d", "abc123_d", "arc061_b"}
TOKEN_LIST = {"arc102_c"}  # Only the integer count is stated in the Output section.
CUSTOM = ENUMS.keys() | SPACE_PAIR | INTEGER_LINES | TOKEN_LIST | {"abc112_b"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def controls(task, sample_stdout, builtin):
    text = sample_stdout.decode("utf-8")
    yield "official_sample_1", "accept", text
    yield "empty", "reject", ""
    yield "extra_invalid_token", "reject", text.rstrip("\n") + " INVALID\n"
    if task in ENUMS:
        first, second = ENUMS[task]
        alternative = second if text.strip() == first else first
        yield "other_legal_literal", "accept", alternative + "\n"
        yield "case_mismatch", "reject", first.swapcase() + "\n"
        yield "both_legal_literals", "reject", first + " " + second + "\n"
        yield "incomplete_token", "reject", first[:-1] + "\n"
        return
    if task == "abc112_b":
        yield "other_legal_literal", "accept", "TLE\n"
        yield "case_mismatch", "reject", "tle\n"
    tokens = text.split()
    # Task-relative count/shape comes from the unchanged first official sample input.
    if not all(t.isascii() and t.lstrip("+-").isdigit() for t in tokens):
        raise ValueError(f"nondecimal official first output: {task}")
    joiner = "\n" if task in INTEGER_LINES or task in TOKEN_LIST else " "

    def replace_first(value):
        return joiner.join([value, *tokens[1:]]) + "\n"

    # The repository's integer-output grammar is ASCII [+-]?[0-9]+.
    yield "signed_leading_zero", "accept", replace_first(f"+00{abs(int(tokens[0]))}" if int(tokens[0]) >= 0
                                                        else f"-00{abs(int(tokens[0]))}")
    yield "decimal_point", "reject", replace_first("1.0")
    yield "digit_separator", "reject", replace_first("1_0")
    yield "non_ascii_digit", "reject", replace_first("\u0661")
    yield "extra_numeric_field", "reject", joiner.join([*tokens, "1"]) + "\n"
    if builtin or task == "abc112_b":
        return
    yield "missing_numeric_field", "reject", joiner.join(tokens[:-1]) + "\n"
    if task in INTEGER_LINES:
        yield "integer_lines_merged", "reject", tokens[0] + " " + tokens[1] + "\n" + "\n".join(tokens[2:]) + "\n"
    elif task in SPACE_PAIR:
        yield "space_pair_on_separate_lines", "reject", "\n".join(tokens) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("published_report", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    meta = load(args.run / "metadata.json")
    if meta["source_git_revision"] != "513069bc2ef91ad1dc4764352f82384309e978ac":
        raise ValueError("expected the original evaluation revision")
    code_root = args.run / "code"
    sys.path.insert(0, str(code_root / "reports" / "trickybugs50-validator-evaluation"))
    from check_official_samples import dataset_tasks, Sandbox
    from v2.validators import SINGLE_INTEGER

    sandbox = Sandbox(meta["config"])
    if sandbox.validator_runtime_id() != meta["image"]:
        raise ValueError("frozen sandbox image differs")
    records = [json.loads(row) for row in (args.published_report / "cases.jsonl").read_bytes().splitlines()]
    accepted = {r["task"]: r for r in records if r["kind"] == "output" and r["status"] == "accepted"}
    if len(accepted) != 50:
        raise ValueError("expected all 50 output roles")
    codes = {}
    selected = {}
    for row, samples in dataset_tasks(args.dataset):
        task = row["task"]
        d = args.run / "results" / task / "output"
        result = load(d / "result.json")
        art = (d / "accepted-validator.json").read_bytes()
        code = json.loads(art)["code"]
        rec = accepted[task]
        if (sha(art), sha(code.encode()), row["sha256"]["statement"]) != (
                result["artifact_sha256"], rec["accepted_code_sha256"], rec["statement_sha256"]):
            raise ValueError(f"{task}: identity mismatch")
        builtin = rec["attempts"][-1]["construction"] == "compile_builder_recipe"
        if builtin != (code == SINGLE_INTEGER) or builtin == (task in CUSTOM):
            raise ValueError(f"unexpected role or grammar class: {task}")
        codes[task] = sha(code.encode())
        if not builtin or task == "abc156_c":
            selected[task] = (row, samples[0], builtin, code)
    if set(selected) != CUSTOM | {"abc156_c"}:
        raise ValueError("unexpected custom output corpus")
    jobs = []
    for task, (row, (stdin, reference), builtin, code) in selected.items():
        for label, expected, stdout in controls(task, reference, builtin):
            jobs.append((task, row, stdin, builtin, code, label, expected, stdout))

    args.out.mkdir(parents=True, exist_ok=True)
    raw = args.out / "raw"
    raw.mkdir(exist_ok=True)

    def check(job):
        task, row, stdin, builtin, code, label, expected, stdout = job
        observed = sandbox.validate(code, stdin, stdout.encode("utf-8"))
        observed_bytes = json.dumps(observed, ensure_ascii=False, indent=2).encode() + b"\n"
        (raw / f"{task}-{label}.json").write_bytes(observed_bytes)
        if observed["status"] not in {"accept", "reject"}:
            raise RuntimeError(f"non-verdict for {task}/{label}: {observed['status']}")
        return {"task": task, "kind": "builtin_representative" if builtin else "model",
                "case": label, "statement_sha256": row["sha256"]["statement"], "validator_sha256": codes[task],
                "official_stdin_sha256": sha(stdin), "stdout": stdout, "expected": expected,
                "observed": observed["status"], "rule": observed.get("rule"), "observation_sha256": sha(observed_bytes)}

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(check, jobs))
    groups = {}
    for group in ("model", "builtin_representative"):
        checks = [r for r in results if r["kind"] == group]
        groups[group] = {
            "validators_executed": len({r["task"] for r in checks}),
            "verdicts": dict(Counter(f"{r['expected']}_expected/{r['observed']}" for r in checks)),
            "cases_with_disagreement": [[r["task"], r["case"]] for r in checks if r["expected"] != r["observed"]],
        }
    bundle = {"revision": meta["source_git_revision"], "image_id": meta["image"], "probe_sha256": sha(Path(__file__).read_bytes()),
              "builtin_copies_verified": len(codes) - len(CUSTOM), "groups": groups, "results": results}
    (args.out / "output_checks.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(groups, ensure_ascii=False))


if __name__ == "__main__":
    main()
