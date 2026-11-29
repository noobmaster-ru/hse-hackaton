"""Re-audit captured finite contest inputs. Offline only; ignore all non-study directories."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import sys


def load(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def hashbytes(value):
    return hashlib.sha256(value).hexdigest()


def parse_stdin(raw):
    try:
        item = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return item.get("stdin") if isinstance(item, dict) and set(item) == {"stdin"} else None


def inventory(folder, result):
    records = {}
    observed = {}
    coverage = Counter()

    def add(value, origin):
        if not isinstance(value, str):
            coverage["malformed_proposals"] += 1
            return None
        try:
            data = value.encode("utf-8")
        except UnicodeEncodeError:
            coverage["malformed_proposals"] += 1
            return None
        key = hashbytes(data)
        record = records.setdefault(key, {"bytes": data, "origins": []})
        record["origins"].append(origin)
        return key

    is_direct = result["arm"] == "direct_multi"
    for key, decision in result["outcomes"].items():
        if is_direct:
            response = load(folder / "wire" / f"{int(key):03}" / "response.json")
            value = parse_stdin(response["choices"][0]["message"]["content"])
            if value is None:
                if decision != "parse_error":
                    raise ValueError("direct replay path lacks original input")
                coverage["direct_parse_errors"] += 1
                continue
            origin = dict(kind="direct", call=int(key), artifact=key)
        elif key.startswith("rejected-"):
            path = folder / "search/domain_rejected" / (key.split("-", 1)[1] + ".json")
            item = load(path)
            value = item["stdin"]
            origin = dict(kind="domain_rejected", call=(item["origin"] or {}).get("call_id"), artifact=key)
        else:
            base = folder / "search/observations" / key
            value = (base / "input.txt").read_bytes().decode("utf-8")
            origin = dict(kind="executed", call=(load(base / "origin.json")["call_origin"] or {}).get("call_id"),
                          artifact=key)
        digest = add(value, origin)
        if digest is not None:
            if digest in observed and observed[digest] != decision:
                raise ValueError("contradictory replay outcomes for identical input")
            observed[digest] = decision

    for manifest in sorted(folder.glob("search/helpers/*/manifest.json")):
        settings = load(manifest)
        if settings.get("entries") != ["generate"]:
            continue
        record = manifest.parent / "1"
        if not (record / "execution.json").exists():
            coverage["generator_missing_execution"] += 1
            continue
        execution = load(record / "execution.json")
        if execution.get("status") != "success" or any(execution.get(k) for k in (
                "stdout_truncated","capture_incomplete","stderr_truncated")):
            coverage["generator_failed_or_truncated"] += 1
            continue
        try:
            raw = (record / "stdout").read_bytes()
            if len(raw) > settings["json_stdout_bytes"]:
                raise ValueError()
            values = json.loads(raw)
            if not isinstance(values, list) or len(values) > settings["parameters"]["count"] or any(
                    not isinstance(v, str) for v in values):
                raise ValueError()
        except (OSError, ValueError, RecursionError):
            coverage["generator_invalid_or_unreadable_output"] += 1
            continue
        coverage["generator_lists"] += 1
        coverage["generator_elements"] += len(values)
        for index, value in enumerate(values):
            add(value, {"kind":"generator", "call":settings["origin"]["call_id"],
                        "artifact":str(manifest.parent.relative_to(folder)), "index":index})

    for path in sorted(folder.glob("search/agent/calls/*/tool-*.json")):
        item = load(path)
        if item.get("name") != "test_input":
            continue
        if item.get("result", {}).get("status") in ("invalid_request","argument_error","tool_error"):
            coverage["direct_tool_invalid_request"] += 1
            continue
        arguments = item["arguments"]
        value = (arguments.get("stdin") if isinstance(arguments, dict) and set(arguments) == {"stdin"} else
                 parse_stdin(arguments))
        add(value, {"kind":"test_input", "call":item["call_id"], "artifact":str(path.relative_to(folder))})
        coverage["direct_tool_records"] += 1
    return records, observed, coverage


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("ablation", "run", "manifest", "data", "translations", "out"):
        p.add_argument("--"+key, type=Path, required=True)
    p.add_argument("--dry-source", action="store_true")
    args = p.parse_args()
    os.umask(0o077)
    sys.path.insert(0, str(args.ablation.resolve()))
    import study
    manifest = load(args.manifest)
    rows = []
    for task, arm in study.plan():
        folder = args.run / task / arm
        file = folder / "result.json"
        row = dict(task=task, arm=arm, status="not_finished")
        rows.append(row)
        if not file.is_file():
            continue
        result = load(file)
        if result["task"] != task or result["arm"] != arm:
            raise ValueError("row identity mismatch")
        records, old, counts = inventory(folder, result)
        private = args.out / task / arm
        extra = sorted(records.keys() - old.keys())
        statuses = dict(old)
        row.update(status="dry_source" if args.dry_source else "audited", unique_all=len(records),
                   primary_unique=len(old), additional_unique=len(extra), primary_oracle="accepted" in old.values(),
                   direct_one_oracle=(result["outcomes"].get("1") == "accepted") if arm == "direct_multi" else None,
                   source_counts=dict(counts))
        if args.dry_source:
            continue
        programs = study.taskset(args.data, manifest, task, args.translations, arm)
        cfg = study.study_config(arm)
        if load(folder / "effective.json")["config"] != cfg:
            raise ValueError("supplement config differs from frozen search")
        for index in range(0, len(extra), 12):
            keys = extra[index:index+12]
            cache_path = private / "chunks" / ("-".join([str(index),keys[0][:12]]) + ".json")
            if cache_path.exists():
                outcomes = load(cache_path)
                if set(outcomes) != set(keys):
                    raise ValueError("cached supplement keys differ")
            else:
                batch = {k:records[k]["bytes"] for k in keys}
                outcomes = study.replay(programs, cfg, private / "replay" / str(index), batch)
                save(cache_path, outcomes)
            statuses.update(outcomes)
        if statuses.keys() != records.keys():
            raise ValueError("incomplete candidate coverage")
        save(private / "index.json", {k:{"origins":v["origins"],"bytes":len(v["bytes"]),
             "primary":k in old,"outcome":statuses[k]} for k,v in records.items()})
        confirmed = [k for k, outcome in statuses.items() if outcome == "accepted"]
        calls = [o["call"] for k in confirmed for o in records[k]["origins"] if o.get("call") is not None]
        row.update(additional_outcomes=dict(Counter(statuses[k] for k in extra)),
                   all_outcomes=dict(Counter(statuses.values())), independently_classified=len(statuses),
                   semantic_decisions=sum(status in ("semantic_match","accepted") for status in statuses.values()),
                   all_generated_oracle=bool(confirmed), first_accepted_origin_call=min(calls, default=None))
        print(task, arm, len(old), len(extra), bool(confirmed), flush=True)
    summary = dict(definition="Independent retrospective replay of all complete successful generator arrays and handled literal test_input, deduplicated by exact input bytes in each arm; includes the original replay corpus. Primary metric remains frozen. Direct one is the first direct_multi attempt. Malformed or failed tool outputs counted separately. Unknown outcomes retained.",
                   dry_source=args.dry_source, rows=rows)
    save(args.out / ("dry_source.json" if args.dry_source else "aggregates.json"), summary)
    print("finished",sum(r["status"] != "not_finished" for r in rows),
          "additional_unique",sum(r.get("additional_unique",0) for r in rows), flush=True)


if __name__ == "__main__":
    main()
