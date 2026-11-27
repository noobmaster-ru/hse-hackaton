"""Validate the shipped schemas, checksums, evidence, split and bidirectional graph offline."""
import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

from build import ROOT, digest, is_verified, load, rows
from split import SplitIndex


def require(condition, message):
    if not condition:
        raise ValueError(message)


def schema_check(value, schema, location):
    """Validate every assertion used by the supplied Draft 2020-12 schemas."""
    supported={"$schema","title","type","enum","const","required","properties","items","pattern","minLength","minItems","minimum"}
    require(not set(schema)-supported,f"Unsupported schema assertion at {location}")
    types={"object":dict,"array":list,"string":str,"null":type(None),"integer":int}
    kind=schema.get("type")
    if kind:
        names=[kind] if isinstance(kind,str) else kind
        require(type(value) in [types[k] for k in names], f"Type at {location}")
    if "enum" in schema:
        require(value in schema["enum"],f"Enum at {location}: {value!r}")
    if "const" in schema:
        require(type(value) is type(schema["const"]) and value==schema["const"],f"Constant at {location}")
    if isinstance(value,dict):
        for field in schema.get("required",[]):
            require(field in value,f"Missing {location}.{field}")
        for k, definition in schema.get("properties",{}).items():
            if k in value:
                schema_check(value[k],definition,f"{location}.{k}")
    elif isinstance(value,list):
        require(len(value)>=schema.get("minItems",0),f"Empty array at {location}")
        for i,item in enumerate(value):
            schema_check(item,schema.get("items",{}),f"{location}[{i}]")
    elif isinstance(value,str):
        require(len(value)>=schema.get("minLength",0),f"Empty text at {location}")
        if "pattern" in schema:
            require(re.search(schema["pattern"],value),f"Pattern at {location}")
    elif type(value) is int and "minimum" in schema:
        require(value>=schema["minimum"],f"Minimum at {location}")


def safe_path(value):
    path=PurePosixPath(value)
    return bool(value) and not (path.is_absolute() or ".." in path.parts or "\\" in value or re.match(r"^[a-z]:",value,re.I))


def extend_alias_gate(gate, aliases):
    from split import problem_key
    groups=[{problem_key("codeforces:"+p) for p in (canonical,*raw)} for canonical,raw in aliases.items()]
    denied=gate.ids | gate.quarantine_ids
    while True:
        size=len(denied)
        for group in groups:
            if group & denied:
                denied.update(group)
        if len(denied)==size:
            gate.ids.update(denied-gate.quarantine_ids)
            return


def check_paths(item,root):
    if isinstance(item,dict):
        for key,value in item.items():
            if key.endswith(("_locator","_artifact")) and value is not None:
                require(isinstance(value,str) and safe_path(value),f"Unsafe {key}: {value}")
                if key.endswith("_artifact"):
                    target=(root/value).resolve()
                    require(target.is_relative_to((root/"artifacts").resolve()) and target.is_file(),f"Missing artifact {value}")
                    field=key.replace("_artifact","_sha256")
                    expected=item.get(field) or item.get("sha256")
                    require(expected and digest(target)==expected,f"Bad artifact checksum {value}")
            else:
                check_paths(value,root)
    elif isinstance(item,list):
        for value in item:
            check_paths(value,root)


