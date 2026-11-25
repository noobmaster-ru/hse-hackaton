"""Pack and verify the 50 TrickyBugs source pairs and their raw compiler logs."""

import argparse
import gzip
import hashlib
import json
import shutil
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory


SIDES = {"reference": "reference", "submission": "incorrect"}
KEYS = tuple(f"{role}_{field}" for role in SIDES.values() for field in ("source", "compile_logs"))
DATA = "quadruples.jsonl"
LICENSE = "LICENSE.upstream"
INDEX = "index.json"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_bytes())


def validated_record(path, task, side, digest, profile):
    record = read_json(path)
    identity = (record["task"], record["side"], record["source_sha256"], record["profile"])
    check(identity == (task, side, digest, profile["name"]), f"{path}: mismatched source or profile")
    argv = record["argv"]
    check(isinstance(argv, list) and argv and all(isinstance(arg, str) for arg in argv), f"{path}: argv")
    prefix = [profile["executable"], *profile["flags"]]
    check(argv[: len(prefix)] == prefix, f"{path}: compiler invocation differs from profile")
    check(
        record["executable"] == profile["executable"] and record["compiler_version"],
        f"{path}: compiler identity",
    )
    check(record["duration_seconds"] >= 0, f"{path}: invalid duration")
    status, code = record["status"], record["exit_code"]
    check(status in ("ok", "compile_error", "timeout", "infra_error"), f"{path}: status {status}")
    if status in ("ok", "compile_error"):
        check(type(code) is int and (code == 0) == (status == "ok"), f"{path}: {status} with exit {code}")
    for name in ("stdout", "stderr"):
        stream = record[name]
        check(isinstance(stream, str), f"{path}: missing {name}")
        raw = stream.encode("utf-8", errors="surrogateescape")
        check(len(raw) == record[f"{name}_bytes"], f"{path}: {name} size differs")
    return record


def compile_logs(run, task, side, digest, profiles):
    directory = run / "raw" / task / side
    names = {p["name"] for p in profiles}
    check({p.stem for p in directory.glob("*.json")} == names, f"{directory}: profile set differs")
    logs = []
    for profile in profiles:
        name = profile["name"]
        record = validated_record(directory / f"{name}.json", task, side, digest, profile)
        record["type"] = profile.get("type", "compile_link")
        phase_root = run
        if "phase" in profile:
            phase_root = run / "phases" / profile["phase"]
            record.update(phase=profile["phase"], image_id=profile["image_id"])
        previous = phase_root / "previous-attempts" / task / side
        earlier = [
            validated_record(p, task, side, digest, profile) for p in sorted(previous.glob(f"{name}.*.json"))
        ]
        if earlier:
            record["previous_attempts"] = earlier
        logs.append(record)
    return logs


