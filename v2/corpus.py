"""Problem-scoped input bytes, hypotheses and target-specific search evidence."""
import fcntl
import hashlib
import json
import os
from tempfile import NamedTemporaryFile


def digest(data):
    return hashlib.sha256(data).hexdigest()


class ProblemCorpus:
    def __init__(self, run):
        identity = {key: run.report["inputs"].get(key, {}).get("sha256") for key in ("statement", "reference")}
        identity.update(problem_id=run.report["problem_id"],
                        reference_language=run.reference_language.value if run.reference is not None else None,
                        comparison=run.comparison)
        key = digest(json.dumps(identity, sort_keys=True).encode())
        self.root = run.state / "problems" / key
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir(exist_ok=True)
        self.log = self.root / "hypotheses.jsonl"
        self.origin = dict(target_id=run.target_id, target_sha256=run.report["inputs"]["submission"]["sha256"],
                           target_language=run.language.value, run_id=run.path.name)
        run.report["hypotheses_path"] = self.log.relative_to(run.state).as_posix()
        self.log.touch(exist_ok=True)

    def append(self, event, **fields):
        row = {**self.origin, "event": event, **fields}
        with self.log.open("a+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            # A killed writer may have left an unterminated row. Only complete rows are published.
            end = stream.seek(0, os.SEEK_END)
            if end:
                stream.seek(end - 1)
                if stream.read(1) != b"\n":
                    offset = end
                    while offset:
                        start = max(0, offset - 8192)
                        stream.seek(start)
                        newline = stream.read(offset - start).rfind(b"\n")
                        if newline >= 0:
                            offset = start + newline + 1
                            break
                        offset = start
                    stream.truncate(offset)
            stream.write((json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())

    def save_input(self, data):
        sha = digest(data)
        path = self.inputs / sha
        if not path.exists():
            with NamedTemporaryFile(dir=self.inputs, delete=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(stream.name, path)
        return path.relative_to(self.root).as_posix()

    def read_input(self, sha):
        data = (self.inputs / sha).read_bytes()
        if digest(data) != sha:
            raise ValueError("Stored input failed SHA-256 verification")
        return data

    def snapshot(self):
        ideas, inputs, confirmed, completed = {}, {}, set(), {}
        pending, assessed = {}, set()
        with self.log.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_SH)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                row = json.loads(line)
                key = row["hypothesis_id"]
                if row["event"] == "hypothesis":
                    ideas[key] = row
                elif row["event"] == "attempt":
                    ideas[key]["last_attempt"] = row["trial"].get("status")
                elif row["event"] == "input":
                    ideas[key].setdefault("input_hashes", {})[row["sha256"]] = None
                    if row["index"] is not None:
                        completed.setdefault(key, set()).add(row["index"])
                    if row["validation"] in ("accept", "skipped", "reject"):
                        assessed.add(row["sha256"])
                    if row["validation"] in ("accept", "skipped"):
                        inputs.setdefault(row["sha256"], key)
                elif row["event"] == "pending_input":
                    pending[row["sha256"]] = key
                    completed.setdefault(key, set()).add(row["index"])
                elif row["event"] == "judge" and row["verdict"] == "confirmed":
                    if any(row[k] != self.origin[k] for k in ("target_id", "target_sha256", "target_language")):
                        confirmed.add(row["sha256"])
        for sha, key in pending.items():
            if sha not in assessed:
                inputs.setdefault(sha, key)
        for key, idea in ideas.items():
            if idea.get("input") and idea["sha256"] not in assessed:
                inputs.setdefault(idea["sha256"], key)
        return ideas, sorted(inputs.items(), key=lambda item: item[0] not in confirmed), completed
