"""Apply the published, solution-specific relevance rubric to both saved retrieval runs."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
records = [json.loads(l) for l in (ROOT.parent.parent / "knowledge_trickybugs/patterns.jsonl").read_text().splitlines()]
patterns = {r["id"]:r for r in records}
rubric = {r["pair"]:r for r in csv.DictReader((ROOT/"rubric.tsv").read_text().splitlines(), delimiter="\t")}
local = {r["pair"]:r for r in json.loads((ROOT/"local.json").read_text())["rows"]}
live = json.loads((ROOT/"results.json").read_text())["rows"]
expected = {f"{i}-{j}" for i in range(1,11) for j in range(1,6)}
assert expected == set(rubric) == set(local) == {r["pair"] for r in live} and len(live)==50


def inspect(row):
    ids = [h["pattern_id"] for h in row["ranking"]]
    shown = [pid for bundle in row["rounds"] for pid in bundle["pattern_ids"]]
    assert len(ids)==15 and len(shown)==len(set(shown))==9 and shown==ids[:9]
    allowed = rubric[row["pair"]]["families"].split("|")
    matches=[]
    for n,pid in enumerate(ids,1):
        p=patterns[pid]
        family=p.get("transfer_family",pid[2:])
        if family in allowed:
            matches.append({"rank":n,"pattern":pid,"family":family,"name":p["name"]})
    return {"first_rank":matches[0]["rank"] if matches else None,"matches":matches}


pairs=[]
for r in live:
    other=local[r["pair"]]
    assert r["profile_status"]=="ok" and r["snapshot"]=="trickybugs-83ccf762657ddb9a"
    assert all(r[key]==other[key] for key in ("title","source_sha256","statement_sha256","strict_eligible_patterns"))
    pairs.append({"pair":r["pair"],"task":r["task"],"live":inspect(r),"local":inspect(other),
                  "criterion":rubric[r["pair"]]["code_evidence_and_legal_probe"]})
tasks=[]
for i in range(1,11):
    rows=[p for p in pairs if p["task"]==i]
    counts={mode:{str(k):sum((r[mode]["first_rank"] or 100)<=k for r in rows) for k in (3,9,15)}
            for mode in ("live","local")}
    tasks.append({"task":i,**counts})
print(json.dumps({"tasks":tasks,"pairs":pairs},ensure_ascii=False,indent=2))