def validate(root, additional=None):
    schemas={k:load(root/"schemas"/(k+".schema.json")) for k in ("manifest","case","pattern","recipe")}
    m=load(root/"manifest.json")
    schema_check(m,schemas["manifest"],"manifest")
    must={"cases.jsonl","patterns.jsonl","recipes.jsonl","sources.json","excluded_problems.json","taxonomy.json",
          "reports/quality.json","reports/coverage.json","reports/openr1_inventory.json",*["schemas/"+k+".schema.json" for k in schemas]}
    require(must<=m["files"].keys(),"Missing payload checksum")
    for name,info in m["files"].items():
        require(safe_path(name),f"Manifest path {name}")
        path=(root/name).resolve()
        require(path.is_relative_to(root.resolve()) and path.is_file(),f"Missing {name}")
        require(info["sha256"]==digest(path) and info["bytes"]==path.stat().st_size,f"Payload checksum {name}")
    identity=hashlib.sha256(json.dumps(m["files"],sort_keys=True).encode()).hexdigest()
    require(m["build_id"]=="kb-v1-"+identity[:16],"Build ID mismatch")
    sources={s["source_id"] for s in load(root/"sources.json")["sources"]}
    gate=SplitIndex.load(root/"excluded_problems.json",additional)
    extend_alias_gate(gate,load(root/"reports"/"openr1_inventory.json")["aliases"])
    layers={}
    for layer,name in (("case","cases"),("pattern","patterns"),("recipe","recipes")):
        records={}
        for row in rows(root/(name+".jsonl")):
            key=row["id"]
            require(key not in records,f"Duplicate {key}")
            schema_check(row,schemas[layer],key)
            check_paths(row,root)
            records[key]=row
        require(records,f"Empty {name}")
        layers[layer]=records
    cases,patterns,recipes=(layers[k] for k in ("case","pattern","recipe"))
    case_to_pattern=defaultdict(set)
    case_to_recipe=defaultdict(set)
    recipe_to_pattern=defaultdict(set)
    for cid,c in cases.items():
        p=c["problem"]
        require(all(r["source_id"] in sources for r in c["provenance"]),f"Unknown source {cid}")
        reason=gate.match(p["canonical_id"],aliases=p.get("aliases",[]),title=p.get("title"),
                          submission_id=c["submission"]["id"],hashes=[p.get("statement_sha256"),c["submission"]["sha256"],c["reference"]["sha256"]])
        require(not reason,f"{reason} {cid}")
        tests=c["counterexamples"]
        require(c["evidence_status"]!="verdict_only" or (not tests and c["bug"]["root_cause_status"]!="demonstrated"),f"Verdict-only evidence {cid}")
        if c["evidence_status"] in ("source_confirmed","locally_reproduced"):
            require(tests and all(t["evidence_refs"] for t in tests),f"Missing historical evidence {cid}")
        if c["evidence_status"]=="locally_reproduced":
            require(any(t["verification_status"]=="locally_reproduced" and t.get("runtime_config") for t in tests),f"Missing local execution {cid}")
        for test in tests:
            for name in ("stdin","actual_stdout","expected_stdout"):
                if test.get(name) is not None and test.get(name+"_sha256"):
                    require(hashlib.sha256(test[name].encode()).hexdigest()==test[name+"_sha256"],f"Inline {name} digest {cid}")
            require(test.get("stdin") is not None or test.get("stdin_locator") or test.get("stdin_artifact"),f"Missing test {cid}")
            require(all(safe_path(ref) for ref in test["evidence_refs"]),f"Unsafe test pointer {cid}")
        for pid in c["pattern_ids"]:
            require(pid in patterns,f"Unknown {pid} for {cid}")
            case_to_pattern[pid].add(cid)
        for rid in c["recipe_ids"]:
            require(rid in recipes,f"Unknown {rid} for {cid}")
            case_to_recipe[rid].add(cid)
            require(set(recipes[rid]["pattern_ids"]) & set(c["pattern_ids"]),f"Missing linked mechanism {cid}/{rid}")
    for rid,r in recipes.items():
        require(sorted(case_to_recipe[rid])==r["case_ids"],f"Recipe backlinks {rid}")
        for pid in r["pattern_ids"]:
            require(pid in patterns,f"Unknown {pid} for {rid}")
            recipe_to_pattern[pid].add(rid)
    taxonomy=load(root/"taxonomy.json")
    for pid,p in patterns.items():
        linked=case_to_pattern[pid]
        require(sorted(linked)==p["case_ids"] and sorted(recipe_to_pattern[pid])==p["recipe_ids"],f"Pattern backlinks {pid}")
        require(p["support"]["case_count"]==len(linked) and
                p["support"]["verified_case_count"]==sum(is_verified(cases[k]) for k in linked),f"Support {pid}")
        for status in ("source_confirmed","locally_reproduced"):
            require(p["support"][status+"_case_count"]==sum(cases[k]["evidence_status"]==status for k in linked),f"Evidence support {pid}")
        require(set(map(str.casefold,p["aliases"]))==set(map(str.casefold,taxonomy["pattern_aliases"][pid])),f"Aliases {pid}")
        for field in ("algorithm_tags","problem_tags","data_structure_tags","failure_modes"):
            require(set(p[field])<=set(taxonomy["tags"][field]),f"Tag {pid} {field}")
    counts={"cases":len(cases),"patterns":len(patterns),"recipes":len(recipes),
            "problems":len({c["problem"]["canonical_id"] for c in cases.values()}),"verified_cases":sum(map(is_verified,cases.values()))}
    require(counts==m["counts"]==load(root/"reports"/"quality.json")["counts"],"Manifest counts")
    return counts


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--additional-denylist",type=Path)
    args=parser.parse_args()
    print(json.dumps(validate(args.root,args.additional_denylist),sort_keys=True))

