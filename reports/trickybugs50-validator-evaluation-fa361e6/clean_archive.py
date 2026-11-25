"""Keep the fixed archive case unless a fresh review used its stdin token sequence."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from v2.contracts import response_object
from v2.provider import ResponseError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trickybugs50-validator-evaluation"))
from check_official_samples import dataset_tasks, heldout_tasks, load, sha
from select_base_cases import CAP, archive_pairs, review_inputs


def fingerprint(stdin):
    return sha(b" ".join(stdin.split()))


def review_hashes(run, task):
    used = {sha(b" ".join(tokens)) for tokens in review_inputs(run, task)}
    for kind in ("input", "output"):
        for line in (run / "results" / task / kind / "events.jsonl").read_bytes().splitlines():
            event = json.loads(line)
            if event["name"] != "evaluator.review":
                continue
            response = event.get("output", {}).get("response")
            if not isinstance(response, str):
                continue
            try:
                obj, _ = response_object(response)
            except ResponseError:
                continue
            fixtures = obj.get("fixtures")
            if isinstance(fixtures, dict):
                for f in fixtures.values():
                    if isinstance(f, dict) and isinstance(f.get("stdin"), str):
                        used.add(fingerprint(f["stdin"].encode()))
    return used


def select(dataset, run, fixed, archive, output):
    manifest = load(fixed / "manifest.json")
    tasks = dataset_tasks(dataset)
    fixed_data = {row["task"]: pairs[0] for row, pairs in heldout_tasks(tasks, fixed)}
    index = {r["task"]: r for r in manifest["pairs"]}
    exclusions = {r["task"]: review_hashes(run, r["task"]) | {fingerprint(i) for i, _ in pairs}
                  for r, pairs in tasks}
    overlaps = {r["task"]: r["trickybugs_id"] for r, _ in tasks
                if fingerprint(fixed_data[r["task"]][0]) in exclusions[r["task"]]}
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        archive_data = {}
        if overlaps:
            with archive.open("rb") as stream:
                archive_md5 = hashlib.file_digest(stream, "md5").hexdigest()
            if archive_md5 != manifest["archive_md5"]:
                raise ValueError("release archive digest changed")
            archive_data, _ = archive_pairs(archive, set(overlaps.values()), Path(temp))
        rows = []
        for row, _ in tasks:
            task = row["task"]
            stdin, stdout = fixed_data[task]
            old_case = case = index[task]["release_case"]
            if task in overlaps:
                ranked = []
                for (problem, name), pair in archive_data.items():
                    if problem != overlaps[task] or set(pair) != {".in", ".out"}:
                        continue
                    if fingerprint(pair[".in"].read_bytes()) in exclusions[task]:
                        continue
                    size = max(p.stat().st_size for p in pair.values())
                    ranked.append((0 if size <= CAP else size, sha(f"validator50-v1/{problem}/{name}".encode()),
                                   name, pair))
                if not ranked:
                    raise ValueError(f"no clean archive pair for {task}")
                _, _, name, pair = min(ranked, key=lambda v: v[:3])
                stdin, stdout = pair[".in"].read_bytes(), pair[".out"].read_bytes()
                case = f"problems/{overlaps[task]}/original_test_cases/{name}"
            if fingerprint(stdin) in exclusions[task]:
                raise ValueError(f"selected a previously seen input for {task}")
            folder = output / task
            folder.mkdir(exist_ok=True)
            (folder / "stdin").write_bytes(stdin)
            (folder / "stdout").write_bytes(stdout)
            rows.append({"task": task, "release_case": case, "fixed_release_case": old_case,
                         "replaced": task in overlaps, "input_sha256": sha(stdin), "output_sha256": sha(stdout)})
    clean = {"fixed_manifest_sha256": sha((fixed / "manifest.json").read_bytes()), "release": manifest["release"],
             "archive_md5": manifest["archive_md5"], "replacements": sorted(overlaps), "pairs": rows}
    (output / "manifest.json").write_text(json.dumps(clean, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "run", "fixed", "archive", "output"):
        parser.add_argument(name, type=Path)
    select(**vars(parser.parse_args()))
