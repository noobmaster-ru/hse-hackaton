"""Discover one reference and a set of submissions without modifying the archive."""
from dataclasses import dataclass
from hashlib import sha256
import re

from harness.runtime.limits import limit
from harness.runtime.trace import DatasetID, environment_secrets, sanitize


def read_text_bytes(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular task file: {path.name}")
    raw = path.read_bytes()
    raw.decode("utf-8")
    if any(value.encode() in raw for value in environment_secrets()):
        raise ValueError(f"Credential in task file {path.name}")
    return raw


@dataclass(frozen=True)
class Program:
    source: bytes
    language: str

    def identity(self):
        return {"language": self.language, "sha256": sha256(self.source).hexdigest()}

    @classmethod
    def load(cls, path):
        language = path.suffix[1:]
        if language not in ("cpp", "py"):
            raise ValueError(f"Unsupported language: {path.name}")
        return cls(read_text_bytes(path), language)


@dataclass
class TaskSet:
    problem_id: str
    statement: bytes
    reference: Program
    submissions: dict
    limits: dict

    @classmethod
    def load(cls, directory, config, selected=None):
        pid = DatasetID(directory.name)
        if directory.is_symlink() or not re.fullmatch(r"[A-Za-z0-9_-]+", pid) or sanitize(pid, environment_secrets()) != pid:
            raise ValueError("Expected an alphanumeric problem directory")
        raw = read_text_bytes(directory / "statement.md")
        references = list(directory.glob(f"{pid}-correct.*"))
        if len(references) != 1:
            raise ValueError(f"{pid}: expected one {pid}-correct source")
        wanted = set(selected) if selected is not None else None
        variants = {}
        for p in sorted(directory.glob(f"{pid}-*")):
            if p == references[0]:
                continue
            if wanted is not None and p.stem not in wanted:
                continue
            if not re.fullmatch(re.escape(pid) + r"-[A-Za-z0-9_-]+", p.stem) or p.stem in variants:
                raise ValueError(f"Ambiguous submission name {p.name}")
            if sanitize(p.stem, environment_secrets()) != p.stem:
                raise ValueError("Credential in submission ID")
            variants[DatasetID(p.stem)] = Program.load(p)
        if wanted is not None and wanted != set(variants):
            raise ValueError(f"Unknown submissions in task {pid}: {sorted(wanted - set(variants))}")
        if not variants:
            raise ValueError(f"No submissions for {pid}")
        text = raw.decode()
        limits = {kind: limit(text, kind) for kind in ("cpu", "memory")}
        return cls(pid, raw, Program.load(references[0]), variants, limits)

    def identity(self):
        return {"problem_id": self.problem_id, "limits": self.limits, "solutions": list(self.submissions),
                "statement_sha256": sha256(self.statement).hexdigest(), "reference": self.reference.identity(),
                "submissions": {sid: program.identity() for sid, program in self.submissions.items()}}

    def save(self, files):
        files.bytes("input/statement.md", self.statement)
        for key, program in {"reference": self.reference, **self.submissions}.items():
            files.bytes(f"input/{key}.{program.language}", program.source)
        files.json("task.json", self.identity())
