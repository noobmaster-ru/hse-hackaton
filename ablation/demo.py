"""Three public solution-generation controls with one optional semantic repair."""
from dataclasses import dataclass
import difflib
import json
import os
from pathlib import Path
import random
import re
import time

from dataset_eval import equivalent, expected_output, validate_small
from study import (Artifacts, Docker, HSE, Ledger, MODEL, Program, ProviderError,
                   TASKS, arguments, perform, prepare, study_config, taskset, usable, write)


@dataclass(frozen=True)
class Case:
    label: str
    stdin: bytes
    expected: bytes
    partition: str


def fixed_inputs(task):
    """Generate disjoint visible and holdout cases independently of model output."""
    rng = random.Random(20261129)
    if task == "agc034_a":
        pool = []
        for n in range(6, 11):
            for end in ((n - 1, n), (n, n - 1)):
                obstacles = [set(), *({i} for i in range(3, n - 1)),
                             *({i, i + 1} for i in range(3, n - 2))]
                for rocks in obstacles:
                    grid = "".join("#" if pos in rocks else "." for pos in range(1, n + 1))
                    pool.append(f"{n} 1 2 {end[0]} {end[1]}\n{grid}\n")
    elif task == "abc156_c":
        pool = [f"{n}\n" + " ".join(str(rng.randint(1, 100)) for _ in range(n)) + "\n"
                for n in range(1, 32)]
    elif task == "abc127_e":
        pool = [f"{n} {m} {k}\n" for n in range(1, 6) for m in range(1, 6)
                if n * m <= 16 for k in range(2, n * m + 1)]
    else:
        raise ValueError("Unknown demo task")
    rng.shuffle(pool)
    return [candidate.encode() for candidate in pool]


def cases(task, statement):
    parts = re.split(rb"^Sample (Input|Output) (\d+)\r?\n", statement, flags=re.MULTILINE)
    official = {"Input": {}, "Output": {}}
    for role, index, raw in zip(parts[1::3], parts[2::3], parts[3::3]):
        official[role.decode()][int(index)] = raw.strip() + b"\n"
    suite = []
    seen = set(official["Input"].values())
    for i, data in official["Input"].items():
        if validate_small(task, data):
            expected = expected_output(task, data)
            if not equivalent(expected.split(), official["Output"][i]):
                raise ValueError("Invalid oracle for published sample")
            suite.append(Case(f"sample-{i}", data, expected, "sample"))
    chosen = []
    for data in fixed_inputs(task):
        if data not in seen:
            if not validate_small(task, data):
                raise ValueError("Invalid frozen demo input")
            seen.add(data)
            chosen.append(data)
        if len(chosen) == 12:
            break
    if len(chosen) != 12:
        raise ValueError("Insufficient distinct demo inputs")
    for i, data in enumerate(chosen):
        partition = "diagnostic" if i < 6 else "holdout"
        suite.append(Case(f"{partition}-{i % 6 + 1}", data, expected_output(task, data), partition))
    return suite


def parse_code(reply):
    if not isinstance(reply, str) or not reply.strip():
        return None
    body = reply.strip()
    if body.startswith("```"):
        match = re.fullmatch(r"```(?:python|py)?[ \t]*\r?\n(.*?)\r?\n```", body, re.DOTALL)
        if not match:
            return None
        body = match.group(1)
    if not body.strip():
        return None
    return (body + "\n").encode()


def model_call(ledger, task, phase, folder, prompt):
    payload = {"model": HSE.model, **MODEL, "messages": [
        {"role": "system", "content": "Solve the programming problem in Python 3. Return only the complete Python source, without explanations."},
        {"role": "user", "content": prompt},
    ]}
    write(folder / "request.json", payload)
    try:
        ledger.reserve(task, "demo_" + phase)
    except RuntimeError:
        return None, {"status": "budget_exhausted", "physical": 0}
    start = time.time()
    try:
        reply = HSE({"timeout_seconds": 35}).complete(payload)
        write(folder / "response.json", reply.envelope)
        code = parse_code(reply.text)
        meta = {"status": "generated" if code else "parse_error", "physical": 1,
                "usage": reply.usage, "http": reply.http_status, "seconds": time.time() - start}
        if code:
            (folder / "solution.py").write_bytes(code)
        return code, meta
    except ProviderError as exc:
        error = {"status": "provider_error", "physical": 1, "http": exc.http_status,
                 "seconds": time.time() - start, "diagnostic": exc.response}
        write(folder / "error.json", error)
        return None, error


