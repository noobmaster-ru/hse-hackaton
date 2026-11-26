"""Trusted statement-derived controls and byte-level policy for structural validators."""

import re


CHECKS_VERSION = "public-samples-ascii-integer-v2"
INTEGER_PATTERN = "[+-]?[0-9]+"

# Apply only when the statement describes the whole input, including its separators.
# A numeric example or one numeric field cannot establish the type of other fields.
_ALL_INTEGERS = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?(?:All (?:values in (?:the )?input|input values) are integers)\.[ \t]*$",
    re.I | re.M | re.ASCII,
)
_FORMAT_INTRO = re.compile(
    r"(?:The )?input is given from Standard Input in the following format:[ \t]*\n+", re.I | re.ASCII
)
_FIELD = re.compile(r"[A-Za-z](?:_(?:[A-Za-z0-9]+|\{[A-Za-z0-9+-]+\}))?|\.{1,3}|:|\\(?:l|v)dots")
_NUMERIC_DESCRIPTION = re.compile(
    r"(?:The )?input consists (?:only |entirely )?of (?:[1-9][0-9]*|one|two|three|four|five|six|"
    r"seven|eight|nine|ten|several) (?:whitespace|space)-separated (?:decimal )?integers?\.",
    re.I | re.ASCII,
)
_NONSTANDARD_GRAMMAR = re.compile(
    r"unicode|utf[- ]?[0-9]|non[- ]?breaking|full[- ]?width|non[- ]?ascii|hexadecimal|"
    r"base[- ](?:[2-9]|[1-9][0-9]+)\b|comma[- ]separated|U\+[0-9a-f]{4,8}\b|octal|radix|"
    r"roman numerals?|indic digits?|digits?\s+(?:of|from|in)\s+(?:the\s+)?[a-z]+\s+(?:script|alphabet)|"
    r"thin space|narrow space|separator|delimiter|separates? the fields|separate (?:the )?(?:fields|tokens)|"
    r"encoded (?:in|as|using)|number notation",
    re.I | re.ASCII,
)


def integer_input_policy(statement):
    """Recognize a conservative subset of explicitly integer-only, tokenized input layouts."""
    statement = statement.replace("\r\n", "\n")
    if _NONSTANDARD_GRAMMAR.search(statement):
        return False
    parts = re.split(r"^Input[ \t]*\n", statement, flags=re.M)
    if len(parts) != 2:
        return False
    body = re.split(r"^Output[ \t]*\n", parts[1], maxsplit=1, flags=re.M)[0].strip(" \t\n\r\v\f")
    if _NUMERIC_DESCRIPTION.fullmatch(body):
        return True
    constraints = re.split(r"^Constraints[ \t]*\n", parts[0], flags=re.M)
    layout = _FORMAT_INTRO.match(body)
    if len(constraints) != 2 or not _ALL_INTEGERS.search(constraints[1]) or not layout:
        return False
    template = body[layout.end():]
    if not template.isascii():
        return False
    for row in template.splitlines():
        fields = row.split()
        if len(fields) > 1 and ":" in fields:
            return False
        if any(not _FIELD.fullmatch(token) for token in fields):
            return False
    return bool(template.strip())


_INTEGER_BYTES = re.compile(INTEGER_PATTERN.encode("ascii"))


def integer_sample_conflict(samples):
    for number, (stdin, _) in enumerate(samples, 1):
        if any(not _INTEGER_BYTES.fullmatch(token) for token in stdin.split()):
            return number
    return None


# Only a direct output instruction for multiple fields justifies dropping the
# single-integer controls on a reviewer's objection. Range/semantic findings
# cannot change the grammar. Unrecognized prose keeps the original gates.
_MULTIPLE_FIELDS = re.compile(
    r"\b(?:print|write|output)\s+(?:either\s+)?(?:exactly\s+)?"
    r"(?:(?:two|three|four|five|six|seven|eight|nine|ten|[2-9]|[1-9][0-9]+|[A-Z])\s+"
    r"(?:(?:space-separated|decimal|signed|unsigned)\s+)*(?:integers|tokens|strings|lines)|"
    r"an? (?:ordered )?pair of integers)"
    r"(?=\s*(?:[.,:;!]|$|(?:or|separated|on|per|representing)\b))", re.I | re.ASCII)


def alternative_output_clause(statement):
    parts = re.split(r"^Output[ \t]*\r?\n", statement, maxsplit=1, flags=re.M)
    if len(parts) != 2:
        return None
    body = re.split(r"^(?:Sample (?:Input|Output)|Examples?|Notes?)\b", parts[1], maxsplit=1,
                    flags=re.M | re.I)[0]
    for line in body.splitlines():
        if _MULTIPLE_FIELDS.search(line):
            return line
    return None


# Kept in the artifact so cached and standalone validators apply the same policy to
# untouched candidate bytes. The generated function still enforces shape and ranges.
INTEGER_INPUT_GUARD = f'''

import re as _v2_lexical_re
_v2_integer = _v2_lexical_re.compile(rb"{INTEGER_PATTERN}")
_v2_validate_fields = validate_input

def validate_input(stdin: bytes):
    for token in stdin.split():
        if _v2_integer.fullmatch(token) is None:
            return "Expected ASCII decimal integers separated by C-locale whitespace."
    return _v2_validate_fields(stdin)
'''


_SAMPLE_HEADER = re.compile(
    r"^(?:#{1,6} )?Sample (Input|Output) ([1-9][0-9]*)[ \t]*\r?\n", re.M | re.ASCII)
_FENCE_OPEN = re.compile(r"```(?:text|plaintext)?[ \t]*\r?\n")
_FENCE_CLOSE = re.compile(r"^```[ \t]*(?:\r?\n|\Z)", re.M)


def fenced_samples(statement):
    """Read only complete, explicitly fenced and numbered pairs from general statement text."""
    headers = list(_SAMPLE_HEADER.finditer(statement))
    if not headers or len(headers) % 2:
        return ()
    streams = []
    for index, header in enumerate(headers):
        expected = ("Input" if index % 2 == 0 else "Output", str(index // 2 + 1))
        if header.groups() != expected:
            return ()
        opening = _FENCE_OPEN.match(statement, header.end())
        if not opening:
            return ()
        end = headers[index + 1].start() if index + 1 < len(headers) else len(statement)
        closing = _FENCE_CLOSE.search(statement, opening.end(), end)
        if not closing:
            return ()
        streams.append(statement[opening.end():closing.start()].encode("utf-8"))
    return tuple(zip(streams[::2], streams[1::2]))


def execution_cases(kind, samples, scalar):
    for number, (stdin, stdout) in enumerate(samples, 1):
        yield "official_sample", number, stdin, stdout if kind == "output" else None, True
    if scalar:
        stdin = samples[0][0] if samples else b""
        controls = ((b"0\n", True), (b"-2\n", True), (b"\t+007\r\n", True),
                    (b"", False), (b"1 2\n", False), (b"1_0\n", False),
                    ("\u00a01\n".encode(), False), ("\u0661\n".encode(), False))
        for number, (stdout, expected) in enumerate(controls, 1):
            yield "single_integer_grammar", number, stdin, stdout, expected
    elif not samples:
        # Input must handle malformed data without crashing. For output the caller
        # probes the callable's ABI separately rather than assuming empty input is legal.
        if kind == "input":
            yield "input_abi", 1, b"", None, None
        else:
            yield "output_abi", 1, b"", b"", True


OUTPUT_ABI_PROBE = '''

from inspect import signature as _v2_signature
_v2_signature(validate).bind(b"", b"")

def validate(stdin, stdout):
    return None
'''
