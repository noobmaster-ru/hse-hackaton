"""Offline Open-R1 census and matched-pair mining. Run beside split.py."""
import argparse
import hashlib
import json
import re
import zlib
from collections import Counter, defaultdict
from pathlib import Path

from split import SplitIndex, problem_key

REVISION = "07e7bf31f284b0e90e02dfc7ab675d5821e1c068"
META = ["contestId", "problem_index", "problem_id", "verdict", "programmingLanguage"]
DATA = ["problem_id", "submission_id", "verdict", "programmingLanguage", "source"]
LIMIT = 64
TOKEN = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[A-Za-z_]\w*|\d+(?:\.\d+)?|<<=?|>>=?|<=|>=|==|!=|&&|\|\||\+\+|--|\+=|-=|->|::|[^\s]')
FAMILY = {t:k for k, group in enumerate([("<","<="), (">",">="), ("==","!="), ("min","max"), ("&&","||"), ("lower_bound","upper_bound"), ("+","-"), ("0","1")]) for t in group}

def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2)+"\n", "utf-8")

def jsonl(path, rows):
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",",":"))+"\n")

def load(path):
    return json.loads(path.read_text("utf-8"))

def files(root):
    return sorted(root.glob("*/*.parquet"))

def checkpoint(path, obj):
    temp=path.with_suffix(".tmp")
    dump(temp,obj)
    temp.replace(path)

def census(args):
    import pyarrow as pa
    import pyarrow.parquet as pq
    groups = defaultdict(Counter)
    locations = defaultdict(set)
    all_files = []
    parts = args.work / "census-parts"
    parts.mkdir(exist_ok=True)
    for f in files(args.data):
        loc = f.relative_to(args.data).as_posix()
        saved = parts / (loc.replace("/", "_")+".json")
        if saved.exists():
            cached = load(saved)
            with f.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if f.stat().st_size != cached["size"] or actual != cached["sha256"]:
                raise ValueError(f"Input changed since the census checkpoint: {loc}")
        else:
            tab = pq.ParquetFile(f)
            counts = Counter()
            ids = set()
            for batch in tab.iter_batches(batch_size=32768, columns=META):
                table=pa.Table.from_batches([batch])
                for row in table.group_by(META[:3]).aggregate([([], "count_all")]).to_pylist():
                    ids.add((row["problem_id"], f"{row['contestId']}/{row['problem_index']}"))
                for row in table.group_by(["verdict"]).aggregate([([], "count_all")]).to_pylist():
                    counts[str(row["verdict"])]+=row["count_all"]
            with f.open("rb") as stream:
                sha=hashlib.file_digest(stream, "sha256").hexdigest()
            checkpoint(saved, {"path":loc,"rows":tab.metadata.num_rows,"size":f.stat().st_size,
                               "row_groups":tab.num_row_groups,"sha256":sha,"columns":tab.schema.names,
                               "verdicts":counts,"aliases":sorted(ids)})
        part=load(saved)
        for canon,raw in part.pop("aliases"):
            locations[canon].add(raw)
        groups[f.parent.name].update(part["verdicts"])
        all_files.append(part)
    dump(args.work/"inventory.json", {"revision":REVISION,"files":all_files,
        "verdicts":groups,"unique_problem_ids":len(locations),"aliases":{k:sorted(v) for k,v in locations.items()}})
    print("Census",len(all_files),sum(x["rows"] for x in all_files),len(locations),flush=True)

def tokens(source):
    return tuple(t for t in TOKEN.findall(source) if not t.startswith(("//","/*")))

def signature(ts):
    return hashlib.sha256("\x1f".join(("@"+str(FAMILY[t]) if t in FAMILY else t) for t in ts).encode()).digest()

def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()

def rows(f, columns, allowed, verdict):
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    start=0
    allowed_values=pa.array(sorted(allowed), type=pa.string())
    for batch in pq.ParquetFile(f).iter_batches(columns=columns,batch_size=8192):
        mask=pc.and_(pc.equal(batch["verdict"],verdict),pc.match_substring(batch["programmingLanguage"],"++"))
        mask=pc.and_(mask,pc.is_in(batch["problem_id"],value_set=allowed_values))
        offsets=pc.indices_nonzero(mask)
        for offset,row in zip(offsets.to_pylist(),batch.take(offsets).to_pylist()):
            yield start+offset,row
        start+=batch.num_rows

def excluded(args):
    index=SplitIndex.load(args.deny)
    aliases=load(args.work/"inventory.json")["aliases"]
    banned=index.ids | index.quarantine_ids
    banned.update(problem_key(x) for x in load(args.extra))
    while True:
        previous=len(banned)
        for pid, forms in aliases.items():
            keys={problem_key("codeforces:"+v) for v in [pid,*forms]}
            if keys & banned:
                banned.update(keys)
        if len(banned)==previous:
            return index, {pid for pid in aliases if problem_key("codeforces:"+pid) in banned}

