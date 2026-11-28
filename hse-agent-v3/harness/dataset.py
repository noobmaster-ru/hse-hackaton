"""Discover one reference and a set of submissions without modifying the archive."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

from harness.runtime.limits import limit
from harness.runtime.trace import environment_secrets


# Select a reviewed checker by the exact problem text. Submission IDs and
# source hashes play no role in choosing a contract or generating a case.
KNOWN_STATEMENTS = {
    "a29657f6dacb5d3a33e0d3cdc45bf3ebd2ea1e4c17375d4288c34a0f0afc50cb": "1",
    "0b6786afc24eba52caaf4cb1970e7133ef9731e1a25ed6a134c376ea7669a72a": "2",
    # Revised Euclid statement. Only the CPU limit changed (2 s to 1.5 s);
    # execution limits are still parsed from the actual file on every load.
    "6f6b2f52695c2370d57d246b758b021dba0c8c84470162d82405b9933c5401f8": "2",
    "fc74c187321bb4ebe91324e5f650bf33ccdbec73249db4f8e274c69e5d916396": "3",
    "4516173f6115730d9943110547894b76ed39b67169a07d46e36704842a328f11": "4",
    "1d4ea6ac4bd0dd10ae12e80413e56e6a79421ff725bb7316502305412915e81c": "5",
    "839bacea006efc303b4ebca9d9c09fa57e57d9182bd83e59a9a0c4894fdb5142": "6",
    "407c28e1120bdf51209fc2ed821aa1c3a0a5f3458999b40de63bb82b40133cfb": "7",
    "5945485e9df3258d5c97aef9327a3e80060e313297b5d578c28e34a42d198296": "8",
    "23b1a75f01a5f5d825094d316bcd6d153cf7d2675167880ecc35a391520c9eb7": "9",
    "92b77944172a90c6df1f66d722d87701148ce5be2aa2547ba0c1c0837d3eb317": "10",
}


def read_text_bytes(path):
    raw = path.read_bytes()
    raw.decode("utf-8")
    if any(value.encode() in raw for value in environment_secrets()):
        raise ValueError(f"Credential in task file {path.name}")
    return raw


@dataclass(frozen=True)
class Program:
    source: bytes
    language: str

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
        pid = directory.name
        if not re.fullmatch(r"[A-Za-z0-9_-]+", pid):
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
            if not re.fullmatch(re.escape(pid) + r"-[0-9]+", p.stem) or p.stem in variants:
                raise ValueError(f"Ambiguous submission name {p.name}")
            variants[p.stem] = Program.load(p)
        if wanted is not None and wanted != set(variants):
            raise ValueError(f"Unknown submissions in task {pid}: {sorted(wanted - set(variants))}")
        if not variants:
            raise ValueError(f"No submissions for {pid}")
        settings = config["sandbox"]
        text = raw.decode()
        return cls(pid, raw, Program.load(references[0]), variants,
                   {"cpu": limit(text, "cpu", settings["default_time_limit_seconds"]),
                    "memory": limit(text, "memory", settings["default_memory_limit_mib"] * 2**20)})

    @property
    def contract_id(self):
        return KNOWN_STATEMENTS.get(sha256(self.statement).hexdigest())

    def save(self, files):
        files.bytes("input/statement.md", self.statement)
        for key, program in {"reference": self.reference, **self.submissions}.items():
            files.bytes(f"input/{key}.{program.language}", program.source)
        files.json("task.json", {"problem_id": self.problem_id, "contract_id": self.contract_id,
                                 "limits": self.limits, "solutions": list(self.submissions),
                                 "statement_sha256": sha256(self.statement).hexdigest()})
