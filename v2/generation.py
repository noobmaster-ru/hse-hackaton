"""Strategy registry, statement-scoped diagnostic evidence, and judge card presentation."""
import base64
import json


STRATEGIES = {"logic": "generate", "boundary": "boundary",
              "compiler_guided": "compiler_guided", "stress": "stress"}
PROFILES = ("gcc_warnings", "gcc_analyzer")
ALLOWED_WARNINGS = {"-Wduplicated-cond", "-Wbool-compare"}
STREAMS = ("compiler.stdout", "compiler.stderr", "program.stdout", "program.stderr")


def generation_config(value):
    if not isinstance(value, dict) or set(value) != {"strategies", "max_rounds", "max_unique_inputs"}:
        raise ValueError("Invalid generation configuration")
    flags = value["strategies"]
    if not isinstance(flags, dict) or set(flags) not in ({"logic", "boundary"}, set(STRATEGIES)):
        raise ValueError("Unknown or missing strategy switches")
    if any(type(flag) is not bool for flag in flags.values()):
        raise ValueError("Strategy switches must be boolean")
    for key in ("max_rounds", "max_unique_inputs"):
        if type(value[key]) is not int or value[key] < 1:
            raise ValueError(f"Invalid generation budget {key}")
    return {**value, "strategies": {name: flags.get(name, False) for name in STRATEGIES}}


def selected_diagnostics(raw_by_profile):
    records = {}
    for profile, raw in raw_by_profile.items():
        record = None
        for item in json.loads(raw):
            if item.get("kind") == "note":
                if record is not None and item not in record["notes"]:
                    record["notes"].append(item)
                continue
            record = None
            if item.get("kind") != "warning" or item.get("option") not in ALLOWED_WARNINGS:
                continue
            location = next(iter(item.get("locations", [])), {}).get("caret", {})
            if location.get("file") != "/job/main.cpp":
                continue
            key = (location.get("line"), location.get("column"), item["option"], item["message"])
            record = records.setdefault(key, {"line": key[0], "column": key[1], "flag": key[2],
                                              "message": key[3], "notes": [], "profiles": []})
            if profile not in record["profiles"]:
                record["profiles"].append(profile)
            for note in item.get("children", []):
                if note.get("kind") == "note" and note not in record["notes"]:
                    record["notes"].append(note)
    return [dict(records[key], diagnostic_id=f"d{i:02}") for i, key in enumerate(sorted(records), 1)]


def stream_view(path, truncated):
    if not path.is_file():
        return {"state": "absent"}
    data = path.read_bytes()
    size = len(data)
    parts = [data] if size <= 4096 else [data[:2048], data[-2048:]]
    try:
        parts = [part.decode("utf-8") for part in parts]
        encoding = "utf-8"
    except UnicodeDecodeError:
        parts = [base64.b64encode(part).decode() for part in parts]
        encoding = "base64"
    return {"state": "truncated" if truncated else ("available" if size else "empty"),
            "captured_bytes": size, "encoding": encoding,
            **({"content": parts[0]} if len(parts) == 1 else
               {"head": parts[0], "tail": parts[1], "omitted_bytes": size - 4096})}


def candidate_card(root, attempt):
    data = (root / attempt["path"]).read_bytes()
    card = {key: attempt[key] for key in ("candidate_id", "strategy", "hypothesis", "bytes", "sha256",
                                          "validation", "status", "submission", "output_check")}
    for key in ("target", "diagnostic_id"):
        if key in attempt:
            card[key] = attempt[key]
    if attempt["strategy"] == "stress" and len(data) > 4096:
        card.update(stdin_representation="generated", generator_code=(root / attempt["generator"]).read_bytes().decode(),
                    excerpt_encoding="base64", head=base64.b64encode(data[:512]).decode(),
                    tail=base64.b64encode(data[-512:]).decode(), omitted_bytes=len(data) - 1024)
    else:
        card.update(stdin_representation="exact", stdin=data.decode())
    result = attempt.get("sandbox", {})
    card["execution_count"] = attempt["execution_count"]
    card["streams"] = {}
    for name in STREAMS:
        group, suffix = name.split(".")
        phase = "compile" if group == "compiler" else "execute"
        obs = result.get(phase, {})
        card["streams"][name] = stream_view((root / attempt["path"]).with_name(name),
                                            obs.get(suffix + "_truncated", False))
    card["observations"] = {key: result[key] for key in ("compile", "execute", "breached_limit") if key in result}
    return card
