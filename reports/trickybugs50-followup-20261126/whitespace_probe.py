"""Compare separator handling on the frozen evaluation's accepted input validators."""

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path

from v2.sandbox import Sandbox


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def cpp_control(image):
    # This stand-alone locale control only reads two fixed strings. No submission is run.
    program = r'''#include <iostream>
#include <sstream>
#include <locale>
int main() {
    std::cout << std::boolalpha << std::locale().name() << "\n";
    for (auto text : {"0 1", "0\xc2\xa0" "1"}) {
        std::istringstream in(text);
        int a = 0, b = 0;
        std::cout << static_cast<bool>(in >> a >> b) << "\n";
    }
}
'''
    cmd = ["docker", "run", "--rm", "-i", "--network", "none", "--read-only",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "64",
           "--memory", "384m", "--tmpfs", "/tmp:rw,exec,size=64m,mode=1777",
           "--user", "65534:65534", "--entrypoint", "/bin/sh", image, "-c",
           "g++ -std=gnu++17 -x c++ -o /tmp/locale-check - && /tmp/locale-check"]
    locale, ascii_ok, nbsp_ok = subprocess.check_output(cmd, input=program.encode(), timeout=60).decode().splitlines()
    if ascii_ok not in {"true", "false"} or nbsp_ok not in {"true", "false"}:
        raise ValueError("unexpected C++ control result")
    return {"locale": locale, "ascii_read_two": ascii_ok == "true", "nbsp_read_two": nbsp_ok == "true"}


def measure(run, evidence):
    meta = load(run / "metadata.json")
    sandbox = Sandbox(meta["config"])
    if sandbox.validator_runtime_id() != meta["image"]:
        raise ValueError("runtime differs from original experiment")
    rows = []
    for entry in load(run / "heldout-final" / "manifest.json")["pairs"]:
        task = entry["task"]
        folder = run / "results" / task / "input"
        baseline = load(run / "heldout-evidence" / task / "input" / "checks.json")
        official = load(run / "official-evidence" / task / "input" / "checks.json")
        if not (baseline["all_samples_passed"] and official["all_samples_passed"]):
            continue
        raw = (run / "heldout-final" / task / "stdin").read_bytes()
        artifact = (folder / "accepted-validator.json").read_bytes()
        code = json.loads(artifact)["code"]
        if (sha(raw) != entry["input_sha256"] or baseline["case_hashes"][0][0] != sha(raw)
                or sha(artifact) != load(folder / "result.json")["artifact_sha256"]
                or sha(code.encode()) != baseline["validator_sha256"]):
            raise ValueError(f"source or input hash mismatch for {task}")
        row = dict(task=task, source_sha256=sha(code.encode()), input_sha256=sha(raw))
        rows.append(row)
        if b" " not in raw:
            row["skipped"] = "no_ascii_space"
            continue
        for mode, data in (("ascii", raw), ("nbsp", raw.replace(b" ", b"\xc2\xa0", 1))):
            result = sandbox.validate(code, data, b"")
            (evidence / f"{task}-{mode}.json").write_text(json.dumps(result) + "\n")
            if result["status"] not in {"accept", "reject"}:
                raise RuntimeError(f"{task}/{mode}: {result['status']}")
            row[mode] = result["status"]
    return {"source_revision": meta["source_git_revision"], "image": meta["image"],
            "eligible_input_validators": len(rows), "measured": sum("ascii" in r for r in rows),
            "ascii_status": Counter(r["ascii"] for r in rows if "ascii" in r),
            "nbsp_status": Counter(r["nbsp"] for r in rows if "nbsp" in r),
            "cpp_control": cpp_control(meta["image"]), "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    print(json.dumps(measure(args.run, args.evidence), indent=2))
