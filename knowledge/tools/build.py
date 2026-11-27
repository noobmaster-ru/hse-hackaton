"""Deterministically merge completed source shards into a local JSONL snapshot."""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from split import problem_key

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("codehacks", "openr1", "tricky")
LAYERS = ("cases", "patterns", "recipes")
TAG_ALIASES = {"string":"strings","graph":"graphs","dp":"dynamic_programming"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def rows(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def save(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)+"\n",
                    encoding="utf-8", newline="\n")


def save_rows(path, records):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for row in sorted(records, key=lambda r: r["id"]):
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",",":"))+"\n")


def unique(items):
    values = {json.dumps(x, ensure_ascii=False, sort_keys=True):x for x in items}
    return [values[key] for key in sorted(values)]


def verified(test):
    return (test.get("input_validity_status")=="validated"
            and test.get("verification_status")=="locally_reproduced"
            and test.get("failure_mode")=="WA"
            and test.get("expected_output_status")=="independent_oracle"
            and isinstance(test.get("actual_stdout"), str)
            and isinstance(test.get("expected_stdout"), str)
            and test["actual_stdout"].split()!=test["expected_stdout"].split()
            and bool(test.get("runtime_config")))


def is_verified(case):
    return any(verified(t) for t in case["counterexamples"])


def provenance_source(case):
    return sorted({p["source_id"] for p in case["provenance"]})


def canonical_aliases(inventory):
    candidates=defaultdict(set)
    for canonical, aliases in inventory["aliases"].items():
        for alias in aliases:
            candidates[problem_key("codeforces:"+alias)].add(canonical)
    return {key:"codeforces:"+next(iter(vals)) for key,vals in candidates.items() if len(vals)==1}


def merge_cases(raw, aliases):
    cases={}
    owners={}
    remaps={}
    for item in sorted(raw,key=lambda r: r["id"]):
        row=json.loads(json.dumps(item))
        cid=row["id"]
        problem=row["problem"]
        pid=problem["canonical_id"]
        canon=aliases.get(problem_key(pid),pid)
        if canon!=pid:
            problem["aliases"]=sorted(set([*problem.get("aliases",[]),pid]))
            problem["canonical_id"]=canon
        sub=row["submission"]
        # An ID binds the author submission across sources. A hash alone can identify
        # shared text from independent contestants and does not prove a shared defect.
        identity=(canon,sub["id"]) if sub.get("id") else (canon,cid)
        prior=owners.get(identity)
        if prior:
            old=cases[prior]
            same_bug=(not row["pattern_ids"] or not old["pattern_ids"] or set(row["pattern_ids"])==set(old["pattern_ids"]))
            if same_bug and (not sub["sha256"] or not old["submission"]["sha256"] or sub["sha256"]==old["submission"]["sha256"]):
                for key in ("counterexamples","provenance","pattern_ids","recipe_ids"):
                    old[key]=unique(old[key]+row[key])
                for key in ("problem","submission","bug"):
                    for name,value in row[key].items():
                        if value and (not old[key].get(name) or old[key][name]=="unknown"):
                            old[key][name]=value
                if old["reference"]["relation"]=="missing":
                    old["reference"]=row["reference"]
                old["evidence_status"]=min([old["evidence_status"],row["evidence_status"]],
                    key=["locally_reproduced","source_confirmed","verdict_only","hypothesis","unverified","conflicting"].index)
                remaps[cid]=prior
                continue
        if cid in cases:
            raise ValueError(f"Divergent records share ID {cid}")
        owners[identity]=cid
        cases[cid]=row
        row["schema_version"]=1
    return cases,remaps


def proposal_index(work, filename):
    records={}
    for source in SOURCES:
        for row in rows(work/source/filename):
            key=row["id"]
            if key in records and records[key]!=row:
                raise ValueError("Conflicting proposals for "+key)
            records[key]=row
    return records


