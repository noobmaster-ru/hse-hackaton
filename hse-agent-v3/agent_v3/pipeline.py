from pathlib import Path
import time

from .logic import Logic
from harness.runtime.openrouter import OpenRouter
from harness.runtime.sandbox import Docker, Failure
from .session import Session


def record_example(files, group, example):
    directory = Path(group) / example.id
    files.bytes(directory / "counterexample.in", example.data)
    files.json(directory / "origin.json", {"generator": example.generator, "attempt": example.attempt,
                                         "example_id": example.id, "failure_type": example.failure_type})
    return str(directory / "counterexample.in")


def verify(task, examples, cfg, files, trace, factory):
    settings = cfg["verification"]
    verified = []
    summary = {"reference_executions": 0, "submission_executions": 0, "examples": [], **settings}
    reason = "empty" if not examples else "disabled"
    if examples and settings["enabled"]:
        reason = "completed"
        session = Session(task, cfg, files, trace, "verification", summary, factory)
        event = trace.event("verification_started", {}, {"examples": [e.id for e in examples]})
        try:
            with session.open(float("inf")):
                for example in examples:
                    verdicts = []
                    for i in range(1, settings["repetitions"] + 1):
                        base = Path("verification") / example.id / str(i)
                        obs = session.pair(example.data, base, {"example_id": example.id, "repeat": i,
                                                                "generator": example.generator}, parent_id=event)
                        verdicts.append(obs["comparison"])
                    passed = all(v == example.failure_type for v in verdicts)
                    summary["examples"].append({"example_id": example.id, "expected": example.failure_type,
                                                "observed": verdicts, "verified": passed})
                    if "sandbox_error" in verdicts:
                        reason = "sandbox_error"
                    if passed:
                        verified.append(example)
                        record_example(files, "verified_examples", example)
                        if len(verified) == 1:
                            files.bytes("final_counterexample.in", example.data)
        except KeyboardInterrupt:
            summary["stop_reason"] = "cancelled"
            files.json("verification/summary.json", summary)
            raise
        except Failure as exc:
            reason = exc.status
            summary["diagnostic"] = str(exc)
            for example in examples[len(summary["examples"]):]:
                summary["examples"].append({"example_id": example.id, "expected": example.failure_type,
                                            "observed": [], "verified": False, "error": reason})
    summary["stop_reason"] = reason
    files.json("verification/summary.json", summary)
    trace.event("verification_completed", {}, summary)
    return verified, summary


def run(task, cfg, files, trace, provider=None, factory=Docker, generators=None):
    start = time.monotonic()
    if generators is None:
        generators = ([Logic(cfg, files, trace, provider or OpenRouter(cfg["model"]), factory)]
                      if cfg["generators"]["logic"]["enabled"] else [])
    all_examples = []
    for generator in generators:
        example = generator.generate(task)
        if example is not None:
            record_example(files, "all_examples", example)
            all_examples.append(example)
    verified, final = verify(task, all_examples, cfg, files, trace, factory)
    selected = next(iter(verified), None)
    summaries = [g.summary for g in generators]
    reasons = [s["stop_reason"] for s in summaries]
    reason = final["stop_reason"] if all_examples else next(iter(reasons), "no_enabled_generators")
    errors = {"provider_error", "compilation_error", "sandbox_error", "unknown", "local_limit",
              "time_limit", "memory_limit"}
    if selected:
        status, reason = "verified", selected.failure_type
    elif reason in errors:
        status = "error"
    elif all_examples:
        status = "unverified"
    else:
        status = "not_found"
        if any(s.get("provider_errors") and s["provider_errors"] == s["llm_calls"] for s in summaries):
            status = "error"
        if any(s.get("sandbox_errors") and not s.get("attempts") for s in summaries):
            status = "error"
            reason = "sandbox_error"
    keys = ("llm_calls", "attempts", "duplicate_inputs", "parse_errors", "provider_errors",
            "reference_executions", "submission_executions")
    return {"status": status, "stop_reason": reason, "comparison": "exact", "input_validated": False,
            "interpretation": "Reproducible technical discrepancy only. Input validity and official verdict are unconfirmed.",
            "generators_started": len(generators), "generators_completed": len(summaries),
            **{k: sum(s.get(k, 0) for s in summaries) for k in keys},
            "verification_executions": {k: final[k] for k in ("reference_executions", "submission_executions")},
            "all_examples_count": len(all_examples), "verified_examples_count": len(verified),
            "all_examples": [e.id for e in all_examples], "verified_examples": [e.id for e in verified],
            "selected_generator": selected.generator if selected else None,
            "failure_type": selected.failure_type if selected else None,
            "token_usage": {k: {field: sum(s.get("token_usage", {}).get(k, {}).get(field, 0) for s in summaries)
                                for field in ("known_sum", "unknown_calls")}
                            for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
            "artifact": "final_counterexample.in" if selected else None, "wall_time_seconds": time.monotonic() - start}
