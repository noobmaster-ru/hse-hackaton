"""Build the offline TrickyBugs shard from its extracted v2.0 release."""

import argparse
from collections import Counter, defaultdict
import difflib
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

from split import SplitIndex, normalize_text


def dump(path, record):
    path.write_bytes((json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode())


def lines(path, records):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stable_id(pid, filename):
    return f"C-trickybugs-{pid}-{filename.replace('.', '-')}"


def inspect_changes(p, programs):
    suggestions = []
    for f in programs:
        fixed = p / "fixed_programs" / f.parent.name / f.name
        if not fixed.exists() or max(f.stat().st_size, fixed.stat().st_size) > 1600:
            continue
        before = f.read_text(errors="replace").splitlines()
        after = fixed.read_text(errors="replace").splitlines()
        delta = [line for line in difflib.ndiff(before, after) if line[:2] in ("+ ", "- ")]
        if 1 <= len(delta) <= 5 and sum(len(line) for line in delta) < 230:
            suggestions.append((len(delta), f.as_posix(), delta))
    if suggestions:
        _, file, delta = min(suggestions)
        print(p.name, "/".join(file.split("/")[-2:]), " | ".join(delta))


def scan(root, split, out, inspect=False, annotations=None, observations=None):
    out.mkdir(parents=True, exist_ok=True)
    counts, reasons = Counter(), Counter()
    rejected, cases = [], []
    normalized_seen = set()
    for p in sorted((root / "problems").iterdir()):
        meta_path = p / "metainfo.json"
        meta = json.loads(meta_path.read_bytes())
        if meta["pid"] != p.name or urlsplit(meta["URL"]).hostname != "atcoder.jp":
            raise ValueError(f"Unexpected source identifier {p.name}")
        task = "atcoder:" + meta["URL"].rstrip("/").split("/")[-1]
        aliases = ["trickybugs:" + p.name, meta["URL"]]
        buggy = sorted(q for q in (p / "buggy_programs").rglob("*") if q.is_file())
        counts["input_problems"] += 1
        counts["input_submissions"] += len(buggy)
        reason = split.match(task, aliases=aliases)
        statement = p / "problem_description.txt"
        if not reason:
            reason = split.match(task, statement=statement.read_bytes())
        if not reason:
            for source in [*buggy, *sorted((p / "fixed_programs").rglob("*")), *sorted((p / "reference_programs").glob("*"))]:
                if source.is_file():
                    reason = split.match(task, code=source.read_bytes(), submission_id="trickybugs:" + source.relative_to(root).as_posix())
                    if reason:
                        break
        if reason:
            reasons[reason] += len(buggy)
            counts["excluded_problems"] += 1
            counts["excluded_submissions"] += len(buggy)
            rejected.append({"problem_id": task, "reason": reason, "submission_count": len(buggy)})
            continue
        if inspect:
            inspect_changes(p, buggy)
            continue
        counts["eligible_problems"] += 1
        loc = lambda file: file.relative_to(root).as_posix()
        mapped = defaultdict(list)
        for testname, submissions in sorted(meta["test_program_mapping"].items()):
            if Path(testname).name != testname or not testname.endswith(".in"):
                raise ValueError(f"Unexpected test name in {p.name}")
            stdin = p / "additional_test_cases" / testname
            stdout = stdin.with_suffix(".out")
            problem = None
            if not stdin.is_file() or not stdout.is_file():
                problem = "missing_mapped_test_file"
            elif p.name == "p03573":
                nums = list(map(int, stdin.read_bytes().split()))
                if len(nums) != 3 or len(set(nums)) != 2 or not all(-100 <= n <= 100 for n in nums):
                    problem = "violates_published_input_constraints"
            if problem:
                rejected.append({"problem_id":task, "reason":problem,"record_locator":loc(meta_path)+"#/test_program_mapping/"+testname,
                                 "mapping_entries":len(submissions)})
                counts[problem] += 1
                continue
            for name in submissions:
                mapped[name].append((stdin, stdout))
        sums = {}
        def checksum(file):
            if file not in sums:
                sums[file] = sha(file)
            return sums[file]
        for f in buggy:
            if not mapped[f.name]:
                counts["unmapped_submissions"] += 1
                continue
            dedup = (task, hashlib.sha256(normalize_text(f.read_bytes()).encode()).hexdigest(),
                     tuple((checksum(i), checksum(o)) for i, o in mapped[f.name]))
            if dedup in normalized_seen:
                counts["duplicate_submissions"] += 1
                continue
            normalized_seen.add(dedup)
            fixed = p / "fixed_programs" / f.parent.name / f.name
            ref = fixed if fixed.is_file() else min((p / "reference_programs").glob("*.cpp"))
            cid = stable_id(p.name, f.name)
            tests = []
            for stdin, expected in mapped[f.name]:
                pointer = loc(meta_path) + "#/test_program_mapping/" + stdin.name
                tests.append({"stdin":None,"expected_stdout":None,"actual_stdout":None,
                              "stdin_locator":loc(stdin),"expected_stdout_locator":loc(expected),
                              "stdin_sha256":checksum(stdin),"expected_stdout_sha256":checksum(expected),
                              "failure_mode":"unspecified","input_validity_status":"unverified",
                              "comparison_method":"source_differential_testing","verification_status":"source_confirmed",
                              "evidence_refs":[pointer, loc(f)]})
            case = {"id":cid,"problem":{"canonical_id":task,"aliases":aliases,"title":None,"summary":None,"tags":[],
                                        "input_structure":None,"constraints":[],"output_semantics":None,
                                        "statement_artifact":None,"statement_locator":loc(statement),"statement_sha256":checksum(statement)},
                    "submission":{"id":p.name+"/"+f.name,"language":f.parent.name,"verdict":None,"sha256":checksum(f),
                                  "source_artifact":None,"source_locator":loc(f)},
                    "reference":{"relation":"same_submission_fix" if ref == fixed else "independent_reference",
                                 "verdict":None,"source_artifact":None,"source_locator":loc(ref),"sha256":checksum(ref)},
                    "bug":{"summary":None,"wrong_assumption":None,"mechanism":None,"wrong_code_excerpt":None,
                           "correct_code_excerpt":None,"root_cause_status":"unknown","generalization":None},
                    "counterexamples":tests,"pattern_ids":[],"recipe_ids":[],"evidence_status":"source_confirmed",
                    "provenance":[{"source_id":"trickybugs","record_locator":loc(meta_path),"submission_locator":loc(f),
                                   "license_status":"metadata_and_derived_only","sha256":checksum(meta_path)}]}
            if annotations and cid in annotations:
                annotation = annotations[cid]
                case["problem"].update(annotation["problem"])
                case["bug"].update(annotation["bug"])
                for field in ("pattern_ids","recipe_ids"):
                    case[field] = annotation[field]
            if observations and cid in observations:
                result = observations[cid]
                test = next(t for t in tests if t["stdin_sha256"] == result["stdin_sha256"])
                test.update(result)
                case["evidence_status"] = "locally_reproduced"
            cases.append(case)
    if inspect:
        return
    counts["accepted_cases"] = len(cases)
    counts["accepted_problems"] = len({c["problem"]["canonical_id"] for c in cases})
    counts["test_links"] = sum(len(c["counterexamples"]) for c in cases)
    counts["classified_cases"] = sum(bool(c["pattern_ids"]) for c in cases)
    counts["reproduced_cases"] = sum(c["evidence_status"] == "locally_reproduced" for c in cases)
    lines(out / "cases.jsonl", sorted(cases, key=lambda c:c["id"]))
    lines(out / "errors.jsonl", rejected)
    dump(out / "stats.json", {"counts":dict(counts),"exclusions":dict(reasons),
         "release":"10.5281/zenodo.10252289","archive_md5":"93d10f3872957c2a3e549cb0d74e3275",
         "scope":"Full release metadata, publication-linked tests and references. Semantically labelled cases are explicitly identified."})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("split", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--inspect",action="store_true")
    args = parser.parse_args()
    curated = Path(__file__).with_name("tricky_curated.json")
    rows = json.loads(curated.read_bytes()) if curated.exists() else {}
    obs = args.output/"replays.json"
    observations = json.loads(obs.read_bytes()) if obs.exists() else {}
    scan(args.source, SplitIndex.load(args.split), args.output, args.inspect, rows.get("annotations"), observations)
    if not args.inspect:
        for key in ("pattern_proposals","recipe_proposals"):
            lines(args.output/(key+".jsonl"),rows.get(key,[]))
        names = ["cases.jsonl","errors.jsonl","stats.json","pattern_proposals.jsonl","recipe_proposals.jsonl"]
        dump(args.output/"DONE.json", {"shard_id":"trickybugs-all","sha256":{s:sha(args.output/s) for s in names}})
