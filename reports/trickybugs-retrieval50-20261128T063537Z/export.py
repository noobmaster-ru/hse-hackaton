"""Extract derived evidence from saved server runs and verify each saved ranking hash."""
import hashlib
import json
from pathlib import Path
import sys

root=Path(sys.argv[1])
rows=[]
for i in range(1,11):
    for j in range(1,6):
        name=f"{i}-{j}"
        attempts=[]
        for attempt in ("pairs","retry","retry2","retry3"):
            folder=root/attempt/name
            if not (folder/"result.json").exists():
                continue
            report=json.loads((folder/"result.json").read_text())
            events=[json.loads(line) for line in (folder/"events.jsonl").read_text().splitlines()]
            generation,=[e for e in events if e.get("kind")=="generation"]
            assert generation["name"]=="knowledge_profile.knowledge_profile"
            attempts.append({"pass":attempt,"profile_status":report["profile_status"],"reason":report.get("profile_reason"),"provider_id":generation["output"].get("provider_id"),"usage":generation.get("usage")})
            if len(attempts)==1 or report["profile_status"]=="ok":
                row={key:report[key] for key in ("task","pair","title","model","source_sha256","statement_sha256","profile_status","strict_eligible_patterns","ranking","ranking_id","excluded_counts","warnings","rounds")}
                row["tags"]={g:v for g,v in report["profile"].items() if g.endswith("_tags")}
                row["snapshot"]=report["snapshot"]["snapshot_id"]
                digest=hashlib.sha256(json.dumps(report["ranking"],ensure_ascii=False,separators=(",",":"),sort_keys=True).encode()).hexdigest()
                assert digest==report["ranking_id"]
        row["attempts"]=attempts
        rows.append(row)
print(json.dumps({"rows":rows},ensure_ascii=False,indent=2))