def build(root, work):
    inventory=load(work/"openr1"/"inventory.json")
    raw=[]
    for source in SOURCES:
        folder=work/source
        done=load(folder/"DONE.json")
        checks=done["sha256"]
        for name in ("cases.jsonl","pattern_proposals.jsonl","recipe_proposals.jsonl","stats.json","errors.jsonl"):
            if checks[name]!=digest(folder/name):
                raise ValueError(f"Shard checksum mismatch: {source}/{name}")
        raw.extend(rows(folder/"cases.jsonl"))
    cases,remaps=merge_cases(raw,canonical_aliases(inventory))
    patterns=proposal_index(work,"pattern_proposals.jsonl")
    recipes=proposal_index(work,"recipe_proposals.jsonl")
    old_id="P-divisibility-is-not-square"
    new_id="P-rounded-root-omits-power-equality"
    if old_id in patterns and new_id in patterns:
        previous=patterns.pop(old_id)
        merged=patterns[new_id]
        merged.update(name="Divisibility by an estimated root is mistaken for an exact power",
                      description="A root estimate can divide a candidate or its factors even when raising that estimate to the required degree does not reconstruct the candidate.",
                      wrong_assumption="Divisibility by a root estimate proves exact equality to its power.",
                      preconditions=["The specification requires an exact integer power and non-powers can satisfy the auxiliary divisibility checks."],
                      aliases=sorted(set(merged["aliases"]+[old_id,previous["name"]])),
                      code_signals=unique(merged["code_signals"]+previous["code_signals"]),
                      trigger_conditions=unique(merged["trigger_conditions"]+previous["trigger_conditions"]),
                      problem_tags=unique(merged["problem_tags"]+previous["problem_tags"]),
                      data_structure_tags=unique(merged["data_structure_tags"]+previous["data_structure_tags"]))
        for record in [*cases.values(),*recipes.values()]:
            record["pattern_ids"]=sorted({new_id if v==old_id else v for v in record["pattern_ids"]})
    for record in patterns.values():
        record["algorithm_tags"]=sorted({TAG_ALIASES.get(t,t) for t in record["algorithm_tags"]})
    for records,field in ((patterns,"pattern_ids"),(recipes,"recipe_ids")):
        links=defaultdict(list)
        for cid,row in cases.items():
            for rid in row[field]:
                if rid not in records:
                    raise ValueError(f"Unknown proposal {rid} for {cid}")
                links[rid].append(cid)
        for key,row in records.items():
            row["case_ids"]=sorted(links[key])
            row["schema_version"]=1
    for key,row in patterns.items():
        row["recipe_ids"]=sorted(k for k,r in recipes.items() if key in r["pattern_ids"])
        linked=[cases[c] for c in row["case_ids"]]
        row["support"]={"case_count":len(linked),"verified_case_count":sum(map(is_verified,linked)),
                        "source_confirmed_case_count":sum(c["evidence_status"]=="source_confirmed" for c in linked),
                        "locally_reproduced_case_count":sum(c["evidence_status"]=="locally_reproduced" for c in linked)}
    for layer,records in zip(LAYERS,(cases,patterns,recipes)):
        save_rows(root/(layer+".jsonl"),records.values())
    tags={}
    for field in ("algorithm_tags","problem_tags","data_structure_tags","failure_modes"):
        tags[field]=sorted({v for r in patterns.values() for v in r[field]})
    tags["input_structure_tags"]=sorted({v for r in recipes.values() for v in r["input_structure_tags"]})
    tags["observed_problem_tags"]=sorted({v for r in cases.values() for v in r["problem"]["tags"]})
    save(root/"taxonomy.json",{"schema_version":1,"tags":tags,"algorithm_tag_aliases":TAG_ALIASES,
         "pattern_aliases":{k:v["aliases"] for k,v in patterns.items()}})
    counts={"cases":len(cases),"patterns":len(patterns),"recipes":len(recipes),
            "problems":len({r["problem"]["canonical_id"] for r in cases.values()}),"verified_cases":sum(map(is_verified,cases.values()))}
    groups={}
    for source in ("trickybugs","codehacks","openr1"):
        group=[c for c in cases.values() if source in provenance_source(c)]
        groups[source]={"cases":len(group),"problems":len({c["problem"]["canonical_id"] for c in group}),
            "evidence":Counter(c["evidence_status"] for c in group),"classified":sum(bool(c["pattern_ids"]) for c in group),
            "root_cause":Counter(c["bug"]["root_cause_status"] for c in group)}
    quality={"counts":counts,"test_links":sum(len(c["counterexamples"]) for c in cases.values()),
             "verified_input_hashes":sorted({t["stdin_sha256"] for c in cases.values() for t in c["counterexamples"] if verified(t)}),
             "cases_with_mechanism":sum(bool(c["pattern_ids"]) for c in cases.values()),
             "evidence":Counter(c["evidence_status"] for c in cases.values()),"root_cause":Counter(c["bug"]["root_cause_status"] for c in cases.values()),
             "failure_modes_per_test":Counter(t["failure_mode"] for c in cases.values() for t in c["counterexamples"]),
             "algorithm_case_counts":Counter(tag for c in cases.values() for tag in {t for pid in c["pattern_ids"] for t in patterns[pid]["algorithm_tags"]}),
             "algorithm_pattern_counts":Counter(t for p in patterns.values() for t in set(p["algorithm_tags"])),
             "input_structure_recipe_counts":Counter(t for r in recipes.values() for t in set(r["input_structure_tags"])),
             "cross_source_or_duplicate_case_id_map":remaps}
    save(root/"reports"/"quality.json",quality)
    save(root/"reports"/"coverage.json",{"sources":groups,"workers":{s:load(work/s/"stats.json") for s in SOURCES}})
    save(root/"reports"/"openr1_inventory.json",inventory)
    files=[p for p in [*(root/(name+".jsonl") for name in LAYERS),root/"sources.json",root/"taxonomy.json",root/"excluded_problems.json",
            root/"reports"/"quality.json",root/"reports"/"coverage.json",root/"reports"/"openr1_inventory.json",
            *sorted((root/"schemas").glob("*.json")),*sorted((root/"splits").glob("*.json"))] if p.is_file()]
    if not (root/"sources.json").is_file():
        raise ValueError("Missing sources.json")
    inventory={p.relative_to(root).as_posix():{"bytes":p.stat().st_size,"sha256":digest(p)} for p in files}
    identity=hashlib.sha256(json.dumps(inventory,sort_keys=True).encode()).hexdigest()
    save(root/"manifest.json",{"schema_version":1,"build_id":"kb-v1-"+identity[:16],"status":"research_only","counts":counts,
         "split":"excluded_problems.json","scope":"Historical functional programming errors; competition eligibility unconfirmed.","files":inventory})
    print(json.dumps(counts))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--work",type=Path)
    args=parser.parse_args()
    build(args.root,args.work or args.root/"work")

