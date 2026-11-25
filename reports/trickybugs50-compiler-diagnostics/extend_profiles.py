#!/usr/bin/env python3
"""Run missing profiles in a second image, then combine both immutable build phases."""

import argparse
import concurrent.futures
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess

import collect_builds as collect


def link_files(source, dest):
    for file in source.rglob("*"):
        if file.is_file():
            target = dest / file.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if not os.path.samefile(file, target) and file.read_bytes() != target.read_bytes():
                    raise ValueError(f"Conflicting files {file} and {target}")
            else:
                os.link(file, target)


def run_missing(base, runtime, image_tag, jobs):
    meta = json.loads((base / "metadata.json").read_bytes())
    manifest = json.loads((base / "manifest.json").read_bytes())
    image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", image_tag], text=True).strip()
    available = {p["name"] for p in meta["profiles"]}
    missing = {p["name"] for p in collect.profiles()} - available
    if not missing:
        raise ValueError("base already supports all declared profiles")
    if meta["script_sha256"] != collect.digest(Path(collect.__file__).read_bytes()):
        raise ValueError("collector changed since the base phase")
    runtime.mkdir(parents=True, exist_ok=True)
    link_files(base / "original", runtime / "original")
    collect.store(runtime / "manifest.json", manifest)
    # The same synthetic translation unit and the same compile-and-link command as the first phase.
    cmd = [*collect.docker_args(image, meta["container_memory"]), "--probe"]
    probes = [json.loads(line) for line in subprocess.check_output(cmd).splitlines()]
    supported = {r["profile"] for r in probes if r["status"] == "ok"}
    specs = [p for p in collect.profiles() if p["name"] in missing & supported]
    audit = dict(image_tag=image_tag, image_id=image, profiles=specs, probes=probes, jobs=jobs,
                 script_sha256=collect.digest(Path(__file__).read_bytes()), started_utc=datetime.now(timezone.utc).isoformat())
    metapath = runtime / "metadata.json"
    if metapath.exists():
        previous = json.loads(metapath.read_bytes())
        if any(previous[k] != audit[k] for k in ("image_id", "profiles", "script_sha256")):
            raise ValueError("supplemental image, profiles or script changed")
    else:
        collect.store(metapath, audit)
    print(f"supplemented profiles: {[p['name'] for p in specs]}", flush=True)
    if missing - supported:
        print(f"still unsupported: {sorted(missing - supported)}", flush=True)
    plan = [(row, side, runtime, specs, image, meta["container_memory"]) for row in manifest for side in collect.SIDES]
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(collect.process_source, plan))
    collect.store(runtime / "completion.json", {"finished_utc": datetime.now(timezone.utc).isoformat(),
                                                "records": len(list((runtime / "raw").glob("*/*/*.json")))})


def merge(base, runtime, final, static=None):
    manifest = json.loads((base / "manifest.json").read_bytes())
    if manifest != json.loads((runtime / "manifest.json").read_bytes()):
        raise ValueError("manifests differ")
    meta = json.loads((base / "metadata.json").read_bytes())
    final.mkdir(parents=True, exist_ok=True)
    if (final / "completion.json").exists():
        raise ValueError("choose a new directory for the combined output")
    shutil.copy2(base / "manifest.json", final / "manifest.json")
    link_files(base / "original", final / "original")
    combined, selected_probes, images, statuses = [], {}, {}, {}
    phases = [("base", base), ("runtime", runtime)]
    if static:
        phases.append(("static_analysis", static))
    for label, path in phases:
        phase_meta = json.loads((path / "metadata.json").read_bytes())
        phase = final / "phases" / label
        phase.mkdir(parents=True, exist_ok=True)
        for name in ("metadata.json", "completion.json"):
            shutil.copy2(path / name, phase / name)
        link_files(path / "workers", phase / "workers")
        link_files(path / "previous-attempts", phase / "previous-attempts")
        images[label] = {"image_tag": phase_meta["image_tag"], "image_id": phase_meta["image_id"]}
        for p in phase_meta["profiles"]:
            name = p["name"]
            if name in selected_probes:
                raise ValueError(f"duplicate profile {name}")
            kind = "static_analysis" if label == "static_analysis" else "compile_link"
            combined.append({**p, "phase": label, "type": kind, "image_id": phase_meta["image_id"]})
            selected_probes[name] = next(r for r in phase_meta["probes"] if r["profile"] == name)
        link_files(path / "raw", final / "raw")
    for row in manifest:
        for side in collect.SIDES:
            for p in combined:
                path = final / "raw" / row["task"] / side / (p["name"] + ".json")
                r = json.loads(path.read_bytes())
                if (r["profile"], r["task"], r["side"], r["source_sha256"]) != (p["name"], row["task"], side, row[f"{side}_sha256"]):
                    raise ValueError(f"wrong identity at {path}")
                statuses[r["status"]] = statuses.get(r["status"], 0) + 1
    meta.update(profiles=combined, probes=list(selected_probes.values()), images=images,
                phase_metadata=[f"phases/{label}/metadata.json" for label, _ in phases])
    collect.store(final / "metadata.json", meta)
    collect.store(final / "completion.json", dict(statuses=statuses, records=sum(statuses.values()),
                  finished_utc=datetime.now(timezone.utc).isoformat()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("run")
    run.add_argument("base", type=Path)
    run.add_argument("runtime", type=Path)
    run.add_argument("--image", required=True)
    run.add_argument("--jobs", type=int, default=2)
    join = commands.add_parser("merge")
    join.add_argument("base", type=Path)
    join.add_argument("runtime", type=Path)
    join.add_argument("final", type=Path)
    join.add_argument("--static", type=Path, help="optional independently collected static-analysis phase")
    args = parser.parse_args()
    if args.action == "run":
        run_missing(args.base.resolve(), args.runtime.resolve(), args.image, args.jobs)
    else:
        merge(args.base.resolve(), args.runtime.resolve(), args.final.resolve(), args.static)


if __name__ == "__main__":
    main()
