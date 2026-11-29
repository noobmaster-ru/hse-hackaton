"""Check actual HSE request bodies and resource limits against the frozen study plan."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from wire_audit import strings

HERE = Path(__file__).resolve().parent
MODEL = "Qwen/Qwen3-Coder-Next"


def mapping(path):
    return json.loads(path.read_bytes())


def source_fields(source_root, translations, row, arm, plan):
    fields = {}
    for name, rel in row["paths"].items():
        raw = (source_root / rel).read_bytes()
        if sha256(raw).hexdigest() != row["sha256"][name]:
            raise ValueError(f"{row['task']}: source revision mismatch")
        fields[name] = raw.decode("utf-8")
    if arm == "ru_translation":
        raw = (translations / (row["task"]+".txt")).read_bytes()
        if sha256(raw).hexdigest() != plan["translations"][row["task"]]:
            raise ValueError("translation revision mismatch")
        fields["statement"] = raw.decode("utf-8")
    return fields


def check_request(payload, arm, fields, *, initial, signature):
    messages = payload["messages"]
    first = messages[0]["content"]
    values = list(strings(messages))
    direct = arm == "direct_multi"
    result = dict(model=payload.get("model")==MODEL, temperature=payload.get("temperature")==0.3,
                  max_tokens=payload.get("max_tokens")==8192)
    examples_allowed = arm not in {"basic_agent","no_fewshot","direct_multi"}
    if initial or not examples_allowed:
        result["examples"] = (signature in first) == examples_allowed
    if initial or direct:
        result["tools"] = bool(payload.get("tools")) != direct
        result["statement"] = fields["statement"] in values
    for name in ("reference","submission"):
        code = fields[name]
        visible = fields["reference" if name == "submission" else "submission"]
        hidden = (arm,name) in {("hidden_reference","reference"),("black_box","submission")}
        if hidden:
            fragments = {line.strip() for line in code.splitlines() if len(line.strip()) >= 30 and line.strip() not in visible}
            result[name+"_hidden"] = not any(code in value or any(line in value for line in fragments) for value in values)
            if initial:
                result[name+"_placeholder"] = any("[withheld]" == v for v in values)
        elif initial or direct:
            result[name+"_visible"] = code in values
    if direct:
        result["no_feedback"] = [m.get("role") for m in messages] == ["system","user"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for param in ("out","data","translations","report"):
        parser.add_argument("--"+param, required=True, type=Path)
    args=parser.parse_args()
    rows = {x["task"]:x for x in mapping(HERE/"rerun_sample.json")["pairs"]}
    plan = mapping(HERE/"rerun_plan.json")
    signature = (HERE.parent/"hse-agent-v3/harness/prompts/search-few-shots.md").read_text().splitlines()[0]
    checks, details, arm_counts = Counter(), [], Counter()
    reference_direct = {}
    for path in sorted(args.out.glob("*/*/wire/*/request.json")):
        task, arm, _, n, _ = path.relative_to(args.out).parts
        if task not in rows:
            continue
        folder=path.parents[2]
        meta_path=folder/"search/agent/calls"/n/"metadata.json"
        meta=mapping(meta_path) if meta_path.is_file() else {}
        initial = int(n)==1 or meta.get("first_search_in_episode",False)
        fields = source_fields(args.data, args.translations, rows[task], arm, plan)
        raw=path.read_bytes()
        payload=json.loads(raw)
        tests=check_request(payload,arm,fields,initial=initial,signature=signature)
        if arm=="direct_multi":
            original=reference_direct.setdefault(task,payload)
            tests["identical_independent_attempt"]=original==payload
        arm_counts[(task,arm)] += 1
        tests["per_pair_call_ceiling"] = int(n) <= plan["calls"]
        tests["route_config"] = mapping(folder/"effective.json")["config"]["model"]["provider"] == "hse"
        checks.update(tests.keys())
        details.append(dict(task=task,arm=arm,call=int(n),sha256=sha256(raw).hexdigest(),
                            failures=sorted(key for key,ok in tests.items() if not ok)))
    data=dict(requests=len(details), arms=len(arm_counts), failed=sum(bool(r["failures"]) for r in details),
              checks=dict(checks), rows=details,
              method="Captured JSON bodies. Initial messages checked for exact source and statement, all requests for withheld source text and distinct hidden lines >=30 chars after nested JSON decoding. Direct attempts compared across each task; search truncation and inference from execution feedback are separate concerns.")
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n")


if __name__ == "__main__":
    main()
