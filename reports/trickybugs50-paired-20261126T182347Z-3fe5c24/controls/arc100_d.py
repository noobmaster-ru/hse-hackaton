"""One offline two-program check for the exact candidate shared by both ARC100 F runs."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from v2.dataset_io import load_manifest
from v2.sandbox import Sandbox


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("series", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("new_output", type=Path)
    args = parser.parse_args()
    full, base = (args.series / arm / "run" for arm in ("full", "baseline"))
    meta, batch = load(full / "metadata.json"), load(base / "batch.json")
    assert sha(args.manifest.read_bytes()) == meta["dataset"]["manifest.json"] == batch["manifest_sha256"]
    entry = list(load_manifest(args.manifest, args.new_output / "evidence.json"))[47]
    source_hashes = {k:sha(getattr(entry, k).encode()) for k in ("statement", "reference", "submission")}
    assert "Time Limit: 2 sec / Memory Limit: 1024 MiB" in entry.statement
    passport = meta["pairs"][47]
    case = load(base / "cases/0048/case.json")
    assert passport["task"] == case["task"] == "arc100_d" and case["index"] == passport["row"] == 48
    for k,v in source_hashes.items():
        assert v == passport[k+"_sha256"] == case["source_sha256"][k]
    pair = load(full / "pairs/arc100_d/result.json")
    full_run = full / "state/runs" / pair["run_id"]
    full_report = load(full_run / "report.json")
    selected, = [d for d in full_report["drafts"] if d["candidate_id"] == full_report["selected_candidate_id"]]
    original = {"full": selected["sandbox"], "baseline": load(base / "cases/0048/submission/report.json")}
    current = {}
    for arm,data in original.items():
        assert data["status"] == "local_limit" and data["breached_limit"] == "memory_mib" and data["execute"]["oom_kill"]
        current[arm] = {"status":data["status"], "memory_mib":data["execute"]["limits"]["memory_mib"],
                        "elapsed_seconds":data["execute"]["elapsed_seconds"], "oom_kill":True}
    candidate = (full_run / full_report["artifacts"]["candidate"]).read_bytes()
    assert candidate == (full_run / selected["path"]).read_bytes()
    bdir = base / "state/runs" / case["run_id"]
    assert candidate == (bdir / load(bdir / "report.json")["artifacts"]["candidate"]).read_bytes()
    assert sha(candidate) == selected["sha256"] == case["candidate_sha256"]
    assert candidate == load(base / "cases/0048/observation.jsonl")["candidate_input"].encode()
    assert candidate == load(full / "pairs/arc100_d/observation.jsonl")["candidate_input"].encode()
    config = batch["config"]
    image = config["sandbox"]["image"]
    assert image == meta["config"]["sandbox"]["image"]
    config["sandbox"]["memory_mib"] = 1024
    limits = {"time_seconds":2, "time_clause":"Time Limit: 2 sec", "memory_mib":1024,"memory_clause":"Memory Limit: 1024 MiB"}
    box = Sandbox(config)
    assert box.validator_runtime_id() == image
    args.new_output.mkdir(mode=0o700, parents=True, exist_ok=False)
    result = {"task":"arc100_d", "full_run_id":pair["run_id"],"full_candidate_id":selected["candidate_id"],
              "baseline_run_id":case["run_id"],"input_sha256":sha(candidate),"input":candidate.decode(),
              "source_sha256":source_hashes, "original":current, "image":image, "limits":limits,
              "started_utc": datetime.now(timezone.utc).isoformat(), "script_sha256":sha(Path(__file__).read_bytes()),
              "programs":{}}
    for role in ("reference","submission"):
        dest = args.new_output / role
        dest.mkdir(mode=0o700)
        report = box.submit(getattr(entry, role), candidate, limits, dest)
        (dest / "report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        streams = {}
        for key,path in report.get("artifacts",{}).items():
            data = (dest / path).read_bytes()
            streams[key] = {"base64":base64.b64encode(data).decode("ascii"),"bytes":len(data),"sha256":sha(data)}
        result["programs"][role] = {"report":report,"streams":streams}
    result["finished_utc"] = datetime.now(timezone.utc).isoformat()
    evidence = args.new_output / "evidence.json"
    evidence.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(sha(evidence.read_bytes()))


if __name__ == "__main__":
    main()
