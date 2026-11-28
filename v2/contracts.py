"""Strict text-response contracts. All limits here also bound retained histories."""

import json
import math
import re

from .provider import ResponseError


def object_only(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ResponseError("Duplicate JSON object key")
    return dict(pairs)


def exact(obj, *keys):
    if not isinstance(obj, dict) or set(obj) != set(keys):
        raise ResponseError("Expected exactly the fields " + ", ".join(keys))


def string(value, name, *, empty=False, max_bytes=65536):
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ResponseError(f"{name} must be a string" + ("" if empty else " with content"))
    try:
        length = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise ResponseError(f"{name} contains an unpaired Unicode surrogate") from None
    if length > max_bytes:
        raise ResponseError(f"{name} exceeded the byte limit")


def strings(values, name, low, high):
    if not isinstance(values, list) or not low <= len(values) <= high:
        raise ResponseError(f"{name} must be an array with {low} to {high} entries")
    for value in values:
        string(value, name, max_bytes=4096)


def citation(value, statement):
    string(value, "clause", max_bytes=4096)
    if value not in statement:
        raise ResponseError("A clause must be an exact contiguous quotation of the statement")


# Compare a returned limit only when the quote identifies a single quantity of that kind.
# An unfamiliar language, a descriptive passage or an ambiguous range keeps its model citation.
_TIME_UNITS = {
    1: r"s|sec(?:ond)?s?|с|сек|секунд(?:а|ы|у)?",
    .001: r"ms|msec|milliseconds?|мс|мсек|миллисекунд(?:а|ы|у)?",
}
_MEMORY_UNITS = {
    1 / 1024: r"ki?b|kbytes?|kilobytes?|kibibytes?|к(?:и)?б|кбайт(?:а|ов)?|килобайт(?:а|ов)?|кибибайт(?:а|ов)?",
    1: r"mi?b|mbytes?|megabytes?|mebibytes?|м(?:и)?б|мбайт(?:а|ов)?|мегабайт(?:а|ов)?|мебибайт(?:а|ов)?",
    1024: r"gi?b|gbytes?|gigabytes?|gibibytes?|г(?:и)?б|гбайт(?:а|ов)?|гигабайт(?:а|ов)?|гибибайт(?:а|ов)?",
}
_LIMIT_MARKERS = {
    "time_seconds": r"(?:time\s*limit|лимит\s+времени|ограничение\s+(?:по\s+)?времени)",
    "memory_mib": r"(?:memory\s*limit|лимит\s+памяти|ограничение\s+(?:по\s+)?памяти)",
}
_NUMBER = r"(?<![\w.,/+-])(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d+)?"


def statement_limits(statement, spec=None):
    """Read labeled contest limits without a model call. Keep verified model citations for other formats."""
    limits = {}
    for key, clause, units in (("time_seconds", "time_clause", _TIME_UNITS),
                               ("memory_mib", "memory_clause", _MEMORY_UNITS)):
        if spec and spec.get(key) is not None:
            limits.update({key: spec[key], clause: spec[clause]})
            continue
        matches = []
        for scale, names in units.items():
            pattern = rf"{_LIMIT_MARKERS[key]}(?:\s+per\s+test)?\s*[:=]?\s*({_NUMBER})\s*(?:{names})(?!\w)"
            for match in re.finditer(pattern, statement, re.I):
                number = "".join(match[1].split())
                if re.fullmatch(r"[1-9]\d*,\d{3}", number):
                    continue
                value = float(number.replace(",", ".")) * scale
                if 0 < value <= 2**40:
                    matches.append((value, match[0]))
        if len({value for value, _ in matches}) == 1:
            limits[key], limits[clause] = matches[0]
    return limits


def verify_quoted_limit(key, value, quote):
    units = _TIME_UNITS if key == "time_seconds" else _MEMORY_UNITS
    matches = []
    for scale, names in units.items():
        for match in re.finditer(rf"({_NUMBER})\s*(?:{names})(?!\w)", quote, re.I):
            number = "".join(match[1].split())
            # A comma with three trailing digits can denote a decimal or a thousands group.
            if re.fullmatch(r"[1-9]\d*,\d{3}", number):
                return
            matches.append((match, float(number.replace(",", ".")) * scale))
    if len(matches) != 1:
        return
    match, parsed = matches[0]
    before, after = quote[:match.start()], quote[match.end():]
    bare_quantity = not before.strip(" \t\r\n:(") and not after.strip(" \t\r\n.;)")
    marker = re.search(_LIMIT_MARKERS[key], before, re.I)
    if not bare_quantity and not marker:
        return
    if marker:
        # A previous number or range/arithmetic expression makes the association uncertain.
        intervening = before[marker.end():]
        if re.search(r"[\d/+\-]|[–—]", intervening):
            return
    if not math.isclose(value, parsed, rel_tol=1e-10, abs_tol=1e-12):
        raise ResponseError(f"{key} disagrees with the numeric limit in its quoted clause")


def check_extract(obj, statement):
    exact(obj, "rules", "time_seconds", "time_clause", "memory_mib", "memory_clause")
    strings(obj["rules"], "rules", 0, 160)
    for key, evidence in (("time_seconds", "time_clause"), ("memory_mib", "memory_clause")):
        value, quote = obj[key], obj[evidence]
        if value is None and quote is None:
            continue
        if type(value) not in (float, int) or not 0 < value <= 2**40 or not math.isfinite(value):
            raise ResponseError(f"{key} must be a finite positive number or null")
        citation(quote, statement)
        verify_quoted_limit(key, value, quote)


def check_extract_output(obj, statement):
    if not isinstance(obj, dict) or obj.get("form") not in ("single_integer", "custom"):
        raise ResponseError("Output form must be single_integer or custom")
    check_extract({key: value for key, value in obj.items() if key != "form"}, statement)


def check_build(obj, statement):
    exact(obj, "code")
    string(obj["code"], "code", max_bytes=131072)


MAX_REVIEW_FINDINGS = 8


def check_review(obj, statement):
    exact(obj, "findings")
    strings(obj["findings"], "findings", 0, MAX_REVIEW_FINDINGS)


def check_generate(obj, statement):
    exact(obj, "input", "hypothesis")
    if obj["input"] is None and obj["hypothesis"] is None:
        return
    if obj["input"] is not None:
        string(obj["input"], "input", empty=True)
    check_hypothesis(obj["hypothesis"])


MAX_HYPOTHESIS_CHARS = 400


def check_hypothesis(hypothesis):
    string(hypothesis, "hypothesis", max_bytes=4 * MAX_HYPOTHESIS_CHARS)
    if len(hypothesis) > MAX_HYPOTHESIS_CHARS or any(c in hypothesis for c in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029") or not re.search("[A-Za-z]", hypothesis):
        raise ResponseError(f"hypothesis must be a single line of at most {MAX_HYPOTHESIS_CHARS} characters")


def check_boundary(obj, statement):
    exact(obj, "candidates")
    batch = obj["candidates"]
    if not isinstance(batch, list) or len(batch) > 3:
        raise ResponseError("Expected up to three candidates")
    for candidate in batch:
        check_generate(candidate, statement)
        if candidate["hypothesis"] is None:
            raise ResponseError("Boundary abstains with an empty array")


PROFILE_LIMITS = {
    "problem_tags": (8, 80), "algorithm_tags": (8, 80), "data_structure_tags": (8, 80),
    "input_structure_tags": (8, 80), "code_signals": (8, 240), "search_queries": (5, 200),
}


def check_knowledge_profile(obj, statement):
    exact(obj, *PROFILE_LIMITS)
    for key, (count, chars) in PROFILE_LIMITS.items():
        values = obj[key]
        if not isinstance(values, list) or len(values) > count:
            raise ResponseError(f"{key} must have up to {count} entries")
        for value in values:
            string(value, key, max_bytes=4 * chars)
            if len(value) > chars or not value.isprintable():
                raise ResponseError(f"{key} must contain short single-line strings")


def check_knowledge_candidates(obj, statement):
    exact(obj, "candidates")
    batch = obj["candidates"]
    if not isinstance(batch, list) or len(batch) > 3:
        raise ResponseError("Expected up to three Knowledge candidates")
    seen = set()
    for item in batch:
        exact(item, "input", "hypothesis", "pattern_id", "recipe_id")
        if item["input"] is not None:
            string(item["input"], "input", empty=True)
        check_hypothesis(item["hypothesis"])
        string(item["pattern_id"], "pattern_id", max_bytes=256)
        if item["recipe_id"] is not None:
            string(item["recipe_id"], "recipe_id", max_bytes=256)
        if item["input"] in seen:
            raise ResponseError("Repeated Knowledge input within batch")
        seen.add(item["input"])


def check_compiler(obj, statement):
    exact(obj, "input", "hypothesis", "diagnostic_id")
    if all(value is None for value in obj.values()):
        return
    if obj["input"] is not None:
        string(obj["input"], "input", empty=True)
    check_hypothesis(obj["hypothesis"])
    string(obj["diagnostic_id"], "diagnostic_id")


SERIES_FIELDS = ("case_count", "seed", "selected_candidate_id")


def check_series_parameters(obj):
    if not isinstance(obj, dict):
        raise ResponseError("Expected generator object")
    if obj.get("selected_candidate_id") is not None:
        string(obj["selected_candidate_id"], "selected_candidate_id", max_bytes=128)
        if any(v is not None for k, v in obj.items() if k != "selected_candidate_id"):
            raise ResponseError("Select a saved candidate without supplying new generation fields")
    for key in ("case_count", "seed"):
        value = obj.get(key)
        if value is None:
            continue
        if type(value) is not int or abs(value) > 2**53 or obj.get("generator_code") is None:
            raise ResponseError("Invalid series parameter " + key)
        if key == "case_count" and value < 1:
            raise ResponseError("Expected a positive case count")


def check_stress(obj, statement):
    check_series_parameters(obj)
    exact({k: v for k, v in obj.items() if k not in SERIES_FIELDS}, "generator_code", "hypothesis", "target")
    if all(value is None for value in obj.values()) or obj.get("selected_candidate_id") is not None:
        return
    check_hypothesis(obj["hypothesis"])
    if obj["generator_code"] is None and obj["target"] in (None, "answer", "time_complexity"):
        return
    string(obj["generator_code"], "generator_code", max_bytes=16384)
    if obj["target"] not in ("answer", "time_complexity"):
        raise ResponseError("Unknown stress target")


def check_differential(obj, statement):
    check_series_parameters(obj)
    exact({k: v for k, v in obj.items() if k not in SERIES_FIELDS}, "input", "generator_code", "peer_id", "hypothesis")
    if all(value is None for value in obj.values()) or obj.get("selected_candidate_id") is not None:
        return
    if obj["input"] is not None and obj["generator_code"] is not None:
        raise ResponseError("Choose one input or input generator")
    if obj["generator_code"] is not None:
        string(obj["generator_code"], "generator_code", max_bytes=16384)
    elif obj["input"] is not None:
        string(obj["input"], "input", empty=True)
    if obj["peer_id"] is not None:
        string(obj["peer_id"], "peer_id", max_bytes=256)
    check_hypothesis(obj["hypothesis"])


def check_judge(obj, statement):
    exact(obj, "selected_candidate_id")
    string(obj["selected_candidate_id"], "selected_candidate_id")


def check_feedback(obj, statement):
    exact(obj, "comment")
    string(obj["comment"], "comment", max_bytes=1600)
    if len(obj["comment"]) > 400:
        raise ResponseError("Round comment exceeds 400 characters")
    if not obj["comment"].rstrip().endswith("?"):
        raise ResponseError("Round comment must end with a complete question")


def reject_constant(token):
    raise ResponseError(f"Invalid JSON constant: {token}")


_DECODER = json.JSONDecoder(object_pairs_hook=object_only, parse_constant=reject_constant)
_CLOSERS = {"{": "}", "[": "]"}


def container_spans(text):
    """Find outer containers without treating braces inside JSON strings as delimiters."""
    closing = []
    quoted = escaped = False
    for index, character in enumerate(text):
        if not closing:
            if character in _CLOSERS:
                start = index
                closing.append(_CLOSERS[character])
        elif quoted:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                quoted = False
        elif character == '"':
            quoted = True
        elif character in _CLOSERS:
            closing.append(_CLOSERS[character])
        elif character in ("}", "]"):
            if character != closing.pop():
                raise ResponseError("Mismatched JSON delimiters")
            if not closing:
                yield start, index + 1
    if closing:
        raise ResponseError("Incomplete JSON object or array")


def response_object(text):
    """Return one decoded object and its original JSON text."""
    text = text.strip(" \t\r\n")
    try:
        try:
            obj = _DECODER.decode(text)
            source = text
        except json.JSONDecodeError:
            source = None
            for start, end in container_spans(text):
                fragment = text[start:end]
                try:
                    candidate = _DECODER.decode(fragment)
                except json.JSONDecodeError as error:
                    # Square-bracket notes and brace placeholders can occur in prose.
                    # A quoted first object key indicates a malformed response instead.
                    if fragment[0] == "{" and fragment[1:].lstrip().startswith('"'):
                        raise ResponseError(f"Invalid JSON object: {error.msg}") from None
                    continue
                if source is not None:
                    raise ResponseError("Expected one JSON object; found multiple JSON containers")
                obj, source = candidate, fragment
            if source is None:
                raise ResponseError("Expected one complete JSON object")
    except (ValueError, RecursionError):
        raise ResponseError("Expected one complete JSON object") from None
    if not isinstance(obj, dict):
        raise ResponseError("Expected a JSON object at the top level")
    return obj, source


def parse_response(text, operation, statement):
    checks = {"extract": check_extract, "extract_output": check_extract_output,
              "build": check_build, "review": check_review, "review_input": check_review,
              "differential": check_differential, "generate": check_generate, "boundary": check_boundary,
              "compiler_guided": check_compiler, "stress": check_stress, "judge": check_judge,
              "round_feedback": check_feedback, "knowledge_profile": check_knowledge_profile,
              "knowledge_guided": check_knowledge_candidates}
    obj, source = response_object(text)
    checks[operation](obj, statement)
    return obj, source


def parse(text, operation, statement):
    return parse_response(text, operation, statement)[0]
