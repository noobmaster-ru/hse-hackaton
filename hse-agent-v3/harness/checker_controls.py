"""Reliable, bounded controls derived only from the current public statement."""
from pathlib import Path
import re

from .execution import usable


# The opening and closing fences are outside the captures. Preserve blank rows
# and the trailing newline inside the example, including CRLF.
HEADING = r"^[ \t]*(?:#{1,6}[ \t]+)?(?:\*\*)?"
END_HEADING = r"(?:\*\*)?[ \t]*:?[ \t]*\r?\n(?:[ \t]*\r?\n)*"
FENCE = r"^[ \t]*```(?:text|plaintext)?[ \t]*\r?\n"
END_FENCE = r"^[ \t]*```[ \t]*(?:\r?\n|$)"
PAIR = re.compile(HEADING + r"(?:input|ввод|входные данные)" + END_HEADING + FENCE +
                  r"(?P<stdin>.*?)" + END_FENCE + r"(?:[ \t]*\r?\n)*" +
                  HEADING + r"(?:output|вывод|выходные данные)" + END_HEADING + FENCE +
                  r"(?P<stdout>.*?)" + END_FENCE, re.M | re.S | re.I)
EXAMPLES = re.compile(r"^#{1,6}[ \t]+(?:примеры?|examples?|samples?)(?:[ \t]+\d+)?[ \t]*\r?$", re.M | re.I)
MAX_CONTROLS = 3
MAX_CONTROL_BYTES = 16_384


def official_examples(statement):
    marker = EXAMPLES.search(statement)
    if not marker:
        return []
    examples = []
    for match in PAIR.finditer(statement, marker.end()):
        stdin, stdout = match.group("stdin", "stdout")
        if "```" in stdin or "```" in stdout or len((stdin + stdout).encode()) > MAX_CONTROL_BYTES:
            continue
        examples.append((stdin, stdout))
        if len(examples) == MAX_CONTROLS:
            break
    return examples


def checker_controls(engine, helper, directory, record):
    statement = engine.task.statement.decode()
    examples = official_examples(statement)
    checks = record["controls"] = []
    record.update(official_example_count=len(examples), negative_control="unknown")

    def expect(label, entry, args, expected):
        result = {"control": label, "entry": entry, "expected": expected}
        checks.append(result)
        try:
            result["actual"] = helper(entry, *args)
        except ValueError as exc:
            result["error"] = str(exc)
            raise
        if result["actual"] != expected:
            raise ValueError(f"Checker failed {label}: {entry} returned {result['actual']!r}, expected {expected!r}")

    for index, (stdin, stdout) in enumerate(examples, 1):
        path = Path(directory) / f"example-{index}"
        data = stdin.encode()
        engine.files.bytes(path / "input.in", data)
        engine.files.bytes(path / "official.out", stdout.encode())
        expect(f"official example {index} input", "validate_input", (stdin,), True)
        expect(f"official example {index} output", "compare_outputs", (stdin, stdout, stdout), "match")
        reference = engine._run(engine._search_box(None), None, data, path / "reference", "checker_control")
        if reference.status == "success" and usable(reference) and len(reference.stdout) <= MAX_CONTROL_BYTES:
            try:
                actual = reference.stdout.decode()
            except UnicodeDecodeError:
                actual = None
            if actual is not None and actual != stdout:
                expect(f"example {index} reference self-comparison", "compare_outputs", (stdin, actual, actual), "match")
                expect(f"example {index} official alternative", "compare_outputs", (stdin, actual, stdout), "match")
        else:
            checks.append({"control": f"example {index} reference", "status": "unknown",
                           "reference_status": reference.status})

    # Only infer a negative when the input specification explicitly requires
    # a number on the first row. A successful reference run supplies no such proof.
    section = re.search(r"^#{1,6}[ \t]+(?:формат ввода|input format)[ \t]*\r?\n\s*([^\n]+)",
                        statement, re.I | re.M)
    if section and re.match(r"(?:в первой строке[^.!?\n]{0,80}содержится (?:одно |целое )?число|"
                            r"первая строка содержит (?:одно |целое )?число|"
                            r"the first line contains (?:a |an |one |the )?(?:single )?(?:integer|number))\b",
                            section[1], re.I):
        record["negative_control"] = "empty stdin lacks the required number on the first row"
        expect(record["negative_control"], "validate_input", ("",), False)
