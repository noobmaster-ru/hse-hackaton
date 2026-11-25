"""Select one existing TrickyBugs original judge case per task for validator checks."""

import argparse
import hashlib
import json
import re
import shutil
import tarfile
import tempfile
import zipfile
from collections import defaultdict
from itertools import islice
from pathlib import Path, PurePosixPath


CAP = 32 * 1024
SAMPLE = re.compile(rb"^Sample Input (\d+)\r?\n(.*?)^Sample Output \1\r?$", re.M | re.S)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def archive_pairs(archive, identifiers, spool):
    cases = defaultdict(dict)
    members = defaultdict(set)
    with zipfile.ZipFile(archive) as zip_file, zip_file.open("problems.tar.gz") as compressed:
        with tarfile.open(fileobj=compressed, mode="r|gz") as tar:
            for item in tar:
                path = PurePosixPath(item.name)
                if not item.isfile() or len(path.parts) != 4:
                    continue
                prefix, problem, directory, _ = path.parts
                if prefix != "problems" or problem not in identifiers or directory != "original_test_cases":
                    continue
                if path.suffix not in {".in", ".out"}:
                    continue
                members[problem, path.suffix].add(path.stem)
                key = problem, path.stem
                if path.suffix in cases[key]:
                    raise ValueError(f"duplicate archive member: {path}")
                target = spool / problem / path.name
                target.parent.mkdir(exist_ok=True)
                with target.open("xb") as stream:
                    shutil.copyfileobj(tar.extractfile(item), stream)
                cases[key][path.suffix] = target
    return cases, members


def review_inputs(run, task):
    inputs = set()
    for kind in ("input", "output"):
        folder = run / "results" / task / kind
        result = json.loads((folder / "result.json").read_bytes())
        events = (folder / "events.jsonl").read_bytes()
        if sha(events) != result["trace_sha256"]:
            raise ValueError(f"trace mismatch for {task}/{kind}")
        for line in events.splitlines():
            event = json.loads(line)
            if event["name"] == "validator.fixture":
                fixture = event["input"]["fixture"]
            elif event["name"] == "validator.fixture_label":
                fixture = event["output"]["fixture"]
            else:
                continue
            inputs.add(tuple(fixture["stdin"].encode().split()))
    return inputs


def select(dataset, archive, run, out, spool):
    provenance = json.loads((dataset / "provenance.json").read_bytes())
    digest = hashlib.md5()
    with archive.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != provenance["archive_md5"]:
        raise ValueError("release archive MD5 differs from dataset provenance")
    cases, members = archive_pairs(archive, {row["trickybugs_id"] for row in provenance["pairs"]}, spool)
    rows = []
    out.mkdir(parents=True, exist_ok=True)
    for entry in provenance["pairs"]:
        task, problem = entry["task"], entry["trickybugs_id"]
        statement = (dataset / "tasks" / task / "statement.txt").read_bytes()
        samples = SAMPLE.findall(statement)
        if sha(statement) != entry["sha256"]["statement"] or len(samples) != entry["sample_pairs"]:
            raise ValueError(f"statement or sample count mismatch for {task}")
        sample_inputs = {tuple(text.split()) for _, text in samples}
        excluded = sample_inputs | review_inputs(run, task)
        max_tokens = max(map(len, excluded))
        available = members[problem, ".in"] & members[problem, ".out"]
        if len(available) != entry["base_test_evidence"]["original_input_output_pairs"]:
            raise ValueError(f"original judge case count mismatch for {task}")
        candidates = []
        for name in sorted(available):
            pair = cases.get((problem, name), {})
            text = pair[".in"].read_bytes()
            first_tokens = tuple(m[0] for m in islice(re.finditer(rb"\S+", text), max_tokens + 1))
            if first_tokens in excluded:
                continue
            size = max(p.stat().st_size for p in pair.values())
            key = sha(f"validator50-v1/{problem}/{name}".encode())
            candidates.append((0 if size <= CAP else size, key, name, pair))
        if not candidates:
            raise ValueError(f"no original judge pair distinct from samples and fixtures for {task}")
        _, _, name, paths = min(candidates, key=lambda candidate: candidate[:3])
        pair = {suffix: path.read_bytes() for suffix, path in paths.items()}
        directory = out / task
        directory.mkdir(exist_ok=True)
        (directory / "stdin").write_bytes(pair[".in"])
        (directory / "stdout").write_bytes(pair[".out"])
        rows.append(dict(task=task, release_case=f"problems/{problem}/original_test_cases/{name}",
                         original_pairs=len(available), distinct_from_samples_and_fixtures=len(candidates),
                         input_bytes=len(pair[".in"]), output_bytes=len(pair[".out"]),
                         input_sha256=sha(pair[".in"]), output_sha256=sha(pair[".out"])))
    manifest = dict(release=provenance["release"], archive_md5=digest.hexdigest(),
                    preferred_max_bytes_per_stream=CAP, pairs=rows)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Selected {len(rows)} original judge pairs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("run", type=Path, help="completed run containing both roles' fixture traces")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        select(args.dataset, args.archive, args.run, args.output, Path(temp))