def pack(dataset, run, out):
    manifest = read_json(dataset / "manifest.json")
    provenance = read_json(dataset / "provenance.json")
    captured = read_json(run / "manifest.json")
    metadata = read_json(run / "metadata.json")
    completion = read_json(run / "completion.json")
    for name in ("manifest", "provenance"):
        check(
            file_sha(dataset / f"{name}.json") == metadata[f"dataset_{name}_sha256"],
            f"dataset {name}: capture differs",
        )
    profiles = [profile["name"] for profile in metadata["profiles"]]
    check(profiles and len(profiles) == len(set(profiles)), "missing or duplicate compiler profiles")
    tasks = [p["task"] for p in provenance["pairs"]]
    check(len(tasks) == len(set(tasks)) == len(manifest) == len(captured) == 50, "expected 50 distinct pairs")
    check({p.name for p in (run / "raw").iterdir() if p.is_dir()} == set(tasks), "raw task set differs")
    index_rows = []
    counts = {role: Counter() for role in SIDES.values()}
    operations = Counter()
    with (out / DATA).open("wb") as output:
        for row, (paths, passport, source_run) in enumerate(zip(manifest, provenance["pairs"], captured), 1):
            task = passport["task"]
            check(
                passport["row"] == source_run["row"] == row and source_run["task"] == task,
                f"row {row}: task order",
            )
            directory = run / "raw" / task
            check(
                {p.name for p in directory.iterdir() if p.is_dir()} == set(SIDES),
                f"{directory}: sides differ",
            )
            line, entry = {}, {"row": row, "task": task, "trickybugs_id": passport["trickybugs_id"]}
            for side, role in SIDES.items():
                path = Path(paths[side])
                check(path == Path("tasks") / task / f"{role}.cpp", f"{task}: {side} manifest path")
                source = (dataset / path).read_bytes()
                digest = sha(source)
                check(
                    digest == passport["sha256"][side] == source_run[f"{side}_sha256"],
                    f"{task}: {role} digest",
                )
                check(
                    (run / "original" / task / f"{side}.cpp").read_bytes() == source,
                    f"{task}: compiled bytes differ",
                )
                line[f"{role}_source"] = source.decode("utf-8")
                logs = compile_logs(run, task, side, digest, metadata["profiles"])
                line[f"{role}_compile_logs"] = logs
                counts[role].update(record["status"] for record in logs)
                operations.update(record["type"] for record in logs)
                entry[f"{role}_path"] = path.as_posix()
                entry[f"{role}_sha256"] = digest
            encoded = (json.dumps(line, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
            entry["row_sha256_including_lf"] = sha(encoded)
            index_rows.append(entry)
            output.write(encoded)
    combined = counts["reference"] + counts["incorrect"]
    check(
        completion["records"] == sum(combined.values()) and completion["statuses"] == combined,
        "completion.json differs from the raw matrix",
    )
    shutil.copyfile(dataset / LICENSE, out / LICENSE)
    artifact_files = [DATA, DATA + ".gz", LICENSE]
    with (out / DATA).open("rb") as source, (out / (DATA + ".gz")).open("wb") as output:
        with gzip.GzipFile(filename="", mode="wb", mtime=0, fileobj=output) as compressed:
            shutil.copyfileobj(source, compressed)
    index = {
        "dataset": provenance["dataset"],
        "release": provenance["release"],
        "license_file": LICENSE,
        "license_text": (out / LICENSE).read_bytes().decode("utf-8"),
        "run": run.name,
        "input_sha256": {
            "dataset_manifest": file_sha(dataset / "manifest.json"),
            "dataset_provenance": file_sha(dataset / "provenance.json"),
            "capture_manifest": file_sha(run / "manifest.json"),
            "capture_metadata": file_sha(run / "metadata.json"),
        },
        "run_metadata": metadata,
        "phase_metadata": {path: read_json(run / path) for path in metadata.get("phase_metadata", [])},
        "completion": completion,
        "row_count": len(tasks),
        "profiles_per_source": len(profiles),
        "record_count": sum(combined.values()),
        "operation_counts": operations,
        "status_counts": counts,
        "files": {
            name: {"bytes": (out / name).stat().st_size, "sha256": file_sha(out / name)}
            for name in artifact_files
        },
        "rows": index_rows,
    }
    (out / INDEX).write_text(json.dumps(index, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    verify(out)
    return [*artifact_files, INDEX]


def verify(out):
    """Independently read back the package; also works without the original run."""
    index = read_json(out / INDEX)
    for name, expected in index["files"].items():
        path = out / name
        check(
            path.stat().st_size == expected["bytes"] and file_sha(path) == expected["sha256"],
            f"{name}: integrity",
        )
    profiles = [profile["name"] for profile in index["run_metadata"]["profiles"]]
    rows = index["rows"]
    check(
        len({entry["task"] for entry in rows}) == len(rows) == index["row_count"] == 50, "index: task count"
    )
    counts = {role: Counter() for role in SIDES.values()}
    operations = Counter()
    with (out / DATA).open("rb") as stream:
        for row, entry in enumerate(rows, 1):
            encoded = stream.readline()
            check(
                entry["row"] == row and sha(encoded) == entry["row_sha256_including_lf"],
                f"row {row}: integrity",
            )
            line = json.loads(encoded)
            check(tuple(line) == KEYS, f"row {row}: expected exactly four ordered fields")
            for side, role in SIDES.items():
                digest = sha(line[f"{role}_source"].encode("utf-8"))
                check(digest == entry[f"{role}_sha256"], f"row {row}: {role} source")
                logs = line[f"{role}_compile_logs"]
                check([log["profile"] for log in logs] == profiles, f"row {row}: {role} profile order")
                for log in logs:
                    identity = (log["task"], log["source_sha256"], log["side"])
                    check(identity == (entry["task"], digest, side), f"row {row}: mismatched log")
                    counts[role][log["status"]] += 1
                    operations[log["type"]] += 1
        check(not stream.read(1), "extra JSONL rows")
    check(counts == index["status_counts"], "index: status counts")
    check(operations == index["operation_counts"], "index: operation counts")
    check(
        index["profiles_per_source"] == len(profiles) and index["record_count"] == 100 * len(profiles),
        "index: matrix size",
    )
    if DATA + ".gz" in index["files"]:
        digest = hashlib.sha256()
        with gzip.open(out / (DATA + ".gz"), "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        check(digest.hexdigest() == index["files"][DATA]["sha256"], "compressed JSONL differs")
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, help="TrickyBugs50 directory containing manifest.json")
    parser.add_argument("--run", type=Path, help="raw build capture including metadata.json and original/")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument(
        "--verify", action="store_true", help="verify an existing package without the raw capture"
    )
    args = parser.parse_args()
    if args.verify:
        index = verify(args.out)
    else:
        if not args.dataset or not args.run:
            parser.error("packing requires --dataset and --run")
        args.out.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=args.out) as temporary:
            pending = Path(temporary)
            names = pack(args.dataset, args.run, pending)
            for name in names:
                (pending / name).replace(args.out / name)
        index = read_json(args.out / INDEX)
    print(
        f"Verified {index['row_count']} pairs, {index['record_count']} compiler records; SHA-256 {index['files'][DATA]['sha256']}"
    )


if __name__ == "__main__":
    main()
