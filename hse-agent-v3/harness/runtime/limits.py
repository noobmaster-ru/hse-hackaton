import re
from decimal import Decimal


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
