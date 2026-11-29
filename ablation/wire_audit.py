"""Check literal disclosure against the captured, decoded JSON message stream."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


def strings(tree, depth=0):
    if isinstance(tree, (tuple, list)):
        for item in tree:
            yield from strings(item, depth)
    elif isinstance(tree, dict):
        for item in tree.values():
            yield from strings(item, depth)
    elif isinstance(tree, str):
        yield tree
        if depth < 4 and tree.lstrip().startswith(("{", "[")):
            try:
                item = json.loads(tree)
            except ValueError:
                return
            yield from strings(item, depth+1)


def main():
    parser = argparse.ArgumentParser()
    for name in ("runs", "data", "translations", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    counts = Counter()
    records = []
    for path in sorted(args.runs.glob("*/*/wire/*/request.json")):
        item = json.loads(path.read_bytes())
        task, arm, _, number, _ = path.relative_to(args.runs).parts
        task_dir = args.data / "tasks" / task
        sources = [(task_dir / f).read_text() for f in ("reference.cpp", "incorrect.cpp")]
        statement = ((args.translations / f"{task}.txt") if arm == "ru_translation" else
                     (task_dir / "statement.txt")).read_text()
        messages = item["messages"]
        values = list(strings(messages))
        c = {"model":item.get("model") == "Qwen/Qwen3-Coder-Next", "temperature":item.get("temperature")==0.3,
             "token_ceiling":item.get("max_tokens")==1800}
        first = int(number) == 1
        expected = arm not in ("basic_agent", "no_fewshot", "direct_multi")
        if first:
            c["examples"] = ("# Synthetic examples of input generation" in messages[0]["content"]) == expected
            c["statement"] = statement in values
            c["tools"] = bool(item.get("tools")) == (arm != "direct_multi")
        for which, code in zip(("reference", "submission"), sources):
            hidden = (arm,which) in (("hidden_reference","reference"),("black_box","submission"))
            if hidden:
                signatures = {line.strip() for line in code.splitlines() if len(line.strip()) >= 30}
                c["no_literal_" + which] = not any(code in v or any(line in v for line in signatures)
                                                   for v in values)
            elif first:
                c[which] = code in values
        errors = [k for k,v in c.items() if not v]
        counts.update({k:1 for k in c})
        records.append(dict(task=task,arm=arm,call=int(number),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                            checks=list(c), failed=errors))
    args.output.write_text(json.dumps({"requests":len(records),"check_counts":dict(counts),
        "failed_requests":sum(bool(r["failed"]) for r in records),
        "method":"ABI: decode message JSON up to depth four; compare exact original statement and visible source in initial request; check absent literal hidden source/lines >=30 chars in every captured request. Does not quantify semantic inference from run feedback.",
        "checks":records},ensure_ascii=False, indent=2)+"\n")

if __name__ == "__main__":
    main()
