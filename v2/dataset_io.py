"""Manifest file loading and byte-preserving dataset JSONL publication."""

import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile

from .language import Language


INPUTS = ("statement", "submission", "reference")
TEXT_FIELDS = ("statement", "candidate_input", "hypothesis")
STREAM_FIELDS = ("reference_output", "submission_output")


@dataclass(frozen=True)
class ManifestEntry:
    statement: str | None
    submission: str | None
    reference: str | None
    submission_language: Language = Language.CPP
    reference_language: Language = Language.CPP
    problem_id: str | None = None
    target_id: str | None = None
    peers: dict | None = None
    comparison: str = "unknown"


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
    groups = {}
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
        group, target = entry.get("problem_id"), entry.get("target_id")
        rule = entry.get("comparison", "unknown")
        if rule not in ("unknown", "tokens", "exact"):
            raise ValueError(f"Unknown comparison at entry {index}")
        if group is not None or target is not None:
            if not all(isinstance(v, str) and v.strip() and len(v.encode()) <= 256 for v in (group, target)):
                raise ValueError("Grouped entries require both problem_id and target_id")
            if any(k not in files for k in INPUTS):
                raise ValueError("Grouped entries require statement, submission and reference")
            identity = (files["statement"].resolve(), files["reference"].resolve(), rule)
            common, members = groups.setdefault(group, (identity, {}))
            if common != identity or target in members:
                raise ValueError(f"Inconsistent group or repeated target in {group}")
            members[target] = files["submission"]
        file_entries.append((files, group, target, rule))

    for index, (files, group, target, rule) in enumerate(file_entries, 1):
        sources = {field: _read_source(files[field], index, field) if field in files else None
                   for field in INPUTS}
        peers = {}
        if group is not None:
            for name, member in groups[group][1].items():
                if name != target:
                    source = _read_source(member, index, "peer")
                    if source is None:
                        raise ValueError(f"Missing peer source for {name}")
                    peers[name] = {"source": source, "language": Language.from_path(member)}
        yield ManifestEntry(**sources, problem_id=group, target_id=target, peers=peers, comparison=rule,
                            submission_language=Language.from_path(files.get("submission", "")),
                            reference_language=Language.from_path(files.get("reference", "")))


def _encode_row(row):
    if set(row) not in ({*TEXT_FIELDS, *STREAM_FIELDS}, {*TEXT_FIELDS, *STREAM_FIELDS, "problem_id", "target_id"}):
        raise ValueError("Dataset rows must have exactly the five collector fields")
    result = {k: row[k] for k in ("problem_id", "target_id") if k in row}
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
