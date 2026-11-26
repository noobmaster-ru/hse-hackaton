"""Offline replay of the saved ARC100 F input under the two limits quoted in its statement."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from v2.dataset_io import load_manifest
from v2.sandbox import Sandbox


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("new_output", type=Path)
    args = parser.parse_args()
    batch = read_json(args.batch / "batch.json")
    old_case = args.batch / "cases/0048"
    case = read_json(old_case / "case.json")
    entry = list(load_manifest(args.manifest, args.new_output / "evidence.json"))[47]
    assert case["index"] == 48 and case["task"] == "arc100_d"
    assert digest(args.manifest.read_bytes()) == batch["manifest_sha256"]
    assert "Time Limit: 2 sec / Memory Limit: 1024 MiB" in entry.statement
    assert all(digest(getattr(entry, k).encode()) == v for k, v in case["source_sha256"].items())
    run = args.batch / batch["state"] / "runs" / case["run_id"]
    candidate = (run / "candidate.stdin").read_bytes()
    assert digest(candidate) == case["candidate_sha256"]
    assert candidate == read_json(old_case / "observation.jsonl")["candidate_stdin"].encode()
    profile = batch["config"]
    image = profile["sandbox"]["image"]
    profile["sandbox"]["memory_mib"] = 1024
    limits = {"time_seconds": 2, "time_clause": "Time Limit: 2 sec",
              "memory_mib": 1024, "memory_clause": "Memory Limit: 1024 MiB"}
    box = Sandbox(profile)
    assert box.validator_runtime_id() == image
    args.new_output.mkdir(mode=0o700, parents=True, exist_ok=False)
    evidence = {"started_utc": datetime.now(timezone.utc).isoformat(), "task": case["task"],
                "run_id": case["run_id"], "candidate_stdin": candidate.decode(),
                "candidate_sha256": digest(candidate), "source_sha256": case["source_sha256"],
                "image": image, "limits": limits, "profile": profile["sandbox"],
                "script_sha256": digest(Path(__file__).read_bytes()), "programs": {}}
    for role in ("reference", "submission"):
        workdir = args.new_output / role
        workdir.mkdir(mode=0o700)
        result = box.submit(getattr(entry, role), candidate, limits, workdir)
        (workdir / "report.json").write_text(json.dumps(result, indent=2) + "\n")
        streams = {}
        for name, path in result.get("artifacts", {}).items():
            data = (workdir / path).read_bytes()
            streams[name] = {"bytes": len(data), "sha256": digest(data),
                             "base64": base64.b64encode(data).decode("ascii")}
        evidence["programs"][role] = {"report": result, "streams": streams,
                                     "original_report_sha256": digest((old_case / role / "report.json").read_bytes())}
    evidence["finished_utc"] = datetime.now(timezone.utc).isoformat()
    evidence_file = args.new_output / "evidence.json"
    evidence_file.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(digest(evidence_file.read_bytes()))


if __name__ == "__main__":
    main()
