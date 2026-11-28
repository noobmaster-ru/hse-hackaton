"""Strategy registry, statement-scoped diagnostic evidence, and judge card presentation."""
import base64
import json
import math


STRATEGIES = {"logic": "generate", "boundary": "boundary",
              "compiler_guided": "compiler_guided", "stress": "stress",
              "knowledge_guided": "knowledge_guided", "differential": "differential"}
PROFILES = ("gcc_warnings", "gcc_analyzer")
ALLOWED_WARNINGS = {"-Wduplicated-cond", "-Wbool-compare", "-Wsign-compare",
                    "-Wparentheses", "-Wmisleading-indentation"}
STREAMS = ("compiler.output", "compiler.stderr", "program.output", "program.stderr")


SEARCH_DEFAULTS = {"local_attempts": 2, "batch_size": 12, "batch_bytes": 1048576, "batch_seconds": 60,
                   "duplicate_attempts": 2}


def generation_config(value):
    required = {"strategies", "max_rounds", "max_unique_inputs"}
    if not isinstance(value, dict) or set(value) - SEARCH_DEFAULTS.keys() != required:
        raise ValueError("Invalid generation configuration")
    flags = value["strategies"]
    if not isinstance(flags, dict) or not {"logic", "boundary"} <= flags.keys() <= STRATEGIES.keys():
        raise ValueError("Unknown or missing strategy switches")
    if any(type(flag) is not bool for flag in flags.values()):
        raise ValueError("Strategy switches must be boolean")
    value = {**SEARCH_DEFAULTS, **value}
    for key in ("max_rounds", "max_unique_inputs", *SEARCH_DEFAULTS):
        if type(value[key]) is not int or value[key] < 1:
            raise ValueError(f"Invalid generation budget {key}")
    return {**value, "strategies": {name: flags.get(name, False) for name in STRATEGIES}}


KNOWLEDGE_DEFAULTS = {
    "path": "knowledge", "usage_mode": "research", "retrieval_mode": "hybrid",
    "top_k_patterns": 15, "patterns_per_round": 10, "cases_per_pattern": 1,
    "recipes_per_pattern": 1, "max_context_bytes": 32768, "max_candidates_per_call": 3,
    "weights": {"algorithm": .35, "problem": .15, "data_structure": .15, "text": .35},
}


def knowledge_config(overrides):
    if not isinstance(overrides, dict) or overrides.keys() - KNOWLEDGE_DEFAULTS.keys():
        raise ValueError("Unknown Knowledge configuration")
    settings = {**KNOWLEDGE_DEFAULTS, **overrides}
    path = settings["path"]
    if not isinstance(path, str) or not path.strip() or "\0" in path:
        raise ValueError("Invalid Knowledge path")
    if settings["usage_mode"] not in ("contest", "research"):
        raise ValueError("Unsupported Knowledge usage mode")
    if settings["retrieval_mode"] not in ("hybrid", "bm25_only", "tags_only"):
        raise ValueError("Unsupported Knowledge retrieval mode")
    for key, low, high in (("top_k_patterns", 1, 1000), ("patterns_per_round", 1, 100),
                           ("cases_per_pattern", 0, 20), ("recipes_per_pattern", 0, 20),
                           ("max_context_bytes", 1, 65536), ("max_candidates_per_call", 1, 3)):
        value = settings[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"Invalid Knowledge setting {key}")
    if "patterns_per_round" not in overrides:
        settings["patterns_per_round"] = min(settings["patterns_per_round"], settings["top_k_patterns"])
    if settings["patterns_per_round"] > settings["top_k_patterns"]:
        raise ValueError("patterns_per_round exceeds top_k_patterns")
    weights = settings["weights"]
    if not isinstance(weights, dict) or weights.keys() != KNOWLEDGE_DEFAULTS["weights"].keys():
        raise ValueError("Invalid Knowledge weight keys")
    if any(type(v) not in (float, int) or not 0 <= v <= 1e100 for v in weights.values()):
        raise ValueError("Knowledge weights must be finite and nonnegative")
    if not math.isfinite(sum(weights.values())) or not any(weights.values()):
        raise ValueError("Invalid Knowledge weight total")
    return {**settings, "weights": dict(weights)}


