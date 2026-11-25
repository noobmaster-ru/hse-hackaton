#!/usr/bin/env python3
"""Collect compile-and-link diagnostics. Invoke --help on the Docker host."""

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

SIDES = ("reference", "submission")
BASE = ["-std=gnu++17", "-O2", "-pipe", "-DONLINE_JUDGE"]
DEBUG = ["-std=gnu++17", "-O1", "-g", "-pipe", "-DONLINE_JUDGE", "-fno-omit-frame-pointer"]
GCC_WARN = """
-Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion -Wsign-promo -Wshadow
-Wformat=2 -Wformat-overflow=2 -Wformat-truncation=2 -Wnull-dereference
-Warray-bounds=2 -Wduplicated-cond -Wduplicated-branches -Wlogical-op
-Wcast-align=strict -Wcast-qual -Wold-style-cast -Wuseless-cast -Wdouble-promotion
-Wfloat-equal -Wzero-as-null-pointer-constant -Wmissing-declarations
-Wredundant-decls -Wswitch-enum -Wswitch-default -Wimplicit-fallthrough=5
-Wsuggest-override -Wnon-virtual-dtor -Woverloaded-virtual -Wundef -Wvla
-Wstrict-overflow=5 -Wstrict-aliasing=3 -Wstringop-overflow=4
-Walloc-zero -Walloca -Wtrampolines -Wwrite-strings -Wextra-semi
-Wplacement-new=2 -Wconditionally-supported -Winit-self -Wuninitialized
-Wmaybe-uninitialized -Wunreachable-code -Wdate-time -Wpointer-arith -Wmultichar
""".split()


