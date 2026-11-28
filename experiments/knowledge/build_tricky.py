"""Build a portable research snapshot from the TrickyBugs shard and derived archive features."""
import argparse
import hashlib
import json
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKPOINT = ROOT / "experiments/knowledge/checkpoints/tricky.zip"
SHARD_SHA = "33d30b230d45aab84b34a52200b0c4569c5979babc8113b9e8d5b2b6840ea916"
SPLIT_SHA = "2b5cfc44280814668c049d3f997771e2c9fa56e1bd6d4fc73bccddd298f3bd6a"

# Constructions are conditional transfer hypotheses. The features themselves
# describe a real mapped input or an observed edit of the same submission.
PROBES = {
    "comparison boundary": ("Comparison at equality", "A branch compares attainable quantities.", "Construct legal inputs making the operands equal, just smaller and just larger."),
    "integer division": ("Division and remainder at a multiple", "An integer quotient affects a branch or the answer.", "Choose a denominator d and legal numerators k*d-1, k*d and k*d+1."),
    "numeric precision": ("Conversion or intermediate precision", "The algorithm converts an exact quantity to a narrower or approximate type.", "Choose a representable precision boundary, vary one unit and verify the result with exact arithmetic."),
    "aggregation": ("Selection of the extremum", "Alternative feasible candidates have distinct values.", "Place a better feasible value after the first accepted candidate, then permute the order if legal."),
    "search endpoint": ("Inclusive or exclusive sorted search", "The searched sequence contains the threshold.", "Put the endpoint at a stored value, repeat it if legal, then move the endpoint by one."),
    "loop boundary": ("First or last loop iteration", "An endpoint can change the result.", "Make only the first or last iteration contribute, then shorten the instance by one."),
    "initial value": ("Initialization at the smallest size", "A recurrence or counter uses an initial state.", "Compare the minimum legal instance with the first one that takes a transition."),
    "duplicate records": ("Multiplicity of repeated records", "The grammar permits repeated records and their multiplicity affects the result.", "Duplicate one legal record, update the count, then vary only the duplicate."),
    "equal fields": ("Equality at a decision boundary", "Two comparable fields may be equal and both sides of their comparison are feasible.", "Construct equality, then change one field by the smallest legal step on either side."),
    "large integer": ("Exact arithmetic on large integers", "The computation uses a limited precision conversion or intermediate product.", "Choose a legal large operand near a precision or product boundary and check adjacent values exactly."),
    "negative integer": ("Signed values in an ordering or arithmetic step", "The input domain admits negative values and the algorithm uses a sign-sensitive operation.", "Compare a small negative value with zero and its positive counterpart."),
    "zero": ("Zero as a valid value or initial state", "Zero is legal and enters a branch, recurrence or sentinel check.", "Set just the critical field to zero and test the nearest legal nonzero value as a control."),
    "decimal": ("Precision at a rounding threshold", "A decimal quantity is rounded or converted to an integer.", "Construct an exact decimal threshold and a legal neighbor that rounds differently."),
    "word": ("String boundary or repeated character", "The submission iterates over characters or matches prefixes.", "Put the decisive character at an endpoint and construct a one-character neighbor."),
    "paired fields": ("Order or symmetry of paired fields", "The grammar permits a pair in both orientations.", "Use a pair with unequal fields and reverse its orientation while preserving the other constraints."),
    "single token": ("Boundary of a scalar domain", "One scalar determines a branch or an iteration count.", "Derive a branch threshold from the code and compare legal values at and beside it."),
    "long input": ("Late occurrence of a decisive record", "The result can depend on the last legal record.", "Move the decisive record from the beginning to the end while preserving the input contract."),
    "shape": ("Minimum instance for the observed input structure", "The current algorithm has a concrete branching condition on this structure.", "Construct the smallest legal instance reaching that branch and a neighbor selecting the other branch."),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def construction(f):
    if f["edit"]:
        change = f["edit"]
        return ("edit " + change, "Single-token correction: " + change,
                "The submitted algorithm uses the same operation and the two alternatives can yield different results.",
                "Design the smallest legal operands for which the before and after operations differ; trace the difference to output.")
    if f["patch_signals"]:
        key = f["patch_signals"][0]
        return (key, *PROBES[key])
    traits = {t for x in f["tests"].values() for t in x["traits"]}
    key = next((k for k in PROBES if k in traits), "shape")
    return (key, *PROBES[key])


def build(features, out):
    if sha(CHECKPOINT.read_bytes()) != SHARD_SHA:
        raise ValueError("TrickyBugs source shard has changed")
    split = (ROOT / "knowledge/excluded_problems.json").read_bytes()
    if sha(split) != SPLIT_SHA:
        raise ValueError("Expected the original pre-extraction exclusions")
    with zipfile.ZipFile(CHECKPOINT) as z:
        def records(name):
            return [json.loads(line) for line in z.read("tricky/" + name + ".jsonl").splitlines()]
        cases = records("cases")
        patterns = records("pattern_proposals")
        recipes = records("recipe_proposals")
    with features.open() as fp:
        rows = [json.loads(line) for line in fp]
    data = {r["id"]: r for r in rows}
    if len(rows) != 2219 or set(data) != {c["id"] for c in cases}:
        raise ValueError("Expected complete feature coverage of the frozen 2219 cases")
    groups = defaultdict(list)
    by_id = {c["id"]: c for c in cases}
    for c in cases:
        c["schema_version"] = 1
        f = data[c["id"]]
        if set(f["tests"]) != {x["stdin_sha256"] for x in c["counterexamples"]}:
            raise ValueError("Mapped input mismatch for " + c["id"])
        for test in c["counterexamples"]:
            test["input_features"] = f["tests"][test["stdin_sha256"]]
        p = c["problem"]
        p["tags"] = sorted(set(p["tags"]) | set(f["topics"]))
        p["search_terms"] = f["keywords"]
        smallest = min(f["tests"].values(), key=lambda x: (x["fields"], x["rows"], x["traits"]))
        traits = ", ".join(smallest["traits"]) or "no distinctive token property"
        description = f"Smallest linked input: {smallest['rows']} lines, {smallest['fields']} fields ({traits})."
        if f["operations"]:
            description += " Lexical code signals: " + ", ".join(f["operations"]) + "."
        if f["patch_signals"]:
            description += " Small correction touches: " + ", ".join(f["patch_signals"]) + "."
        if f["edit"]:
            description += " Same-submission correction changes one token: " + f["edit"] + "."
        c["archive_observation"] = description
        if not c["pattern_ids"]:
            groups[p["canonical_id"], construction(f)].append(c)
    for (task, (key, name, pre, step)), items in sorted(groups.items()):
        suffix = "tb-" + task.split(":")[-1] + "-" + sha(key.encode())[:12]
        pid, rid = "P-" + suffix, "R-" + suffix
        ids = sorted(c["id"] for c in items)
        ops = sorted({op for cid in ids for op in data[cid]["operations"]})
        topics = sorted({tag for c in items for tag in c["problem"]["tags"]})
        condition = "Skip when the current input constraints or implementation rule out the proposed distinction."
        for c in items:
            c.update(pattern_ids=[pid], recipe_ids=[rid])
        patterns.append(dict(id=pid, name=name, aliases=[], category="algorithmic", algorithm_tags=ops,
            problem_tags=topics, data_structure_tags=[], code_signals=ops or ["Target applicability: " + pre], description=name,
            wrong_assumption="Transfer hypothesis for checking the current algorithm: " + name,
            preconditions=[pre], trigger_conditions=[step], non_applicable_when=[condition],
            failure_modes=["WA"], attack_summary=step, knowledge_status="hypothesis",
            case_ids=ids, recipe_ids=[rid], transfer_family=key))
        recipes.append(dict(id=rid, name=name, case_ids=ids, pattern_ids=[pid], input_structure_tags=[],
            preconditions=[pre], construction_steps=[step], validity_constraints=["Respect the current problem grammar and bounds."],
            variants=[], parameters=[], non_applicable_when=[condition], pseudocode=None,
            expected_effect="Possible mathematical discrepancy under the stated precondition.",
            verification_hint="Derive the answer independently for the small instance.", knowledge_status="hypothesis"))
    for p in patterns:
        linked = [by_id[i] for i in p["case_ids"]]
        verified = sum(c["evidence_status"] == "locally_reproduced" for c in linked)
        p["support"] = {"case_count": len(linked), "verified_case_count": verified,
                        "locally_reproduced_case_count": verified, "source_confirmed_case_count": len(linked) - verified}
    for r in patterns + recipes:
        r["schema_version"] = 1
    tags = {key: sorted({v for p in patterns for v in p[key]}) for key in
            ("algorithm_tags", "problem_tags", "data_structure_tags", "failure_modes")}
    tags["input_structure_tags"] = sorted({t for r in recipes for t in r["input_structure_tags"]})
    taxonomy = {"schema_version": 1, "algorithm_tag_aliases": {"dp":"dynamic_programming","graph":"graphs","string":"strings"}, "tags": tags}
    taxonomy["pattern_aliases"] = {p["id"]: p["aliases"] for p in patterns}
    sources = json.loads((ROOT / "knowledge/sources.json").read_bytes())
    sources["sources"] = [s for s in sources["sources"] if s["source_id"] == "trickybugs"]
    files = {"sources.json": encoded(sources), "taxonomy.json": encoded(taxonomy), "excluded_problems.json": split}
    for layer, entries in (("cases", cases), ("patterns", patterns), ("recipes", recipes)):
        files[layer+".jsonl"] = b"".join(encoded(e) for e in sorted(entries, key=lambda x:x["id"]))
    inventory = {k: {"sha256": sha(v), "bytes": len(v)} for k,v in sorted(files.items())}
    counts = {"cases":len(cases), "problems":len({c["problem"]["canonical_id"] for c in cases}),
              "patterns":len(patterns), "recipes":len(recipes), "verified_cases":sum(c["evidence_status"]=="locally_reproduced" for c in cases)}
    files["manifest.json"] = encoded({"schema_version":1, "build_id":"trickybugs-"+sha(encoded(inventory))[:16],
        "counts":counts,"scope":"TrickyBugs-only research snapshot","status":"research_only","split":"excluded_problems.json","files":inventory})
    if out.exists():
        raise FileExistsError(out)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        staging = Path(tmp)/"snapshot"
        staging.mkdir()
        for name, payload in files.items():
            (staging/name).write_bytes(payload)
        staging.rename(out)
    print(counts, sha(files["manifest.json"]))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("features", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    build(args.features, args.output)
