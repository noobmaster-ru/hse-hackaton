"""Materialize metadata and curator annotations for matched Open-R1 pairs."""
import argparse
import json
from collections import Counter
from pathlib import Path
from build import digest, load, rows, save, save_rows
from openr1 import REVISION, LIMIT
from split import SplitIndex


def export(work, deny):
    gate=SplitIndex.load(deny)
    inventory=load(work/"inventory.json")
    reviewed=load(Path(__file__).with_name("openr1_reviewed.json"))
    annotations={sid:note for note in reviewed for sid in note["submissions"]}
    cases=[]
    by_pattern={}
    counts=Counter()
    parts=[]
    for part in sorted(work.glob("part-*/pair_stats.json")):
        stats=load(part)
        parts.append(stats)
        for pair in rows(part.with_name("pairs.jsonl")):
            pid="codeforces:"+pair["pid"]
            if gate.match(pid,aliases=["codeforces:"+a for a in inventory["aliases"][pair["pid"]]],
                          hashes=[pair["wa_sha"],pair["ac_sha"]],submission_id=pair["wa"]):
                raise ValueError("Excluded Open-R1 case "+pid)
            note=annotations.get(pair["wa"])
            cid="C-openr1-"+pair["wa"]
            loc=pair["wa_file"]+"#row="+str(pair["wa_row"])
            ref=pair["ac_file"]+"#row="+str(pair["ac_row"])
            observed=f"The paired token streams differ at position {pair['position']} (zero-based): {pair['from']!r} in the wrong answer, {pair['to']!r} in the accepted program."
            count=counts[pair['pid']]
            counts[pair['pid']]=count+1
            if note:
                if [pair["from"],pair["to"]]!=note["edits"][pair["wa"]] or pair["pid"]!=note["problems"][pair["wa"]]:
                    raise ValueError(f"Reviewed source changed {cid}")
                by_pattern.setdefault(note["slug"],[]).append(cid)
            cases.append({"id":cid,
                "problem":{"canonical_id":pid,"aliases":["codeforces:"+a for a in inventory["aliases"][pair["pid"]] if a!=pair["pid"]],
                    "title":note.get("titles",{}).get(pair["wa"]) if note else None,
                    "summary":note.get("summaries",{}).get(pair["wa"]) if note else None,"tags":[],
                    "constraints":[],"input_structure":note["structure"] if note else None,"output_semantics":None,"statement_artifact":None},
                "submission":{"id":pair["wa"],"language":"cpp","verdict":"WRONG_ANSWER","sha256":pair["wa_sha"],"source_artifact":None,"source_locator":loc},
                "reference":{"id":pair["ac"],"relation":"same_problem_accepted","verdict":"OK","source_artifact":None,"source_locator":ref,"sha256":pair["ac_sha"]},
                "bug":{"summary":note["name"] if note else None,"wrong_assumption":note["assumption"] if note else None,
                    "mechanism":observed+(" "+note["signal"] if note else ""),"wrong_code_excerpt":None,"correct_code_excerpt":None,
                    "root_cause_status":"hypothesis" if note else "unknown","generalization":note["trigger"] if note else None},
                "counterexamples":[],"evidence_status":"verdict_only","pattern_ids":["P-"+note["slug"]] if note else [],
                "recipe_ids":["R-"+note["slug"]] if note else [],
                "provenance":[{"source_id":"openr1","record_locator":loc,"reference_locator":ref,"license_status":"derived_metadata_only","revision":REVISION}]})
    if len(parts)!=2:
        raise ValueError("Expected two problem shards")
    seen={c["submission"]["id"] for c in cases}
    if annotations.keys()-seen:
        raise ValueError(f"Missing reviewed pairs {annotations.keys()-seen}")
    patterns=[]
    recipes=[]
    for note in reviewed:
        slug=note["slug"]
        examples=by_pattern[slug]
        patterns.append({"id":"P-"+slug,"name":note["name"],"category":"algorithmic","algorithm_tags":note["tags"],
            "problem_tags":note["problem_tags"],"data_structure_tags":[note["structure"]],"aliases":[],
            "description":note["description"],"wrong_assumption":note["assumption"],"code_signals":[note["signal"]],
            "preconditions":[note["pre"]],"trigger_conditions":[note["trigger"]],"non_applicable_when":[note["exception"]],
            "failure_modes":["WA"],"attack_summary":note["steps"][0],"case_ids":examples,"recipe_ids":["R-"+slug],"knowledge_status":"hypothesis"})
        recipes.append({"id":"R-"+slug,"name":note["recipe"],"pattern_ids":["P-"+slug],"case_ids":examples,
            "input_structure_tags":[note["structure"]],"preconditions":[note["pre"]],
            "parameters":[{"name":note["parameter"],"description":note["parameter_desc"],"suggested_values":note["values"]}],
            "construction_steps":note["steps"],"validity_constraints":[note["validity"]],"variants":[note["variant"]],
            "non_applicable_when":[note["exception"]],"expected_effect":note["effect"],"verification_hint":note["check"],
            "pseudocode":None,"knowledge_status":"hypothesis"})
    for file,records in (("cases",cases),("pattern_proposals",patterns),("recipe_proposals",recipes),("errors",[])):
        save_rows(work/(file+".jsonl"),records)
    save(work/"stats.json",{"revision":REVISION,"row_occurrences":sum(f["rows"] for f in inventory["files"]),
        "default_rows":sum(inventory["verdicts"]["data"].values()),"input_problems":inventory["unique_problem_ids"],
        "eligible_candidate_problems":sum(p["problems_with_candidates"] for p in parts),
        "candidate_signatures":sum(p["raw_candidate_signatures"] for p in parts),"accepted_cases":len(cases),"accepted_problems":len(counts),
        "reviewed_cases":sum(map(len,by_pattern.values())),"reviewed_patterns":len(patterns),"shards":parts,"profile_by_config":load(work/"profile.json"),
        "source_limit":"Verdicts only. No failing test or fix lineage. C++ WA length 60–4096 source characters; OK 50–5200. Up to "+str(LIMIT)+" distinct signatures per canonical problem; token alignment is a selection heuristic, not a C++ parser."})
    names=["cases.jsonl","pattern_proposals.jsonl","recipe_proposals.jsonl","errors.jsonl","stats.json"]
    save(work/"DONE.json",{"source_id":"openr1","shards":2,"sha256":{n:digest(work/n) for n in names}})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work",type=Path)
    parser.add_argument("deny",type=Path)
    args=parser.parse_args()
    export(args.work,args.deny)

