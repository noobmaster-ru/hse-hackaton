"""Check sampled factual claims against the separately downloaded original files."""

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

try:
    from .split import problem_key
except ImportError:
    from split import problem_key


def safe_file(base, locator):
    path = (base / locator).resolve()
    if not path.is_relative_to(base.resolve()) or not path.is_file():
        raise ValueError(f"Invalid source file: {locator}")
    return path


def check_file(base, locator, checksum):
    path = safe_file(base, locator)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
            raise ValueError(f"Digest mismatch: {locator}")
    return path


def check_tricky(case, root):
    base = root / "TrickyBugs"
    prov = next(p for p in case["provenance"] if p["source_id"] == "trickybugs")
    metadata = json.loads(check_file(base, prov["record_locator"], prov["sha256"]).read_bytes())
    if problem_key(metadata["URL"]) != problem_key(case["problem"]["canonical_id"]):
        raise ValueError("Source URL and canonical problem differ")
    for role in ("submission", "reference"):
        check_file(base, case[role]["source_locator"], case[role]["sha256"])
    check_file(base, case["problem"]["statement_locator"], case["problem"]["statement_sha256"])
    src = Path(case["submission"]["source_locator"])
    if src.parts[:3] != ("problems", metadata["pid"], "buggy_programs"):
        raise ValueError("Mapped submission is outside its source problem")
    for ex in case["counterexamples"]:
        inp = check_file(base, ex["stdin_locator"], ex["stdin_sha256"])
        expected = check_file(base, ex["expected_stdout_locator"], ex["expected_stdout_sha256"])
        if inp.parent != expected.parent or inp.stem != expected.stem:
            raise ValueError("Input and expected output paths are from different pairs")
        if src.name not in metadata["test_program_mapping"][inp.name]:
            raise ValueError("No published test-to-submission mapping")
        if ex.get("expected_stdout") is not None and ex["expected_stdout"].encode() != expected.read_bytes():
            raise ValueError("Embedded expected output differs from original")
    return len(case["counterexamples"])


def select_json_rows(base, cases, locator):
    try:
        from .codehacks import rows as array_rows
    except ImportError:
        from codehacks import rows as array_rows
    by_file = {}
    for case in cases:
        ref = locator(case)
        if not ref:
            continue
        path, index = ref.split("#/", 1)
        by_file.setdefault(path, set()).add(int(index.split("/")[0]))
    found = {}
    for filename, indexes in by_file.items():
        for i, value in enumerate(array_rows(safe_file(base, filename))):
            if i in indexes:
                found[(filename, i)] = value
                indexes.remove(i)
                if not indexes:
                    break
        if indexes:
            raise ValueError(f"Missing JSON rows in {filename}: {indexes}")
    return found


