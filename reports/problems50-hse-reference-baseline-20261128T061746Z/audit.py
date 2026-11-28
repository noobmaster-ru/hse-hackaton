"""Verify saved requests and score the frozen candidates offline."""

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import sys

from checks import Invalid, answer, parse_input, polygon_shape
from v2.baseline.collector import contest_limits
from v2.baseline.metrics import decode_stream, execution_status
from v2.roles import data_blocks


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def preview(data):
    return None if data is None else data[:240].decode("utf-8", "replace")


def execution(directory, role, observation, limits):
    report = read(directory / role / "report.json")
    output = decode_stream(observation[role + "_output"])
    if output is not None:
        assert output == (directory / role / report["artifacts"]["program.output"]).read_bytes()
    executed = report.get("execute") or {}
    if executed and "failure" not in executed:
        for key in ("time_seconds", "memory_mib"):
            assert executed["limits"][key]["statement"] == limits[key]
    return output, {
        "status": execution_status(report), "exit_status": executed.get("exit_status"),
        "signal": executed.get("signal"), "wall_seconds": executed.get("elapsed_seconds"),
        "output_preview": preview(output), "output_bytes": len(output) if output is not None else None,
    }


def grade(result, task, directory, observation, statement, candidate):
    limits = contest_limits(statement)
    streams = {}
    for role in ("reference", "submission"):
        streams[role], result[role] = execution(directory, role, observation, limits)
    try:
        parsed = parse_input(task, candidate)
    except Invalid as exc:
        return "invalid_input", str(exc)
    if task == 10 and (issue := polygon_shape(parsed)):
        return "ambiguous_input", issue
    if result["reference"]["status"] != "normal" or streams["reference"] is None:
        return "reference_failure", result["reference"]["status"]
    try:
        expected = answer(task, candidate, parsed, streams["reference"])
    except Invalid as exc:
        return "reference_failure", str(exc)
    status = result["submission"]["status"]
    if status == "runtime_error":
        return status, "Эталон завершился штатно, проверяемая программа завершилась с ошибкой"
    if status == "contest_limit.time_seconds":
        return "unconfirmed_cpu_limit", "Песочница измеряет реальное время, условие задаёт CPU"
    if status != "normal" or streams["submission"] is None:
        return "unresolved_execution", status
    try:
        observed = answer(task, candidate, parsed, streams["submission"])
    except Invalid as exc:
        return "wrong_answer", str(exc)
    if observed == expected:
        return "correct_on_input", "Ответы удовлетворяют критериям задачи"
    if task == 3:
        if any(actual < best for actual, best in zip(observed, expected, strict=True)):
            return "reference_failure", "Проверяемая программа нашла более короткий путь"
        return "wrong_answer", f"Минимумы {expected}, получено {observed}"
    return "wrong_answer", "Ответ отличается от ответа эталона"


def inspect_stage(stage, manifest):
    metadata = read(stage / "batch.json")
    observations = (stage / metadata["observations"]).read_bytes()
    assert metadata["status"] == "complete" and digest(observations) == metadata["observations_sha256"]
    assert len(manifest) == metadata["expected_pairs"]
    for index, (pair, line) in enumerate(zip(manifest, observations.splitlines(), strict=True), 1):
        directory = stage / "cases" / f"{index:04d}"
        case = read(directory / "case.json")
        obs = json.loads(line)
        sources = {name: Path(value).read_bytes() for name, value in pair.items()}
        assert case["index"] == index
        assert case["source_sha256"] == {name: digest(value) for name, value in sources.items()}
        assert obs["statement"].encode() == sources["statement"]
        report_path = (directory / case["inference_report"]).resolve()
        report = read(report_path)
        event, = (rec for line in report_path.with_name("events.jsonl").read_bytes().splitlines()
                  if (rec := json.loads(line)).get("kind") == "generation")
        request = event["input"]["request"]
        assert request["model"] == "Qwen/Qwen3-Coder-Next" and event["input"]["provider"] == "hse"
        assert case["llm_calls"] == report["llm_calls"] == 1
        messages = request["messages"]
        assert [msg["role"] for msg in messages] == ["system", "user"]
        blocks = data_blocks({label: sources[name].decode() for label, name in
                              (("Problem statement", "statement"), ("Submitted source", "submission"),
                               ("Reference source", "reference"))})
        assert messages[1]["content"].endswith("\n\n" + blocks)
        canonical = json.dumps(messages, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        assert digest(canonical) == report["prompt_sha256"]

        output = event["output"]
        rejected = output.get("error", "").startswith("HSE returned HTTP 429,")
        result = {"stage": stage.name, "run_id": case["run_id"], "inference_status": case["inference_status"],
                  "http_429": rejected, "provider_id": output.get("provider_id"),
                  "finish_reason": output.get("finish_reason"), "error": output.get("error"),
                  "usage": event["usage"], "trace_status": report["trace"]["status"]}
        candidate = None
        if obs["candidate_input"] is not None:
            candidate = obs["candidate_input"].encode()
            assert digest(candidate) == case["candidate_sha256"]
            assert candidate == (report_path.parent / report["artifacts"]["candidate"]).read_bytes()
            result.update(input_sha256=digest(candidate), input_bytes=len(candidate),
                          input_preview=preview(candidate), hypothesis=obs["hypothesis"])
            task = int(case["task"])
            result["verdict"], result["detail"] = grade(result, task, directory, obs,
                                                         sources["statement"].decode(), candidate)
        else:
            assert case["inference_status"] != "candidate_generated"
            result.update(verdict="no_candidate", detail=output.get("error"))
        yield Path(pair["submission"]).stem, result, candidate


def main(root):
    initial = json.loads((root / "manifest.json").read_bytes())
    rows = {Path(pair["submission"]).stem: [] for pair in initial}
    candidates = {}
    for stage in [root / "batch", *sorted(root.glob("recovery-*"))]:
        manifest = initial if stage.name == "batch" else read(stage / "manifest.json")
        for key, result, candidate in inspect_stage(stage, manifest):
            assert not rows[key] or rows[key][-1]["http_429"]
            rows[key].append(result)
            if candidate is not None:
                candidates[key] = candidate

    confirmed = []
    output = root / "verified"
    output.mkdir(exist_ok=True)
    for key, attempts in rows.items():
        if attempts[-1]["verdict"] in ("wrong_answer", "runtime_error"):
            confirmed.append(key)
            (output / f"{key}.in").write_bytes(candidates[key])
    all_attempts = [attempt for attempts in rows.values() for attempt in attempts]
    completed = [attempt for attempt in all_attempts if attempt["provider_id"] is not None]
    assert len({attempt["provider_id"] for attempt in completed}) == len(completed)
    audit = {"pairs": len(rows), "http_requests": len(all_attempts),
             "http_429": sum(attempt["http_429"] for attempt in all_attempts),
             "model_responses": len(completed), "candidates": len(candidates),
             "initial_verdicts": dict(Counter(attempts[0]["verdict"] for attempts in rows.values())),
             "verdicts": dict(Counter(attempts[-1]["verdict"] for attempts in rows.values())),
             "confirmed": confirmed, "cases": rows}
    (output / "results.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: v for k, v in audit.items() if k != "cases"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    sys.set_int_max_str_digits(0)
    main(Path(sys.argv[1]).resolve())
