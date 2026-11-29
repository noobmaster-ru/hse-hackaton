"""Verify EN/RU contest statement fixtures. The original texts remain private."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def sha(data):
    return hashlib.sha256(data).hexdigest()


LABELS = {
    "Sample Input": "input", "Sample Output": "output",
    "Пример ввода": "input", "Пример вывода": "output",
}
SAMPLE_TITLE = re.compile(r"(?m)^(" + "|".join(LABELS) + r") ([0-9]+)\r?\n")


def sample_blocks(text):
    matches = list(SAMPLE_TITLE.finditer(text))
    blocks = []
    for index, heading in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        blocks.append((LABELS[heading[1]], int(heading[2]), text[heading.end():end]))
    if not blocks or len(blocks) % 2:
        raise ValueError("missing sample input or output")
    for position, (kind, number, _) in enumerate(blocks):
        if (kind, number) != (("output" if position % 2 else "input"), position // 2 + 1):
            raise ValueError("samples out of order")
    return blocks


def schema(text, input_header, output_header):
    body = text.split("\n" + input_header + "\n", 1)[1].split("\n" + output_header + "\n", 1)[0]
    parts = body.strip("\n").split("\n\n")
    if len(parts) != 2:
        raise ValueError("ambiguous input schema")
    return parts[1]


def audit(english, russian):
    source, translated = (doc.decode("utf-8") for doc in (english, russian))
    old, new = source.splitlines(), translated.splitlines()
    if len(old) != len(new):
        raise ValueError("line count differs")
    samples = sample_blocks(source)
    if sample_blocks(translated) != samples:
        raise ValueError("sample bytes differ")
    if schema(source, "Input", "Output") != schema(translated, "Входные данные", "Выходные данные"):
        raise ValueError("input layout differs")
    for i, (en, ru) in enumerate(zip(old, new), 1):
        if re.findall(r"[0-9]+", en) != re.findall(r"[0-9]+", ru):
            raise ValueError(f"numeric literals differ in line {i}")
        if (not en, en.startswith("- ")) != (not ru, ru.startswith("- ")):
            raise ValueError(f"paragraph or bullet structure differs in line {i}")
        formula = en.startswith("- ") and any(x in en for x in (r"\leq", "≤", "<"))
        if en.startswith("Time Limit:") or (formula and not en.startswith("- Find ")):
            if en != ru:
                raise ValueError(f"formula or limits differ in line {i}")
    return {
        "source_sha256": sha(english), "translation_sha256": sha(russian),
        "sample_pairs": len(samples) // 2, "sample_block_sha256": [
            {"kind": kind, "number": num, "sha256": sha(block.encode("utf-8"))}
            for kind, num, block in samples
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("translations", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    tasks = {}
    for path in sorted(args.translations.glob("*.txt")):
        original = args.dataset / "tasks" / path.stem / "statement.txt"
        tasks[path.stem] = audit(original.read_bytes(), path.read_bytes())
    if not tasks:
        raise ValueError("no statements found")
    data = {
        "source_language": "en", "translation_language": "ru", "translation_api_calls": 0,
        "method": "Russian prose translated from supplied English statements; sample blocks, input layouts, line-aligned numeric literals, formula-only constraints, and resource limits checked.",
        "sample_bytes_definition": "Payload between adjacent sample headings or EOF, including original trailing blank lines.",
        "tasks": tasks,
    }
    args.output.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
