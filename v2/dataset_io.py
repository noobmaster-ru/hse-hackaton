"""Manifest file loading and byte-preserving dataset JSONL publication."""

import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile


INPUTS = ("statement", "submission", "reference")
TEXT_FIELDS = ("statement", "candidate_stdin", "hypothesis")
STREAM_FIELDS = ("reference_stdout", "submission_stdout")


@dataclass(frozen=True)
class ManifestEntry:
    statement: str | None
    submission: str | None
    reference: str | None


def _guard_output(source, output):
    if source.resolve() == output.resolve():
        raise ValueError(f"Output aliases an input file: {source}")
    try:
        same = source.samefile(output)
    except FileNotFoundError:
        return
    if same:
        raise ValueError(f"Output aliases an input file: {source}")


def _read_source(path, index, field):
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Cannot read manifest entry {index} {field} at {path}: {exc}") from exc


def load_manifest(path, output):
    """Check all declared paths before yielding entries; load source bytes per entry."""
    path, output = Path(path), Path(output)
    _guard_output(path, output)
    entries = json.loads(path.read_bytes().decode("utf-8-sig"))
    if not isinstance(entries, list):
        raise ValueError("Expected a JSON array of manifest entries")

    file_entries = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ValueError(f"Expected an object at manifest entry {index}")
        files = {}
        for field in INPUTS:
            value = entry.get(field)
            if value is None:
                continue
            if not isinstance(value, str) or not value or "\x00" in value:
                raise ValueError(f"Expected a file path or null at manifest entry {index} {field}")
            files[field] = path.parent / value
            _guard_output(files[field], output)
        file_entries.append(files)

    for index, files in enumerate(file_entries, 1):
        yield ManifestEntry(**{
            field: _read_source(files[field], index, field) if field in files else None
            for field in INPUTS
        })


def _encode_row(row):
    if set(row) != {*TEXT_FIELDS, *STREAM_FIELDS}:
        raise ValueError("Dataset rows must have exactly the five collector fields")
    result = {}
    for field in TEXT_FIELDS:
        value = row[field]
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Expected text or null for {field}")
        result[field] = value
    for field in STREAM_FIELDS:
        value = row[field]
        if value is None:
            result[field] = None
        elif isinstance(value, bytes):
            try:
                result[field] = value.decode("utf-8")
            except UnicodeDecodeError:
                result[field] = {"encoding": "base64", "data": base64.b64encode(value).decode("ascii")}
        else:
            raise ValueError(f"Expected captured bytes or null for {field}")
    return result


def write_jsonl(output, rows):
    """Publish all ordered rows atomically, including the empty collection."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            for row in rows:
                line = json.dumps(_encode_row(row), ensure_ascii=False, separators=(",", ":"))
                stream.write(line.encode("utf-8") + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
