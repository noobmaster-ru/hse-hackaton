"""Replay 100 historical Python submissions with same-submission fixes inside the sandbox image."""
import argparse
import hashlib
import itertools
import json
import os
from collections import Counter, defaultdict
from pathlib import Path
import subprocess
import sys
import tempfile


def choose(cases):
    groups = defaultdict(list)
    for c in sorted(cases, key=lambda c: c["id"]):
        if (c["submission"]["language"] == "python" and c["reference"]["relation"] == "same_submission_fix"
                and {p["source_id"] for p in c["provenance"]} == {"trickybugs"}):
            groups[c["problem"]["canonical_id"]].append(c)
    return list(itertools.islice((c for batch in itertools.zip_longest(*groups.values()) for c in batch if c), 100))


def execute(path, data):
    with tempfile.TemporaryFile() as out:
        try:
            run = subprocess.run([sys.executable, "-I", str(path)], input=data, stdout=out,
                                 stderr=subprocess.DEVNULL, timeout=3, cwd="/tmp")
        except subprocess.TimeoutExpired:
            return "timeout", []
        if run.returncode:
            return "error", []
        out.seek(0)
        result = out.read(1048577)
        if len(result) > 1048576:
            return "output_limit", []
        return "normal", result.split()


def replay(c, root):
    def member(loc, checksum):
        path = (root / loc).resolve()
        if not path.is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError(loc)
        return path

    t = min(c["counterexamples"], key=lambda t: ((root/t["stdin_locator"]).stat().st_size, t["stdin_sha256"]))
    data = member(t["stdin_locator"], t["stdin_sha256"]).read_bytes()
    expected = member(t["expected_stdout_locator"], t["expected_stdout_sha256"]).read_bytes().split()
    status = {}
    for key in ("submission", "reference"):
        obj = c[key]
        s, tokens = execute(member(obj["source_locator"], obj["sha256"]), data)
        status[key] = s if s != "normal" else ("matches" if tokens == expected else "differs")
    return {"case_id":c["id"], "problem":c["problem"]["canonical_id"], "input_sha256":t["stdin_sha256"], **status}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("release", type=Path)
    cli.add_argument("cases", type=Path)
    args = cli.parse_args()
    if os.getuid() == 0 or not Path("/.dockerenv").exists():
        cli.error("Run inside an unprivileged, network-isolated container")
    with args.cases.open() as source:
        rows = [replay(c, args.release.resolve()) for c in choose(map(json.loads, source))]
    print(json.dumps({"python":sys.version.split()[0], "sample":rows, "counts":dict(Counter(
        r["submission"]+"/"+r["reference"] for r in rows))}, indent=2))
