"""One public sample per accepted validator plus two labeled, isolated C++ comparisons."""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import re
import sys
import tempfile

exp = Path(sys.argv[1])
root = exp.parents[1]
sys.path.insert(0, str(root))
from v2.sandbox import Sandbox
ds = root / "datasets/trickybugs50"
manifest = json.loads((ds / "manifest.json").read_bytes())
sha = lambda data: hashlib.sha256(data).hexdigest()
utc = lambda: datetime.now(timezone.utc).isoformat()
report_index = {}
for path in (exp / "state/runs").glob("*/report.json"):
    report = json.loads(path.read_bytes())
    report_index[report["inputs"]["statement"]["sha256"]] = (report, path.parent)
sample_pattern = r"^Sample Input 1[ \t]*\n(.*?)\nSample Output 1[ \t]*\n(.*?)(?=\nSample Input |\Z)"
result = {"started_utc": utc(), "samples": [], "comparisons": []}
cfg = next(iter(report_index.values()))[0]["configuration"]
box = Sandbox(cfg)
image = box.validator_runtime_id()
original_images = {r["sandbox"]["execute"]["image_id"] for r, _ in report_index.values() if r.get("sandbox") and r["sandbox"].get("execute")}
assert original_images == {image}
result["image_id"] = image
for entry in manifest:
    statement = (ds / entry["statement"]).read_bytes()
    report, directory = report_index[sha(statement)]
    task = Path(entry["statement"]).parent.name
    sample = re.search(sample_pattern, statement.decode("utf8"), re.M | re.S)
    assert sample
    # Normalize the presentation separators to a single terminal newline for sample calls.
    sin, sout = (v.strip("\r\n").encode("utf8") + b"\n" for v in sample.groups())
    for kind, info in report["validators"].items():
        artifact = json.loads((directory / info["artifact"]).read_bytes())
        supplied = b"" if kind == "input" else sout
        verdict = box.validate(artifact["code"], sin, supplied)
        row = {"task": task, "kind": kind, "sample": 1, "status": verdict["status"], "rule": verdict.get("rule"),
               "container": verdict["observation"].get("container")}
        if kind == "input" and verdict["status"] == "reject":
            contrast = box.validate(artifact["code"], sin, sout)
            row.update(with_sample_stdout=contrast["status"], paired_container=contrast["observation"].get("container"))
        result["samples"].append(row)
    if task not in ("agc004_a", "abc100_a"):
        continue
    stdin = (directory / "candidate.stdin").read_bytes() if task == "agc004_a" else b"1 3\n"
    spec = json.loads((directory / report["validators"]["input"]["artifact"]).read_bytes())["spec"]
    limits = {k: spec.get(k) for k in ("time_seconds","time_clause","memory_mib","memory_clause")}
    trial = {"task": task, "kind": "repeat_original" if task == "agc004_a" else "posthoc_control",
             "run_id_original": report["run_id"], "stdin": stdin.decode(), "programs": {}}
    for key, src in (("submission", "submission"), ("reference", "reference")):
        with tempfile.TemporaryDirectory(prefix="trickybugs-audit-") as tmp:
            wd = Path(tmp)
            job = box.submit((ds / entry[src]).read_bytes().decode(), stdin, limits, wd)
            payload = (wd / "program.stdout").read_bytes() if (wd / "program.stdout").is_file() else None
            trial["programs"][key] = {"status": job["status"], "stdout": payload.decode() if payload is not None else None,
                                      "containers": [job.get(stage, {}).get("container") for stage in ("compile","execute")]}
    result["comparisons"].append(trial)
result["finished_utc"] = utc()
print(json.dumps(result, ensure_ascii=False, indent=2))