def judge(task, programs, cfg, folder, program, suite):
    files = Artifacts(folder)
    results = {}
    try:
        with Docker(cfg["sandbox"], programs.limits, time.monotonic() + 120) as box:
            files.json("environment.json", box.metadata)
            prepare(box, "submission", program, files, Path("build"))
            for c in suite:
                base = Path(c.label)
                files.bytes(base / "stdin", c.stdin)
                files.bytes(base / "expected", c.expected)
                run = perform(box, "run", "submission", program, c.stdin, files, base)
                if run.status == "success" and usable(run):
                    status = "pass" if equivalent(c.expected.split(), run.stdout) else "wrong_answer"
                else:
                    status = run.status if run.status != "success" else "incomplete_capture"
                results[c.label] = {"partition": c.partition, "status": status}
    except Exception as exc:
        status = getattr(exc, "status", "infrastructure_error")
        files.json("failure.json", {"status": status, "error": str(exc)})
        for c in suite:
            results.setdefault(c.label, {"partition": c.partition, "status": status})
    write(folder / "results.json", results)
    return results


def repair_case(suite, controls, initial):
    return next((c for c in suite if c.partition != "holdout"
                 and controls[c.label]["status"] == "pass"
                 and initial[c.label]["status"] == "wrong_answer"), None)


def run(args):
    manifest = json.loads(args.manifest.read_bytes())
    root = args.out / "demo"
    root.mkdir(parents=True, exist_ok=False)
    ledger = Ledger(args.out / "ledger.sqlite")
    cfg = study_config("full")
    halted = any(json.loads(p.read_bytes()).get("http") in (401, 403, 429)
                 for p in args.out.glob("*/*/wire/*/error.json"))
    report = {}
    for task in TASKS:
        folder = root / task
        programs = taskset(args.data, manifest, task, args.translations, "full")
        suite = cases(task, programs.statement)
        ctl = judge(task, programs, cfg, folder / "reference", programs.reference, suite)
        item = {"reference": ctl, "generated": None, "initial": {}, "repair": None,
                "final": {}, "suite": [c.label for c in suite],
                "full_search": "not_run_separate_demo_budget"}
        report[task] = item
        if halted:
            item["generated"] = {"status": "not_run_provider_stop", "physical": 0}
        else:
            code, gen = model_call(ledger, task, "generate", folder / "generate", programs.statement.decode())
            item["generated"] = gen
            halted = gen.get("http") in (401, 403, 429)
            if code is not None:
                initial = judge(task, programs, cfg, folder / "initial", Program(code, "py"), suite)
                item["initial"] = item["final"] = initial
                witness = repair_case(suite, ctl, initial)
                if witness:
                    observed = (folder / "initial" / witness.label / "stdout.txt").read_bytes()
                    prompt = ("Repair the following solution.\n" + programs.statement.decode()
                              + "\nProgram:\n" + code.decode() + "\nInput:\n" + witness.stdin.decode()
                              + "\nExpected output:\n" + witness.expected.decode()
                              + "\nObserved output:\n" + observed[:1000].decode(errors="replace"))
                    repaired, meta = model_call(ledger, task, "repair", folder / "repair", prompt)
                    item["repair"] = {**meta, "case": witness.label, "successful_replay": None}
                    halted = meta.get("http") in (401, 403, 429)
                    if repaired is not None:
                        item["final"] = judge(task, programs, cfg, folder / "final", Program(repaired, "py"), suite)
                        item["repair"]["successful_replay"] = item["final"][witness.label]["status"] == "pass"
                        diff = difflib.unified_diff(code.decode().splitlines(True), repaired.decode().splitlines(True),
                                                   fromfile="initial.py", tofile="repaired.py")
                        (folder / "repair" / "solution.diff").write_text("".join(diff))
        write(root / "results.json", report)
        print(task, "demo", item["generated"]["status"], flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    run(arguments())
