import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .providers import LLM_PROFILES

ROOT = Path(__file__).resolve().parent.parent
ROLES = ("reference", "submission")


def configuration(path, *, harness=False, llm=None):
    defaults = json.loads((ROOT / "config.json").read_bytes())
    supplied = json.loads(path.read_bytes())

    def merge(base, updates, prefix=""):
        if not isinstance(updates, dict):
            raise ValueError("expected an object at " + prefix)
        for k, value in updates.items():
            label = prefix + k
            if k not in base:
                raise ValueError("unknown setting at " + label)
            old = base[k]
            if isinstance(old, dict):
                merge(old, value, label + ".")
            elif isinstance(old, bool) or isinstance(old, str):
                if type(old) != type(value) or value == "":
                    raise ValueError("invalid " + label)
                base[k] = value
            else:
                fractional = k.endswith("seconds") or k == "temperature"
                nonnegative = k in ("retry_limit", "temperature", "request_interval_seconds") or "preview" in k
                if (type(value) not in (int, float) or not math.isfinite(value)
                        or (not fractional and type(value) != int)
                        or value < 0 or (value == 0 and not nonnegative)):
                    raise ValueError("invalid " + label)
                base[k] = value
    merge(defaults, supplied)
    model = defaults["model"]
    if llm is not None:
        if not harness or llm not in LLM_PROFILES:
            raise ValueError("unknown harness LLM profile")
        model["provider"], model["model"] = LLM_PROFILES[llm]
    route = model["provider"], model["model"]
    if harness and route not in LLM_PROFILES.values():
        raise ValueError("unknown harness provider/model pair")
    if not harness and route != LLM_PROFILES["openrouter-coder-next"]:
        raise ValueError("expected OpenRouter qwen/qwen3-coder-next")
    if defaults["verification"]["comparison"] != "exact":
        raise ValueError("expected exact comparison")
    return defaults


NUMBER = r"(\d+(?:[.,]\d+)?)"
TIME = r"(milliseconds?|msecs?|ms|мс|миллисекунд\w*|seconds?|secs?|s|секунд\w*|сек|с)"
MEMORY = r"(gib|gb|mib|mb|kib|kb|bytes?|гиб|гб|миб|мб|киб|кб|байт\w*|мегабайт\w*)"


def limit(text, kind, default):
    if kind == "cpu":
        header, unit, suffix = r"(?:time limit|ограничение времени)", TIME, "CPU"
    else:
        header, unit, suffix = r"(?:memory limit|ограничение памяти)", MEMORY, "памяти"
    pattern = re.compile(header + r"\s*[:=]?\s*" + NUMBER + r"\s*" + unit + r"\b", re.I)
    archive = re.compile(NUMBER + r"\s*" + unit + r"\s+" + suffix + r"\b", re.I)
    matches = []
    for line in text.splitlines():
        plain = line.replace("**", "").replace("__", "")
        found = list(pattern.finditer(plain))
        if re.match(r"\s*Лимиты первого этапа\s*:", plain, re.I):
            found.extend(archive.finditer(plain))
        for match in found:
            raw, name = match.groups()
            n = Decimal(raw.replace(",", "."))
            key = name.lower()
            if kind == "cpu":
                value = float(n / (1000 if key.startswith(("m", "м")) else 1))
            else:
                power = 3 if key.startswith(("g", "г")) else 2 if key.startswith(("m", "м")) else int(key.startswith(("k", "к")))
                value = int(n * 1024**power)
            matches.append({"quote": line, "unit": name, "value": raw, "normalized": value})
    values = {m["normalized"] for m in matches}
    valid = len(values) == 1 and min(values) > 0
    return {"matches": matches, "effective": next(iter(values)) if valid else default,
            "source": "statement" if valid else "default", "unit": "seconds" if kind == "cpu" else "bytes",
            "warning": None if valid else f"Missing, invalid or conflicting {kind} limit; using fallback"}


@dataclass
class Task:
    problem_id: str
    submission_id: str
    statement: bytes
    sources: dict
    languages: dict
    limits: dict

    @classmethod
    def load(cls, args, settings):
        if args.problem:
            if any((args.statement, args.reference, args.submission)):
                raise ValueError("choose either --problem or three explicit files")
            statement = args.problem / "statement.md"
            paths = {}
            for role in ROLES:
                files = list(args.problem.glob(role + ".*"))
                if len(files) != 1:
                    raise ValueError("expected exactly one " + role + " file")
                paths[role] = files[0]
        else:
            if not all((args.statement, args.reference, args.submission)):
                raise ValueError("expected --statement, --submission and --reference")
            statement = args.statement
            paths = {role: getattr(args, role) for role in ROLES}
        languages = {role: path.suffix[1:] for role, path in paths.items()}
        if set(languages.values()) - {"py", "cpp"}:
            raise ValueError("expected .py or .cpp for each program")
        raw = statement.read_bytes()
        text = raw.decode("utf-8")
        sources = {role: p.read_bytes() for role, p in paths.items()}
        for source in sources.values():
            source.decode("utf-8")
        limits = {"cpu": limit(text, "cpu", settings["default_time_limit_seconds"]),
                  "memory": limit(text, "memory", settings["default_memory_limit_mib"] * 2**20)}
        return cls(args.problem_id or statement.resolve().parent.name,
                   args.submission_id or paths["submission"].stem, raw, sources, languages, limits)
