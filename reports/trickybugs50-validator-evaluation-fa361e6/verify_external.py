"""Verify export counters and, when supplied, the private inputs, traces and observations."""

import argparse
import json
from pathlib import Path

from external_checks import dataset_tasks, heldout_tasks, load, sha, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    for name in ("run", "dataset", "fixed", "clean"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    rows = [json.loads(line) for line in (args.export / "external-checks.jsonl").read_bytes().splitlines()]
    keys = {(r["task"], r["kind"]) for r in rows}
    assert len(keys) == len(rows) == 100 and {k for _, k in keys} == {"input", "output"}
    assert load(args.export / "external-summary.json") == json.loads(json.dumps(summary(rows)))
    assert all(sum(r["official_expected_count"] for r in rows if r["kind"] == kind) == 161
               for kind in ("input", "output"))
    if not any((args.run, args.dataset, args.fixed, args.clean)):
        return
    if not all((args.run, args.dataset, args.fixed, args.clean)):
        parser.error("supply all four raw-evidence paths for full verification")

    tasks = dataset_tasks(args.dataset)
    official = {r["task"]: pairs for r, pairs in tasks}
    fixed = {r["task"]: pairs[0] for r, pairs in heldout_tasks(tasks, args.fixed)}
    clean = {r["task"]: pairs[0] for r, pairs in heldout_tasks(tasks, args.clean)}
    meta = load(args.run / "metadata.json")
    used = set()
    for row in rows:
        task, kind = row["task"], row["kind"]
        folder = args.run / "results" / task / kind
        result = load(folder / "result.json")
        assert sha((folder / "result.json").read_bytes()) == row["result_sha256"]
        events = (folder / "events.jsonl").read_bytes()
        assert sha(events) == result["trace_sha256"]
        assert not any(json.loads(line)["name"].startswith(("generator.", "sandbox.dispatch"))
                       for line in events.splitlines())
        assert (result["status"], result["statement_sha256"]) == (row["stage_status"], row["statement_sha256"])
        if not row["accepted_attempt"]:
            assert result["status"] != "accepted" and not any(row[k] for k in ("official", "clean_archive", "fixed_archive", "nbsp"))
            continue
        artifact = folder / "accepted-validator.json"
        assert sha(artifact.read_bytes()) == result["artifact_sha256"]
        code_sha256 = sha(load(artifact)["code"].encode())
        assert row["accepted_attempt"] == 1 + result["accepted_iteration"]
        assert len(row["official"]) == len(official[task])
        selected = list(zip(row["official"], official[task], strict=True))
        selected.extend(((row["fixed_archive"], fixed[task]), (row["clean_archive"], clean[task])))
        eligible = (kind == "input" and row["fixed_archive"]["status"] == "accept" and b" " in fixed[task][0])
        assert (row["nbsp"] is not None) == eligible
        if eligible:
            selected.append((row["nbsp"], (fixed[task][0].replace(b" ", b"\xc2\xa0", 1), b"")))
        for observation, (stdin, stdout) in selected:
            identity = {"code_sha256": code_sha256, "stdin_sha256": sha(stdin),
                        "stdout_sha256": None if kind == "input" else sha(stdout)}
            name = sha(json.dumps(identity, sort_keys=True).encode()) + ".json"
            raw = args.run / "external-evidence" / task / kind / name
            checked = load(raw)
            assert all(observation[k] == v for k, v in identity.items())
            assert checked["arguments"] == identity and observation["observation_sha256"] == sha(raw.read_bytes())
            result = checked["result"]
            assert (observation["container"], observation["status"]) == (result["observation"]["container"], result["status"])
            assert result["observation"]["image_id"] == meta["image"]
            assert result["observation"]["phase"] == ("validator_input" if kind == "input" else "validator")
            used.add(raw)
    assert used == set((args.run / "external-evidence").glob("*/*/*.json"))
    print(f"Verified 100 role traces and {len(used)} distinct sandbox observations")


if __name__ == "__main__":
    main()