def check_codehacks(cases, root):
    base = root / "Codehacks"
    def provenance(case):
        return next(p for p in case["provenance"] if p["source_id"] == "codehacks")
    def at(table, ref):
        name, index = ref.split("#/", 1)
        return table[name, int(index.split("/")[0])]
    def source_code_locator(case):
        loc = case["submission"].get("source_locator") or ""
        return loc if loc.startswith("submissionCode.json#/") else None
    hacks = select_json_rows(base, cases, lambda c: provenance(c)["record_locator"])
    codes = select_json_rows(base, cases, source_code_locator)
    statements = select_json_rows(base, cases, lambda c: c["problem"].get("statement_locator"))
    needed_urls = {int(provenance(c)["submission_url_locator"].split("#L")[1]) for c in cases}
    with safe_file(base, "submissionUrls.txt").open() as stream:
        urls = {i: line.strip().split() for i, line in enumerate(stream, 1) if i in needed_urls}
    verified = {}
    for case in cases:
        prov = provenance(case)
        hack = at(hacks, prov["record_locator"])
        prob = hack["problem"]
        pid = problem_key(f"codeforces:{prob['contestId']}/{prob['index']}")
        observed_ids = [case["problem"]["canonical_id"], *case["problem"].get("aliases", [])]
        if pid not in {problem_key(item) for item in observed_ids} or prov["hack_id"] != hack["id"]:
            raise ValueError(f"Codehacks identity mismatch in {case['id']}")
        if hack["verdict"] != "HACK_SUCCESSFUL" or hack["judgeProtocol"]["verdict"] != "Successful hacking attempt":
            raise ValueError("Source hack status mismatch")
        sid = case["submission"]["id"]
        contest = str(prob["contestId"])
        if urls[int(prov["submission_url_locator"].split("#L")[1])] != [contest, str(hack["id"]), f"/contest/{contest}/submission/{sid}"]:
            raise ValueError("Original hack-target URL mapping differs")
        statement_row = at(statements, case["problem"]["statement_locator"])
        if hashlib.sha256(statement_row["statement"].encode()).hexdigest() != case["problem"]["statement_sha256"]:
            raise ValueError("Statement digest mismatch")
        if source_code_locator(case):
            code = at(codes, source_code_locator(case))
            if str(code["submissionID"]) != sid or hashlib.sha256(code["sourceCode"].encode()).hexdigest() != case["submission"]["sha256"]:
                raise ValueError("Linked source differs from Figshare")
        protocol = hack["judgeProtocol"]["protocol"]
        if hashlib.sha256(protocol.encode()).hexdigest() != prov["protocol_sha256"] or not protocol.startswith("Solution verdict:\nWRONG_ANSWER\n"):
            raise ValueError("Judge protocol mismatch")
        test = case["counterexamples"][0]
        chunks = re.split(r"\n\n(?:Input|Output|Answer|Time):\n", protocol)
        if len(chunks) != 5:
            raise ValueError("Ambiguous protocol framing")
        for label, value in zip(("stdin", "actual_stdout", "expected_stdout"), chunks[1:4]):
            if hashlib.sha256(value.encode()).hexdigest() != test[label + "_sha256"]:
                raise ValueError("Judge protocol section digest differs")
            if test.get(label) is not None and test[label] != value:
                raise ValueError("Embedded protocol section differs")
        verified[case["id"]] = {"source": "codehacks", "verified_protocol_test_and_target_submission": True,
                                "source_code_available_and_checked": bool(source_code_locator(case))}
    return verified


def check_openr1(cases, root):
    import pyarrow.parquet as pq
    base = root / "Open-R1-Codeforces-Submissions"
    requests = defaultdict(dict)
    lookup = {}
    for case in cases:
        prov = next(p for p in case["provenance"] if p["source_id"] == "openr1")
        for role, locator in (("submission", prov["record_locator"]), ("reference", prov["reference_locator"])):
            match = re.fullmatch(r"([\w.-]+/[\w.-]+\.parquet)#row=(\d+)", locator)
            if not match:
                raise ValueError(f"Invalid original Parquet row reference for {case['id']}: {locator}")
            path, offset = match[1], int(match[2])
            requests[path][offset] = None
            lookup[(case["id"], role)] = (path, offset)
    cols = ["problem_id", "contestId", "problem_index", "submission_id", "programmingLanguage", "verdict", "source"]
    for loc, requested in requests.items():
        f = pq.ParquetFile(safe_file(base, loc))
        base_row = 0
        for group in range(f.num_row_groups):
            after = base_row + f.metadata.row_group(group).num_rows
            offsets = [n for n in requested if base_row <= n < after]
            if offsets:
                table = f.read_row_group(group, columns=cols)
                for n in offsets:
                    requested[n] = table.slice(n - base_row, 1).to_pylist()[0]
            base_row = after
    verified = {}
    for case in cases:
        canon = problem_key(case["problem"]["canonical_id"])
        observed_ids = {canon, *(problem_key(k) for k in case["problem"].get("aliases", []))}
        raw_problem_ids = []
        for role, verdict in (("submission", "WRONG_ANSWER"), ("reference", "OK")):
            path, offset = lookup[case["id"], role]
            row = requests[path][offset]
            if row is None or row["verdict"] != verdict or "++" not in row["programmingLanguage"]:
                raise ValueError(f"Open-R1 verdict, language or offset differs for {case['id']}")
            if problem_key("codeforces:" + row["problem_id"]) not in observed_ids:
                raise ValueError(f"Open-R1 problem ID differs for {case['id']}")
            if case[role].get("id") and str(row["submission_id"]) != case[role]["id"]:
                raise ValueError(f"Open-R1 submission ID differs for {case['id']}")
            if hashlib.sha256(row["source"].encode()).hexdigest() != case[role]["sha256"]:
                raise ValueError(f"Open-R1 full source digest differs for {case['id']}")
            raw_problem_ids.append(f"{row['contestId']}/{row['problem_index']}")
        verified[case["id"]] = {"source": "openr1", "verified_wa_and_ac_source_rows": True,
                                "original_contest_and_index": raw_problem_ids}
    return verified


