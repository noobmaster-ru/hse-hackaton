"""Load frozen 1x tasks or a self-contained UTF-8 custom problem JSON."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
import zipfile


REVISION = "96c850540fade31d384a25766461e0da6b08f5fc"
SHARD = "ccplus_1x/part-00000-of-00020.parquet"
SHARD_SHA256 = "4501a6ab694177803a90d03089f8082f8664dc62905a7961842335a514d5db79"
DATASET = "ByteDance-Seed/Code-Contests-Plus"
URL = f"https://huggingface.co/datasets/{DATASET}/resolve/{REVISION}/{SHARD}"
MANIFEST = Path(__file__).with_name("manifest.json")
PILOT_SIZE = 50
IO_BYTES = 262144
NCORRECT = 2
NINCORRECT = 2
STANDARDS = {"c++11", "c++14", "c++17", "c++20", "c++23", "gnu++11",
             "gnu++14", "gnu++17", "gnu++20", "gnu++23"}


def digest(code):
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _cpp(submissions):
    return {digest(s["code"]): s["code"] for s in submissions
            if s["language"] == "cpp" and s["code"] and s["code"].strip()}


def _select(row):
    correct = _cpp(row["correct_submissions"])
    incorrect = _cpp(row["incorrect_submissions"])
    ambiguous = correct.keys() & incorrect.keys()
    good = sorted(correct.keys() - ambiguous)
    bad = sorted(incorrect.keys() - ambiguous)
    if len(good) < NCORRECT + 1 or len(bad) < NINCORRECT:
        return None
    def records(codes, ids):
        return [{"id": sid, "code": codes[sid]} for sid in ids]
    return {
        "reference": correct[good[0]],
        "correct": records(correct, good[1:1 + NCORRECT]),
        "incorrect": records(incorrect, bad[:NINCORRECT]),
    }


def _eligible(row):
    if any(not row.get(key) for key in ("source", "id", "title", "description",
                                         "validator", "checker", "test_cases")):
        return False
    return all(isinstance(t.get(k), str) and len(t[k].encode("utf-8")) <= IO_BYTES
               for t in row["test_cases"] for k in ("input", "output"))


def _entry(idx, row, selected):
    payload = _encode(_task(row, selected))
    return {
        "row": idx, "id": row["id"], "source": row["source"], "title": row["title"],
        "tests": len(row["test_cases"]), "checker_sha256": digest(row["checker"]),
        "validator_sha256": digest(row["validator"]), "reference": digest(selected["reference"]),
        "correct": [s["id"] for s in selected["correct"]],
        "incorrect": [s["id"] for s in selected["incorrect"]],
        "task_bytes": len(payload), "task_sha256": hashlib.sha256(payload).hexdigest(),
    }


def _task(row, selected):
    return {
        "id": row["id"], "source": row["source"], "title": row["title"],
        "description": row["description"], "standard": "c++17",
        "validator": row["validator"], "checker": row["checker"],
        "generator": row["generator"], "generator_cmd": row["generator_cmd"],
        "tests": row["test_cases"], "time_limit_ms": row["time_limit"],
        "memory_limit_mb": row["memory_limit"], **selected,
    }


def _encode(task):
    return json.dumps(task, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _read(path, wanted=None):
    # Never load the complete split into RAM or execute generator_cmd as shell.
    import pyarrow.parquet as pq
    with Path(path).open("rb") as src:
        sha = hashlib.sha256()
        for chunk in iter(lambda: src.read(4 << 20), b""):
            sha.update(chunk)
        if sha.hexdigest() != SHARD_SHA256:
            raise ValueError(f"1x shard SHA256 mismatch ({sha.hexdigest()})")
        src.seek(0)
        parquet = pq.ParquetFile(src)
        start = 0
        for group in range(parquet.num_row_groups):
            end = start + parquet.metadata.row_group(group).num_rows
            if wanted is None or any(start <= i < end for i in wanted):
                for idx, batch in enumerate(parquet.iter_batches(
                        batch_size=1, row_groups=[group], use_threads=False), start=start):
                    if wanted is None or idx in wanted:
                        yield idx, batch.to_pylist()[0]
            start = end


def build_manifest(shard):
    tasks = []
    used = set()
    for idx, row in _read(shard):
        if row["id"] in used or not _eligible(row):
            continue
        selected = _select(row)
        if selected is None:
            continue
        tasks.append(_entry(idx, row, selected))
        used.add(row["id"])
        if len(tasks) == PILOT_SIZE:
            break
    if len(tasks) != PILOT_SIZE:
        raise ValueError(f"only {len(tasks)} eligible tasks in shard")
    return {
        "dataset": DATASET, "revision": REVISION, "config": "1x", "split": "train",
        "shard": SHARD, "shard_sha256": SHARD_SHA256, "url": URL,
        "selection": "First eligible unique IDs in shard order. Supplied validator and checker, "
                     "nonempty stored tests, UTF-8 input/output at most 256 KiB each. "
                     "Distinct C++ sources sorted by SHA256 after removing label conflicts. "
                     "First correct source reserved as reference, then two correct and two incorrect.",
        "tasks": tasks,
    }


def _manifest_rows(manifest_path):
    manifest = json.loads(Path(manifest_path or MANIFEST).read_text(encoding="utf-8"))
    tasks = manifest["tasks"]
    if any(manifest[k] != v for k, v in (("revision", REVISION), ("config", "1x"),
            ("shard_sha256", SHARD_SHA256), ("dataset", DATASET), ("shard", SHARD),
            ("split", "train"))):
        raise ValueError("manifest does not identify the pinned dataset")
    wanted = {t["row"]: t for t in tasks}
    if len(tasks) != PILOT_SIZE or len(wanted) != PILOT_SIZE or len({t["id"] for t in tasks}) != PILOT_SIZE:
        raise ValueError("manifest requires 50 distinct rows and task IDs")
    if any(type(idx) is not int or idx < 0 for idx in wanted):
        raise ValueError("invalid manifest row index")
    return wanted


def iter_pilot(shard, manifest_path=None):
    wanted = _manifest_rows(manifest_path)
    seen = set()
    for idx, row in _read(shard, wanted):
        selected = _select(row)
        if selected is None or not _eligible(row) or _entry(idx, row, selected) != wanted[idx]:
            raise ValueError(f"pinned task mismatch at row {idx}")
        seen.add(idx)
        yield _task(row, selected)
    if seen != wanted.keys():
        raise ValueError("manifest points outside the pinned shard")


def pack(shard, archive, manifest_path=None):
    """Pack only selected sources and original tests. Never include credentials."""
    wanted = _manifest_rows(manifest_path)
    archive = Path(archive)
    with NamedTemporaryFile(dir=archive.parent, suffix=".zip", delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as out:
            for idx, task in zip(sorted(wanted), iter_pilot(shard, manifest_path), strict=True):
                item = zipfile.ZipInfo(f"{idx}.json", (1980, 1, 1, 0, 0, 0))
                item.compress_type = zipfile.ZIP_DEFLATED
                out.writestr(item, _encode(task))
        temporary.replace(archive)
    finally:
        temporary.unlink(missing_ok=True)


def iter_bundle(path=None, manifest_path=None):
    wanted = _manifest_rows(manifest_path)
    with zipfile.ZipFile(path or MANIFEST.with_name("pilot-1x.zip")) as archive:
        if sorted(archive.namelist()) != sorted(f"{i}.json" for i in wanted):
            raise ValueError("bundle must contain exactly the 50 manifest members")
        for idx, expected in wanted.items():
            item = archive.getinfo(f"{idx}.json")
            if item.file_size != expected["task_bytes"]:
                raise ValueError(f"bundle size mismatch at row {idx}")
            payload = archive.read(item)
            if hashlib.sha256(payload).hexdigest() != expected["task_sha256"]:
                raise ValueError(f"bundle content mismatch at row {idx}")
            task = json.loads(payload)
            yield task


def load_custom(path):
    task = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("id", "description", "validator", "reference"):
        if not isinstance(task.get(key), str) or not task[key].strip():
            raise ValueError(f"missing {key}")
    task.setdefault("standard", "c++17")
    task.setdefault("checker", None)
    if task["standard"] not in STANDARDS:
        raise ValueError("unsupported C++ standard")
    if task["checker"] is not None and (not isinstance(task["checker"], str) or not task["checker"].strip()):
        raise ValueError("checker must be null or C++ source")
    for key, default in (("time_limit_ms", 2000), ("memory_limit_mb", 256)):
        task.setdefault(key, default)
        if type(task[key]) is not int or task[key] <= 0:
            raise ValueError(f"invalid {key}")
    tests = task.get("tests")
    if not isinstance(tests, list) or not tests or any(
            not isinstance(t, dict) or not all(isinstance(t.get(k), str) for k in ("input", "output"))
            for t in tests):
        raise ValueError("tests must include input and output strings")
    codes = {digest(task["reference"])}
    ids = set()
    for key in ("correct", "incorrect"):
        entries = task.setdefault(key, [])
        if not isinstance(entries, list):
            raise ValueError(f"invalid {key} list")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("code"), str) or not entry["code"].strip():
                raise ValueError("missing C++ source")
            sha = digest(entry["code"])
            sid = entry.setdefault("id", sha)
            if not isinstance(sid, str) or not sid or sid in ids or sha in codes:
                raise ValueError("duplicate or missing submission identity")
            ids.add(sid)
            codes.add(sha)
    return task


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build a 50-task manifest without executing submissions")
    parser.add_argument("shard")
    parser.add_argument("output")
    parser.add_argument("--bundle", help="also write the compact ZIP of selected problems")
    args = parser.parse_args()
    result = build_manifest(args.shard)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.bundle:
        pack(args.shard, args.bundle, args.output)