def compare(args):
    index, banned=excluded(args)
    allowed={p for p in load(args.work/"inventory.json")["aliases"]
             if p not in banned and zlib.crc32(p.encode()) % 2 == args.shard}
    selected=defaultdict(dict)
    stats=Counter()
    files_in=files(args.data)
    # Scan curated negatives first. Deterministic bounded sample per canonical problem.
    ordered=sorted((f for f in files_in if f.parent.name!="selected_accepted"),
                   key=lambda f:(f.parent.name!="selected_incorrect",f.name))
    for f in ordered:
        loc=f.relative_to(args.data).as_posix()
        for n,r in rows(f,DATA,allowed,"WRONG_ANSWER"):
            p=r["problem_id"]
            if p in banned:
                stats["excluded_negative_scan_rows"]+=1
                continue
            if r["verdict"]!="WRONG_ANSWER" or "++" not in (r["programmingLanguage"] or ""):
                continue
            s=r["source"]
            if not s or not 60<=len(s)<=4096 or len(selected[p])>=LIMIT:
                continue
            if index.match("codeforces:"+p, code=s, submission_id=r["submission_id"]):
                banned.add(p)
                continue
            ts=tokens(s)
            if len(ts)<20 or not FAMILY.keys() & set(ts):
                continue
            sig=signature(ts)
            selected[p].setdefault(sig, (r["submission_id"],sha(s),loc,n,ts))
    # Small length windows avoid tokenizing millions of unrelated programs.
    lengths=defaultdict(set)
    wanted=defaultdict(dict)
    for p, records in selected.items():
        if p not in banned:
            for sig, case in records.items():
                wanted[p][sig]=case
                lengths[p].add(len(case[-1]))
    matches={}
    for f in files_in:
        if f.parent.name=="selected_incorrect":
            continue
        loc=f.relative_to(args.data).as_posix()
        for n,r in rows(f,DATA,wanted,"OK"):
            p=r["problem_id"]
            if p not in wanted or p in banned or r["verdict"]!="OK" or "++" not in (r["programmingLanguage"] or ""):
                continue
            s=r["source"]
            if not s or not 50<=len(s)<=5200:
                continue
            ts=tokens(s)
            if len(ts) not in lengths[p]:
                continue
            old=wanted[p].get(signature(ts))
            if not old or old[0]==r["submission_id"] or old[4]==ts:
                continue
            diffs=[i for i,(a,b) in enumerate(zip(old[4],ts)) if a!=b]
            if len(diffs)!=1:
                continue
            if index.match("codeforces:"+p, code=s, submission_id=r["submission_id"]):
                banned.add(p)
                continue
            i=diffs[0]
            # Only code tokens here. Raw source stays at its original locator.
            op=(old[4][i],ts[i])
            if op[0] not in FAMILY or FAMILY[op[0]]!=FAMILY.get(op[1]):
                continue
            key=(p,old[0])
            if key not in matches:
                matches[key]={"pid":p,"wa":old[0],"wa_sha":old[1],"wa_file":old[2],"wa_row":old[3],
                    "ac":r["submission_id"],"ac_sha":sha(s),"ac_file":loc,"ac_row":n,
                    "from":op[0],"to":op[1],"position":i,"tokens":len(ts)}
        print("Paired",loc,len(matches),flush=True)
    result=[r for (p,_),r in sorted(matches.items()) if p not in banned]
    destination=args.work/f"part-{args.shard}"
    destination.mkdir(exist_ok=True)
    jsonl(destination/"pairs.jsonl",result)
    dump(destination/"pair_stats.json",{"raw_candidate_signatures":sum(map(len,selected.values())),"problems_with_candidates":len(selected),
        "denied_problem_ids":sorted(banned),"operator_pairs":len(result),"scan_counts":stats,"sample_cap":LIMIT})

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=["census","compare"])
    parser.add_argument("--data",type=Path,required=True)
    parser.add_argument("--work",type=Path,required=True)
    parser.add_argument("--deny",type=Path,default=Path("knowledge/excluded_problems.json"))
    parser.add_argument("--extra",type=Path,default=Path("knowledge/work/codehacks/blocked_cf.json"))
    parser.add_argument("--shard",type=int,choices=(0,1),default=0)
    args=parser.parse_args()
    args.work.mkdir(parents=True,exist_ok=True)
    {"census":census,"compare":compare}[args.mode](args)