def audit(snapshot, datasets, sample):
    wanted = set(sample["sample_case_ids"])
    selected = {}
    with (snapshot / "cases.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row["id"] in wanted:
                selected[row["id"]] = row
    if wanted != set(selected):
        raise ValueError("Sample does not resolve to snapshot")
    results = {}
    cf_cases = []
    r1_cases = []
    for cid, row in sorted(selected.items()):
        sources = [p["source_id"] for p in row["provenance"]]
        if "trickybugs" in sources:
            linked_tests = check_tricky(row, datasets)
            results[cid] = {"source": "trickybugs", "verified_mapping_and_input_output_hashes": linked_tests}
        if "codehacks" in sources:
            cf_cases.append(row)
        if "openr1" in sources:
            r1_cases.append(row)
    if cf_cases:
        results.update(check_codehacks(cf_cases, datasets))
    if r1_cases:
        for cid, verification in check_openr1(r1_cases, datasets).items():
            if cid in results:
                results[cid]["additional_source"] = verification
            else:
                results[cid] = verification
    return {"selected_cases": len(wanted), "raw_cases_checked": len(results), "cases": results}


def full_audit(snapshot, datasets):
    case_path = snapshot / "cases.jsonl"
    sources = {}
    with case_path.open(encoding="utf-8") as stream:
        for line in stream:
            case = json.loads(line)
            if case["id"] in sources:
                raise ValueError(f"Duplicate case ID {case['id']}")
            sources[case["id"]] = {p["source_id"] for p in case["provenance"]}
    ids = sorted(sources)
    observations = audit(snapshot, datasets, {"sample_case_ids": ids})["cases"]
    if set(observations) != set(ids):
        raise ValueError("Incomplete source coverage")
    counts = Counter(src for items in sources.values() for src in items)
    mapped = sum(row.get("verified_mapping_and_input_output_hashes", 0) for row in observations.values())
    codehacks_codes = sum(row.get("source_code_available_and_checked", False) for row in observations.values())
    # Count comparisons, including shared files that were checked again for distinct records.
    # TrickyBugs: mapping + statement + two programs per case, input and output per test.
    # Codehacks: statement, protocol, three sections, plus participant code when available.
    # Open-R1: original submitted code for each of the two rows.
    comparisons = (4 * counts["trickybugs"] + 2 * mapped + 5 * counts["codehacks"]
                   + codehacks_codes + 2 * counts["openr1"])
    return {
        "scope": "Every final case compared to local original release files. Code and checksum operations only; no binary executions or independent input-validity checks in this audit.",
        "snapshot_cases_sha256": hashlib.sha256(case_path.read_bytes()).hexdigest(),
        "sorted_case_ids_sha256": hashlib.sha256(("\n".join(ids) + "\n").encode()).hexdigest(),
        "case_id_digest_format": "UTF-8 lexicographically ordered case IDs, one LF after each ID",
        "unique_cases_checked": len(observations),
        "case_source_links_checked": dict(sorted(counts.items())),
        "trickybugs_source_mappings_checked": mapped,
        "codehacks_protocol_sections_checked": 3 * counts["codehacks"],
        "codehacks_target_submission_url_joins_checked": counts["codehacks"],
        "codehacks_original_source_hashes_checked": codehacks_codes,
        "openr1_parquet_rows_checked": 2 * counts["openr1"],
        "total_digest_comparisons_including_repeated_artifacts": comparisons,
        "historical_test_links_checked": mapped + counts["codehacks"],
        "findings": [],
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=Path)
    cli.add_argument("datasets", type=Path)
    cli.add_argument("sample", type=Path, nargs="?")
    cli.add_argument("output", type=Path)
    cli.add_argument("--all", action="store_true", help="Audit every case and write compact counts")
    args = cli.parse_args()
    if args.all == bool(args.sample):
        cli.error("Pass either a sample JSON file or --all")
    if args.all:
        result = full_audit(args.snapshot, args.datasets)
    else:
        result = audit(args.snapshot, args.datasets, json.loads(args.sample.read_bytes()))
    with args.output.open("w", encoding="utf-8", newline="\n") as out:
        json.dump(result, out, indent=2, sort_keys=True)
        out.write("\n")
