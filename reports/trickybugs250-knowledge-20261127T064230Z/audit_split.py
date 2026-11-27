from pathlib import Path
from collections import defaultdict, Counter
import argparse, functools, hashlib, json, re, sys, zipfile
from datetime import datetime, timezone

parser = argparse.ArgumentParser(
    description="Audit TrickyBugs250 split provenance locally without making network requests."
)
parser.add_argument("--root", type=Path, default=Path("/root/hackathon_v2"))
parser.add_argument(
    "--raw-trickybugs", type=Path, default=Path("/srv/hackathon_v2-datasets/TrickyBugs")
)
parser.add_argument("--output", type=Path, default=Path.cwd())
parser.add_argument("--context-run", type=Path, help="Also verify actual Knowledge requests for this full-arm output")
parser.add_argument("--partial", action="store_true", help="Allow an unfinished run for an interim context audit")
args = parser.parse_args()
root = args.root.resolve()
kb = root / "knowledge"
ds = root / "datasets/trickybugs250"
rawroot = args.raw_trickybugs.resolve()
args.output.mkdir(parents=True, exist_ok=True)
sys.path[:0] = [str(kb / "tools"), str(root)]
from split import problem_key, normalize_text, title_key, SplitIndex
from experiments.validator_eval import official_pairs

read = lambda p: json.loads(p.read_bytes())
sha = lambda x: hashlib.sha256(x).hexdigest()
m = read(kb / "manifest.json")
files = m["files"]
assert all(
    sha((kb / name).read_bytes()) == data["sha256"]
    and (kb / name).stat().st_size == data["bytes"]
    for name, data in files.items()
)
ex = read(kb / "excluded_problems.json")
deny = SplitIndex.load(kb / "excluded_problems.json")
cases = {
    x["id"]: x for x in map(json.loads, (kb / "cases.jsonl").read_bytes().splitlines())
}
pats = {
    x["id"]: x
    for x in map(json.loads, (kb / "patterns.jsonl").read_bytes().splitlines())
}
rec = {
    x["id"]: x
    for x in map(json.loads, (kb / "recipes.jsonl").read_bytes().splitlines())
}
indices = defaultdict(lambda: defaultdict(set))
prov = Counter()


def add(k, v, id):
    if v:
        indices[k][v].add(id)


@functools.lru_cache(10000)
def normalized(loc):
    f = rawroot / loc
    if f.is_file():
        return sha(normalize_text(f.read_bytes()).encode())


for cid, c in cases.items():
    z = c["problem"]
    add("canon", problem_key(z["canonical_id"]), cid)
    for a in z.get("aliases", []):
        add("alias", problem_key(a), cid)
    if z.get("title"):
        add("title", title_key(z["title"]), cid)
    add("statement", z.get("statement_sha256"), cid)
    for role in ("submission", "reference"):
        v = c.get(role) or {}
        add("code", v.get("sha256"), cid)
    for source in c["provenance"]:
        prov[(source["source_id"], source["license_status"])] += 1
        if source["source_id"] == "trickybugs":
            if z.get("statement_locator"):
                add("statement_norm", normalized(z["statement_locator"]), cid)
            for role in ("submission", "reference"):
                v = c.get(role) or {}
                loc = v.get("source_locator")
                if loc:
                    add("code_norm", normalized(loc), cid)
                    add("locator", loc, cid)
manifest = read(ds / "manifest.json")
pairs = read(ds / "provenance.json")["pairs"]
fifty = read(root / "datasets/trickybugs50/provenance.json")["pairs"]
assert len(manifest) == len(pairs) == len({v["task"] for v in pairs}) == 250
rows = []
joined = set()
title_ambiguous = set()
target_cases = {}


def hits(key, vals):
    return set().union(*(indices[key].get(x, set()) for x in vals)) if vals else set()


for i, (entry, p) in enumerate(zip(manifest, pairs, strict=True), 1):
    assert (
        i == p["row"]
        and set(entry) == {"submission", "statement", "reference"}
        and all(Path(f).parent.name == p["task"] for f in entry.values())
    )
    b = {k: (ds / v).read_bytes() for k, v in entry.items()}
    assert {k: sha(v) for k, v in b.items()} == p["sha256"]
    samples = official_pairs(b["statement"], p["sample_pairs"])
    assert len(samples) == p["sample_pairs"]
    if i <= 50:
        assert (
            p["sha256"] == fifty[i - 1]["sha256"] and p["task"] == fifty[i - 1]["task"]
        )
    canon = problem_key(p["task_url"])
    assert canon == "atcoder:" + p["task"]
    aliases = {
        problem_key(x) for x in [p["task_url"], "trickybugs:" + p["trickybugs_id"]]
    }
    archived = (rawroot / p["archive_sources"]["archived_description"]).read_bytes()
    assert sha(archived) == p["archive_statement_sha256"]
    v = {
        "canonical_id": hits("canon", [canon]),
        "alias_or_canonical": hits("canon", aliases) | hits("alias", aliases | {canon}),
        "statement_hash": hits("statement", [sha(b["statement"]), sha(archived)]),
        "submission_hash": hits("code", [sha(b["submission"])]),
        "reference_hash": hits("code", [sha(b["reference"])]),
        "normalized_statement": hits(
            "statement_norm",
            [sha(normalize_text(x).encode()) for x in [archived, b["statement"]]],
        ),
        "normalized_code": hits(
            "code_norm",
            [sha(normalize_text(b[k]).encode()) for k in ["submission", "reference"]],
        ),
        "archive_code_locator": hits(
            "locator", [p["archive_sources"][k] for k in ["submission", "reference"]]
        ),
    }
    ids = set().union(*v.values())
    joined.update(ids)
    t = hits("title", [title_key(p["title"])])
    target_cases[p["task"]] = ids | t
    title_ambiguous.update(t - ids)
    exc = deny.match(
        canon,
        aliases=aliases,
        title=p["title"],
        statement=b["statement"],
        hashes=[*p["sha256"].values(), p["archive_statement_sha256"]],
    )
    rows.append(
        {
            "row": i,
            "task": p["task"],
            "pre_extraction_rule": exc,
            "stratum": "documented_pre_extraction_exclusion"
            if exc == "excluded_problem_id"
            else (
                "known_strong_overlap"
                if ids
                else (
                    "title_candidate_only"
                    if t
                    else "no_observed_overlap_no_pre_extraction_proof"
                )
            ),
            "strong_match": bool(ids),
            "matched_case_count": len(ids),
            "matched_fields": sorted(k for k, n in v.items() if n),
            "possible_same_title_count": len(t),
            "title_only": bool(t - ids),
            "time_seconds": p["time_seconds"],
            "memory_mib": p["memory_mib"],
            "public_sample_pairs": len(samples),
        }
    )