def source_diagnostics(raw_by_profile):
    records = {}
    for profile, raw in raw_by_profile.items():
        record = None
        for item in json.loads(raw):
            if item.get("kind") == "note":
                if record is not None and item not in record["notes"]:
                    record["notes"].append(item)
                continue
            record = None
            if item.get("kind") != "warning":
                continue
            location = next(iter(item.get("locations", [])), {}).get("caret", {})
            if location.get("file") != "/job/main.cpp":
                continue
            key = (location.get("line"), location.get("column"), item.get("option", ""), item["message"])
            record = records.setdefault(key, {"line": key[0], "column": key[1], "flag": key[2],
                                              "message": key[3], "locations": [], "notes": [], "profiles": []})
            for span in item["locations"]:
                if span not in record["locations"]:
                    record["locations"].append(span)
            if profile not in record["profiles"]:
                record["profiles"].append(profile)
            for note in item.get("children", []):
                if note.get("kind") == "note" and note not in record["notes"]:
                    record["notes"].append(note)
    findings = []
    counts = {"d": 0, "r": 0}
    for key, record in sorted(records.items()):
        eligible = record["flag"] in ALLOWED_WARNINGS
        prefix = "d" if eligible else "r"
        counts[prefix] += 1
        findings.append(dict(record, generation_eligible=eligible, diagnostic_id=f"{prefix}{counts[prefix]:02}"))
    return findings


def selected_diagnostics(raw_by_profile):
    return [item for item in source_diagnostics(raw_by_profile) if item["generation_eligible"]]


def stream_view(path, truncated, preview_bytes=4096):
    if path is None or not path.is_file():
        return {"state": "absent"}
    size = path.stat().st_size
    with path.open("rb") as stream:
        if size <= preview_bytes:
            parts = [stream.read()]
        else:
            half = preview_bytes // 2
            parts = [stream.read(half)]
            stream.seek(half - preview_bytes, 2)
            parts.append(stream.read())
    try:
        parts = [part.decode("utf-8") for part in parts]
        encoding = "utf-8"
    except UnicodeDecodeError:
        parts = [base64.b64encode(part).decode() for part in parts]
        encoding = "base64"
    return {"state": "truncated" if truncated else ("available" if size else "empty"),
            "captured_bytes": size, "encoding": encoding,
            **({"content": parts[0]} if len(parts) == 1 else
               {"head": parts[0], "tail": parts[1], "omitted_bytes": size - preview_bytes})}


def round_record(root, attempt):
    record = {key: attempt[key] for key in ("candidate_id", "strategy", "hypothesis", "status")}
    record.update({k: attempt[k] for k in ("target", "diagnostic_id") if k in attempt})
    sandbox = attempt.get("sandbox", {})
    obs = sandbox.get("execute", {})
    path = attempt["artifacts"].get("program.output")
    elapsed = obs.get("elapsed_seconds")
    reason = (attempt["validation"].get("rule") or attempt["output_check"].get("rule")
              or sandbox.get("breached_limit") or attempt["submission"].get("reason")
              or attempt["output_check"].get("reason"))
    return dict(record, input=stream_view(root / attempt["path"], False, 160),
                stdout=stream_view(root / path if path and attempt["execution_count"] != 0 else None,
                                   obs.get("output_truncated", False), 256),
                execution_status=attempt["submission"]["status"],
                elapsed_ms=None if elapsed is None else round(elapsed * 1000, 3),
                reason=reason[:256] if reason else None)


def feedback_snapshot(records, comments, budget=32768):
    """Keep the newest whole records and comments within the serialized UTF-8 budget."""
    snapshot = {"records": [], "comments": [], "omitted_records": len(records), "omitted_comments": len(comments)}
    used = len(json.dumps(snapshot).encode())
    for key, items, cap in (("comments", comments, budget // 4), ("records", records, budget)):
        for item in reversed(items):
            cost = len(json.dumps(item, ensure_ascii=False).encode()) + 2
            if used + cost > cap:
                break
            used += cost
            snapshot[key].append(item)
            snapshot["omitted_" + key] -= 1
        snapshot[key].reverse()
    return snapshot


def candidate_card(root, attempt):
    data = (root / attempt["path"]).read_bytes()
    card = {key: attempt[key] for key in ("candidate_id", "strategy", "hypothesis", "bytes", "sha256",
                                          "validation", "status", "submission", "output_check")}
    for key in ("target", "diagnostic_id"):
        if key in attempt:
            card[key] = attempt[key]
    if "generator" in attempt and len(data) > 4096:
        card.update(input_representation="generated", generator_code=(root / attempt["generator"]).read_bytes().decode(),
                    excerpt_encoding="base64", head=base64.b64encode(data[:512]).decode(),
                    tail=base64.b64encode(data[-512:]).decode(), omitted_bytes=len(data) - 1024)
    else:
        card.update(input_representation="exact", input=data.decode())
    result = attempt.get("sandbox", {})
    card["execution_count"] = attempt["execution_count"]
    card["streams"] = {}
    for name in STREAMS:
        group, suffix = name.split(".")
        phase = "compile" if group == "compiler" else "execute"
        obs = result.get(phase, {})
        path = attempt["artifacts"].get(name)
        card["streams"][name] = stream_view(root / path if path else None,
                                            obs.get(suffix + "_truncated", False))
    card["observations"] = {key: result[key] for key in ("compile", "execute", "breached_limit") if key in result}
    return card