def profiles():
    definitions = [
        ("gcc_baseline", "g++", BASE),
        ("gcc_warnings", "g++", [*BASE, *GCC_WARN]),
        ("clang_warnings", "clang++", [*BASE, "-Weverything"]),
        ("gcc_analyzer", "g++", ["-std=gnu++17", "-O0", "-pipe", "-DONLINE_JUDGE", "-Wall", "-Wextra", "-fanalyzer", "-Wanalyzer-too-complex"]),
        ("gcc_asan_ubsan", "g++", [*DEBUG, "-fsanitize=address,undefined,float-divide-by-zero,float-cast-overflow,pointer-compare,pointer-subtract", "-fno-sanitize-recover=all"]),
        ("gcc_tsan", "g++", [*DEBUG, "-fsanitize=thread"]),
        ("gcc_lsan", "g++", [*DEBUG, "-fsanitize=leak"]),
        ("clang_msan", "clang++", [*DEBUG, "-fsanitize=memory", "-fsanitize-memory-track-origins=2", "-fPIE", "-pie"]),
        ("clang_asan_ubsan_integer", "clang++", [*DEBUG, "-fsanitize=address,undefined,integer,implicit-conversion,float-divide-by-zero,local-bounds", "-fno-sanitize-recover=all"]),
        ("gcc_libstdcxx_debug", "g++", [*DEBUG, "-D_GLIBCXX_DEBUG", "-D_GLIBCXX_DEBUG_PEDANTIC", "-D_GLIBCXX_ASSERTIONS"]),
    ]
    return [dict(name=name, executable=compiler, flags=flags, timeout_seconds=120 if name == "gcc_analyzer" else 75)
            for name, compiler, flags in definitions]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def store(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def run_build(profile, source, version):
    argv = [profile["executable"], *profile["flags"], source, "-o", "/tmp/solution"]
    started = time.monotonic()
    status, rc, out, err = "infra_error", None, b"", b""
    try:
        process = subprocess.Popen(argv, cwd="/tmp", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True)
        try:
            out, err = process.communicate(timeout=profile["timeout_seconds"])
            rc = process.returncode
            status = "ok" if rc == 0 else "compile_error"
            if rc < 0 or b"Killed signal terminated program" in err or b"unable to execute command: Killed" in err:
                status = "infra_error"
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            out, err = process.communicate()
            rc, status = process.returncode, "timeout"
    except OSError as exc:
        err = str(exc).encode()
    return dict(profile=profile["name"], executable=profile["executable"], compiler_version=version,
                argv=argv, status=status, exit_code=rc, duration_seconds=round(time.monotonic()-started, 6),
                stdout=out.decode("utf-8", "surrogateescape"), stderr=err.decode("utf-8", "surrogateescape"),
                stdout_bytes=len(out), stderr_bytes=len(err))


def container_worker():
    specs = profiles()
    versions = {}
    for compiler in sorted({p["executable"] for p in specs}):
        try:
            versions[compiler] = subprocess.check_output([compiler, "--version"], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            versions[compiler] = None
    if sys.argv[1] == "--probe":
        src = "/tmp/probe.cpp"
        Path(src).write_text("#include <bits/stdc++.h>\nint main() { return 0; }\n")
        requested = specs
    else:
        src = "/work.cpp"
        names = sys.argv[2].split(",")
        requested = [p for p in specs if p["name"] in names]
    source_hash = digest(Path(src).read_bytes())
    for p in requested:
        record = run_build(p, src, versions[p["executable"]])
        record["source_sha256"] = source_hash
        print(json.dumps(record, ensure_ascii=True), flush=True)


def docker_args(image, memory, source=None):
    args = ["docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--read-only", "--user", "65534:65534",
            "--pids-limit", "96", "--memory", memory, "--memory-swap", memory, "--cpus", "1",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=384m,mode=1777", "-e", "LC_ALL=C",
            "-e", "TMPDIR=/tmp", "-v", f"{Path(__file__).resolve()}:/collector.py:ro"]
    if source:
        args += ["-v", f"{source}:/work.cpp:ro"]
    return [*args, "--entrypoint", "/usr/bin/python3", image, "/collector.py"]


def checked_dataset(dataset, out):
    manifest_data = (dataset / "manifest.json").read_bytes()
    provenance_data = (dataset / "provenance.json").read_bytes()
    rows = json.loads(manifest_data)
    provenance = json.loads(provenance_data)["pairs"]
    if len(rows) != 50 or len(provenance) != 50:
        raise ValueError("expected 50 paired rows")
    manifest = []
    for index, (row, prov) in enumerate(zip(rows, provenance), 1):
        task = prov["task"]
        if not re.fullmatch(r"[a-zA-Z0-9_]+", task) or prov["row"] != index:
            raise ValueError(f"invalid row {index}")
        entry = dict(row=index, task=task)
        for side in SIDES:
            path = (dataset / row[side]).resolve()
            if path.parent != (dataset / "tasks" / task).resolve():
                raise ValueError(f"unexpected path {path}")
            contents = path.read_bytes()
            checksum = digest(contents)
            if checksum != prov["sha256"][side]:
                raise ValueError(f"provenance hash mismatch {task} {side}")
            dst = out / "original" / task / f"{side}.cpp"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(contents)
            dst.chmod(0o444)
            entry[f"{side}_sha256"] = checksum
        manifest.append(entry)
    if len({r["task"] for r in manifest}) != len(manifest):
        raise ValueError("duplicate task id")
    store(out / "manifest.json", manifest)
    return manifest, digest(manifest_data), digest(provenance_data)


def process_source(job):
    row, side, out, specs, image, memory = job
    task = row["task"]
    dst = out / "raw" / task / side
    src = out / "original" / task / f"{side}.cpp"
    pending = {p["name"] for p in specs}
    for path in dst.glob("*.json"):
        r = json.loads(path.read_bytes())
        if r.get("source_sha256") == row[f"{side}_sha256"] and r["status"] not in {"infra_error", "timeout"}:
            pending.discard(r["profile"])
    for attempt in range(1, 3):
        names = [p["name"] for p in specs if p["name"] in pending]
        if not names:
            break
        cmd = [*docker_args(image, memory, src), "--compile", ",".join(names)]
        started = time.monotonic()
        log = out / "workers" / task / f"{side}.{attempt}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("wb") as err:
            err.write((shlex.join(cmd) + "\n").encode())
            err.flush()
            process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err)
            for line in process.stdout:
                rec = json.loads(line)
                name = rec["profile"]
                if name not in names or rec["source_sha256"] != row[f"{side}_sha256"]:
                    raise ValueError(f"unexpected response {task} {side} {name}")
                rec.update(task=task, side=side, attempt=attempt)
                previous = dst / f"{name}.json"
                if previous.exists():
                    store(out / "previous-attempts" / task / side / f"{name}.{attempt}.json", json.loads(previous.read_bytes()))
                store(previous, rec)
                if rec["status"] not in {"timeout", "infra_error"}:
                    pending.remove(name)
            rc = process.wait()
            err.write(f"docker_exit={rc} elapsed={time.monotonic()-started:.3f}\n".encode())
    for p in specs:
        if not (dst / (p["name"] + ".json")).is_file():
            raise RuntimeError(f"missing compiler record after retries {task}/{side}/{p['name']}")
    print(f"{task} {side} done; unresolved={len(pending)}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--image", default="hackathon-v2-diagnostics:1")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--memory", default="1536m")
    args = parser.parse_args()
    out = args.output.resolve()
    manifest, manifest_hash, provenance_hash = checked_dataset(args.dataset.resolve(), out)
    image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", args.image], text=True).strip()
    old = out / "metadata.json"
    expected = dict(image_id=image, script_sha256=digest(Path(__file__).read_bytes()),
                    dataset_manifest_sha256=manifest_hash, dataset_provenance_sha256=provenance_hash)
    if old.is_file():
        meta = json.loads(old.read_bytes())
        for key, value in expected.items():
            if meta.get(key) != value:
                raise ValueError(f"resume metadata mismatch: {key}")
    else:
        command = [*docker_args(image, args.memory), "--probe"]
        probe = subprocess.run(command, capture_output=True, check=True)
        results = [json.loads(line) for line in probe.stdout.splitlines()]
        selected = {r["profile"] for r in results if r["status"] == "ok"}
        if len(results) != len(profiles()) or "gcc_baseline" not in selected:
            raise ValueError(f"failed compiler probes: {results}")
        specs = [p for p in profiles() if p["name"] in selected]
        meta = dict(**expected, image_tag=args.image, profiles=specs, probes=results, jobs=args.jobs,
                    container_memory=args.memory, container_cpus=1, solution_executions=0,
                    started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat())
        store(old, meta)
    specs = meta["profiles"]
    print(f"active profiles: {[p['name'] for p in specs]}", flush=True)
    jobs = [(row, side, out, specs, image, args.memory) for row in manifest for side in SIDES]
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(process_source, jobs))
    paths = list((out / "raw").glob("*/*/*.json"))
    if len(paths) != len(jobs) * len(specs):
        raise RuntimeError(f"incomplete build matrix: {len(paths)} records")
    counts = {}
    for path in paths:
        status = json.loads(path.read_bytes())["status"]
        counts[status] = counts.get(status, 0) + 1
    store(out / "completion.json", dict(statuses=counts, records=len(paths), finished_utc=datetime.datetime.now(datetime.timezone.utc).isoformat()))


if __name__ == "__main__":
    if sys.argv[1:2] in (["--compile"], ["--probe"]):
        container_worker()
    else:
        main()