cohorts = {}
for group, subset in [
    ("all", rows),
    ("original50", rows[:50]),
    ("additional200", rows[50:]),
]:
    cohorts[group] = {
        "tasks": len(subset),
        "pre_extraction_rule": dict(
            Counter(str(v["pre_extraction_rule"]) for v in subset)
        ),
        "strong_overlap_tasks": sum(v["strong_match"] for v in subset),
        "case_overlap_by_field": dict(
            Counter(field for v in subset for field in v["matched_fields"])
        ),
        "possible_title_match_tasks": sum(
            bool(v["possible_same_title_count"]) for v in subset
        ),
        "new_title_only_candidates_tasks": sum(v["title_only"] for v in subset),
    }
ambiguous_or_matched = joined | title_ambiguous
direct_mask = {k for k, v in pats.items() if ambiguous_or_matched & set(v["case_ids"])}
direct_recipe = {k for k, v in rec.items() if ambiguous_or_matched & set(v["case_ids"])}
checkpoint_root = root / "experiments/knowledge/checkpoints"
checkpoints = read(checkpoint_root / "index.json")
archive = checkpoint_root / "tricky.zip"
assert sha(archive.read_bytes()) == checkpoints["tricky"]["sha256"]
with zipfile.ZipFile(archive) as z:
    historical_exclusions = json.loads(z.read("tricky/stats.json"))["exclusions"]
affected_pat = {k for k, v in pats.items() if joined & set(v["case_ids"])}
affected_rec = {k for k, v in rec.items() if joined & set(v["case_ids"])}
badrefs = sum(1 for v in pats.values() for c in v["case_ids"] if c not in cases) + sum(
    1 for v in rec.values() for c in v["case_ids"] if c not in cases
)

mhead = {
    "group": "trickybugs250-knowledge-20261127T064230Z",
    "time": datetime.now(timezone.utc).isoformat(),
    "dataset": {
        "tasks": len(rows),
        "verified_files": 3 * len(rows),
        "official_sample_pairs": sum(x["public_sample_pairs"] for x in rows),
        "manifest_sha256": sha((ds / "manifest.json").read_bytes()),
        "provenance_sha256": sha((ds / "provenance.json").read_bytes()),
        "first50_byte_matched": True,
        "time_seconds_range": [
            min(p["time_seconds"] for p in pairs),
            max(p["time_seconds"] for p in pairs),
        ],
        "memory_mib_values": sorted({p["memory_mib"] for p in pairs}),
    },
    "snapshot": {
        "build_id": m["build_id"],
        "scope": m["scope"],
        "status": m["status"],
        "manifest_files_verified": len(files),
        "counts": m["counts"],
        "excluded_inputs": ex["inputs"],
        "pre_extraction_exclusions_by_split": dict(
            Counter(e["split"] for e in ex["problems"])
        ),
        "quarantine_ids": len(ex["quarantine_ids"]),
        "broken_case_links": badrefs,
        "source_license_status_counts": {k[0] + "/" + k[1]: n for k, n in prov.items()},
    },
    "cohorts": cohorts,
    "distinct_overlapping_cases": len(joined),
    "directly_affected_patterns": len(affected_pat),
    "directly_affected_recipes": len(affected_rec),
    "directly_affected_cases_including_title_suspects": len(ambiguous_or_matched),
    "directly_affected_patterns_including_title_suspects": len(direct_mask),
    "directly_affected_recipes_including_title_suspects": len(direct_recipe),
    "normalized_title_candidate_cases_beyond_canonical_and_hash": len(
        title_ambiguous - joined
    ),
    "strata": dict(Counter(row["stratum"] for row in rows)),
    "checkpoint_exclusions": historical_exclusions,
    "snapshot_files_sha256": {
        "manifest": sha((kb / "manifest.json").read_bytes()),
        "published_denylist": sha((kb / "excluded_problems.json").read_bytes()),
        "tricky_preextraction_checkpoint": sha(archive.read_bytes()),
    },
    "paid_model_calls": 0,
}
(args.output / "preflight.json").write_text(json.dumps(mhead, indent=2) + "\n")
(args.output / "split-audit.json").write_text(json.dumps(rows, indent=2) + "\n")
if args.context_run:
    from audit_context import audit_context

    verification = audit_context(args.context_run, rows, target_cases, pats, rec, args.partial)
    (args.output / "context-audit.json").write_text(json.dumps(verification, indent=2) + "\n")
    print("Rendered Knowledge audit:", verification["totals"])
print(
    mhead["cohorts"],
    mhead["distinct_overlapping_cases"],
    len(affected_pat),
    len(affected_rec),
    mhead["dataset"],
)
