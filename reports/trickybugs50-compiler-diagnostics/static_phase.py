#!/usr/bin/env python3
"""Collect Clang Static Analyzer stderr on the same sources as the base phase."""

import argparse
from collections import Counter
import concurrent.futures
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import subprocess
import sys

try:
    import collect_builds as collect
except ModuleNotFoundError:
    import collector as collect  # The base collector is mounted as /collector.py in Docker.


PROFILE = {
    "name": "clang_static_analyzer",
    "executable": "clang++",
    "flags": ["-std=gnu++17", "-DONLINE_JUDGE", "-fdiagnostics-color=never",
              "--analyze", "-Xanalyzer", "-analyzer-output=text"],
    "timeout_seconds": 120,
}
PROBE = "#include <bits/stdc++.h>\nint main() { return 0; }\n"


def now():
    return datetime.now(timezone.utc).isoformat()


def worker():
    version = subprocess.check_output(["clang++", "--version"], text=True).strip()
    record = collect.run_build(PROFILE, "/work.cpp", version)
    record["source_sha256"] = collect.digest(Path("/work.cpp").read_bytes())
    print(json.dumps(record, ensure_ascii=True))


def command(meta, source):
    cmd = collect.docker_args(meta["image_id"], meta["container_memory"], source)
    pos = cmd.index("--entrypoint")
    cmd[pos:pos] = ["-v", f"{Path(__file__).resolve()}:/static_phase.py:ro"]
    return [*cmd[:-1], "/static_phase.py", "--worker"]


def process(base, out, meta, row, side):
    task = row["task"]
    path = base / "original" / task / (side + ".cpp")
    expected = row[side + "_sha256"]
    if collect.digest(path.read_bytes()) != expected:
        raise ValueError(f"source changed: {path}")
    result = out / "raw" / task / side / (PROFILE["name"] + ".json")
    if result.exists():
        previous = json.loads(result.read_bytes())
        if previous["source_sha256"] != expected:
            raise ValueError(f"source mismatch in {result}")
        if previous["status"] not in {"infra_error", "timeout"}:
            return previous["status"]
    cmd = command(meta, path)
    for attempt in (1, 2):
        log = out / "workers" / task / f"{side}.{attempt}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("wb") as stream:
            stream.write((shlex.join(cmd) + "\n").encode())
            stream.flush()
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=stream)
            stream.write(f"docker_exit={res.returncode}\n".encode())
        if res.returncode:
            if attempt == 2:
                raise RuntimeError(f"Docker failed for {task}/{side}; see {log}")
            continue
        r = json.loads(res.stdout)
        if r["source_sha256"] != expected or r["profile"] != PROFILE["name"]:
            raise ValueError(f"worker returned unexpected source/profile for {task}/{side}")
        r.update(task=task, side=side, attempt=attempt)
        if result.exists():
            backup = out / "previous-attempts" / task / side
            collect.store(backup / f"{PROFILE['name']}.{now().replace(':', '-')}.json",
                          json.loads(result.read_bytes()))
        collect.store(result, r)
        if r["status"] not in {"infra_error", "timeout"}:
            break
    print(task, side, r["status"], r["duration_seconds"], flush=True)
    return r["status"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    base, out = args.base.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    meta = json.loads((base / "metadata.json").read_bytes())
    manifest = json.loads((base / "manifest.json").read_bytes())
    if len(manifest) != 50 or len({row["task"] for row in manifest}) != 50:
        raise ValueError("base manifest must contain 50 distinct tasks")
    collect.store(out / "manifest.json", manifest)
    expected = dict(image_id=meta["image_id"], image_tag=meta["image_tag"], profiles=[PROFILE],
                    container_memory=meta["container_memory"], container_cpus=1, jobs=args.jobs,
                    script_sha256=collect.digest(Path(__file__).read_bytes()),
                    collector_sha256=collect.digest(Path(collect.__file__).read_bytes()),
                    manifest_sha256=collect.digest((base / "manifest.json").read_bytes()))
    metadata = out / "metadata.json"
    if metadata.exists():
        saved = json.loads(metadata.read_bytes())
        if any(saved.get(k) != value for k, value in expected.items()):
            raise ValueError("static phase parameters changed")
    else:
        probe_path = out / "probe.cpp"
        probe_path.write_text(PROBE)
        probe_path.chmod(0o444)
        cmd = command(meta, probe_path)
        probe = json.loads(subprocess.check_output(cmd))
        if probe["status"] != "ok" or probe["source_sha256"] != collect.digest(PROBE.encode()):
            raise RuntimeError(f"static analyzer probe failed: {probe}")
        collect.store(metadata, dict(**expected, started_utc=now(), probes=[probe], probe_source=PROBE,
                                     probe_container_argv=cmd, solution_executions=0))
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(process, base, out, meta, row, side)
                   for row in manifest for side in collect.SIDES]
        statuses = Counter(f.result() for f in futures)
    found = set((out / "raw").glob("*/*/*.json"))
    if len(found) != 2 * len(manifest) or sum(statuses.values()) != len(found):
        raise ValueError("incomplete static analyzer matrix")
    collect.store(out / "completion.json", dict(records=len(found), statuses=statuses, finished_utc=now()))


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        worker()
    else:
        main()
