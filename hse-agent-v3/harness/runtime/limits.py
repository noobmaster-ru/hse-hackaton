import math
import re
from decimal import Decimal


NUMBER = r"([+-]?\d+(?:[.,]\d+)?)"
TIME = r"(milliseconds?|msecs?|ms|мс|миллисекунд\w*|seconds?|secs?|s|секунд\w*|сек|с)"
MEMORY = r"(gib|gb|mib|mb|kib|kb|bytes?|гиб|гб|миб|мб|киб|кб|байт\w*|мегабайт\w*)"


def limit(text, kind):
    """Parse labelled English/Russian limits, including a single combined metadata line."""
    if kind == "cpu":
        header, unit, suffix = r"(?:time limit|ограничение времени)", TIME, "CPU"
    elif kind == "memory":
        header, unit, suffix = r"(?:memory limit|ограничение памяти)", MEMORY, r"(?:memory|памяти)"
    else:
        raise ValueError(f"Unknown limit kind: {kind}")
    pattern = re.compile(header + r"\s*[:=]?\s*" + NUMBER + r"\s*" + unit + r"\b", re.I)
    combined = re.compile(NUMBER + r"\s*" + unit + r"\s+" + suffix + r"\b", re.I)
    matches = []
    for line in text.splitlines():
        plain = line.replace("**", "").replace("__", "")
        found = list(pattern.finditer(plain))
        if re.match(r"\s*(?:лимиты|limits)\b[^:]*:", plain, re.I):
            found.extend(combined.finditer(plain))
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
    if len(values) != 1 or not all(value > 0 and math.isfinite(value) for value in values):
        raise ValueError(f"Missing, invalid or conflicting {kind} limit in statement metadata")
    return {"matches": matches, "effective": values.pop(), "source": "statement",
            "unit": "seconds" if kind == "cpu" else "bytes"}
