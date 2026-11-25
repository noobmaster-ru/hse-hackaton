"""Inspect the five-field collector file. Compare bytes and ASCII-whitespace tokens only."""

import argparse
import base64
import binascii
from collections import Counter
import hashlib
import json
from pathlib import Path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def stream_bytes(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, dict) and set(value) == {"encoding", "data"} and value["encoding"] == "base64":
        return base64.b64decode(value["data"], validate=True)
    raise ValueError("unknown stdout encoding")


def inspect(path):
    source_hash = hashlib.sha256()
    comparisons = Counter()
    missing = Counter()
    statements = set()
    candidates = set()
    byte_diffs = set()
    token_diffs = set()
    rows = []
    fields = {"statement", "candidate_stdin", "hypothesis", "reference_stdout", "submission_stdout"}
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            source_hash.update(raw)
            try:
                record = json.loads(raw)
                if not isinstance(record, dict) or set(record) != fields:
                    raise ValueError("unexpected collector fields")
                for field in ("statement", "candidate_stdin", "hypothesis"):
                    if record[field] is not None and not isinstance(record[field], str):
                        raise ValueError(f"unexpected type of {field}")
                ref = stream_bytes(record["reference_stdout"])
                sub = stream_bytes(record["submission_stdout"])
                statement = record["statement"]
                candidate = record["candidate_stdin"]
                task_id = None if statement is None else sha(statement.encode("utf-8"))
                stdin_id = None if candidate is None else sha(candidate.encode("utf-8"))
                if candidate is None and any(record[k] is not None for k in fields - {"statement", "candidate_stdin"}):
                    raise ValueError("observation without a candidate has associated data")
            except (ValueError, TypeError, binascii.Error) as error:
                raise ValueError(f"{path}, line {line}: {error}") from error
            for key in sorted(fields):
                if record[key] is None:
                    missing[key] += 1
            if task_id is not None:
                statements.add(task_id)
                if stdin_id is not None:
                    candidates.add((task_id, stdin_id))
            if candidate is None:
                category = "no_candidate"
            elif ref is None and sub is None:
                category = "both_streams_missing"
            elif ref is None:
                category = "reference_missing"
            elif sub is None:
                category = "submission_missing"
            elif ref == sub:
                category = "equal_bytes"
            elif ref.split() == sub.split():
                category = "whitespace_only"
            else:
                category = "different_tokens"
            if task_id is not None and category in {"different_tokens", "whitespace_only"}:
                byte_diffs.add(task_id)
                if category == "different_tokens":
                    token_diffs.add(task_id)
            comparisons[category] += 1
            rows.append({"line": line, "statement_sha256": task_id, "stdin_sha256": stdin_id,
                         "reference_sha256": None if ref is None else sha(ref),
                         "submission_sha256": None if sub is None else sha(sub),
                         "reference_bytes": None if ref is None else len(ref),
                         "submission_bytes": None if sub is None else len(sub), "comparison": category})
    return {"file_sha256": source_hash.hexdigest(), "rows": len(rows),
            "unique_statement_texts": len(statements), "unique_statement_and_candidate": len(candidates),
            "statement_texts_with_byte_differences": len(byte_diffs),
            "statement_texts_with_token_differences": len(token_diffs),
            "null_fields": {k: missing[k] for k in sorted(fields)}, "comparisons": dict(comparisons),
            "row_index": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(args.observations), ensure_ascii=False, indent=2))
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
