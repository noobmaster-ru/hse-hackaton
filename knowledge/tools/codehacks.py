"""Import the Codehacks v2 Figshare release offline. All source files are data."""

import argparse
import collections
import hashlib
import json
import re
from pathlib import Path

try:
    from .split import SplitIndex
    from .codehacks_review import ADAPTATIONS, REVIEW
except ImportError:
    from split import SplitIndex
    from codehacks_review import ADAPTATIONS, REVIEW


def rows(path):
    """Stream an ordinary JSON array, preserving the author's zero-based row order."""
    decoder = json.JSONDecoder()
    with path.open(encoding="utf-8") as stream:
        if stream.read(1) != "[":
            raise ValueError(f"Expected a JSON array in {path}")
        buf = ""
        at = 0
        first = True
        while True:
            if len(buf) - at < 4096:
                buf = buf[at:] + stream.read(1 << 18)
                at = 0
            while at < len(buf) and buf[at].isspace():
                at += 1
            if buf[at:at + 1] == "]":
                if (buf[at + 1:] + stream.read()).strip():
                    raise ValueError("Trailing JSON content")
                return
            if not first:
                if buf[at:at + 1] != ",":
                    raise ValueError("Missing JSON array separator")
                at += 1
            first = False
            while True:
                while at < len(buf) and buf[at].isspace():
                    at += 1
                try:
                    item, end = decoder.raw_decode(buf, at)
                    break
                except json.JSONDecodeError:
                    extra = stream.read(1 << 18)
                    if not extra:
                        raise
                    buf = buf[at:] + extra
                    at = 0
            at = end
            yield item


def dump(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def canonical(contest, index):
    return f"codeforces:{contest}/{str(index).upper()}"


def locate(base, deny):
    desc, codes, urls = {}, {}, {}
    collisions = set()
    blocked = {}
    variants = collections.defaultdict(dict)
    for i, d in enumerate(rows(base / "problemDescriptions.json")):
        pid = canonical(d["contestId"], d["index"])
        desc.setdefault(pid, (i, d))
        reason = deny.match(pid, aliases=[d["url"]], title=d["title"], statement=d["statement"])
        if reason:
            blocked[pid] = reason
    with (base / "submissionUrls.txt").open() as stream:
        for line, txt in enumerate(stream, 1):
            cols = txt.split()
            if len(cols) != 3 or not all(x.isdigit() for x in cols[:2]):
                continue
            match = re.fullmatch(r"/contest/([0-9]+)/submission/([0-9]+)", cols[2])
            if not match or match[1] != cols[0]:
                continue
            hack, pair = int(cols[1]), (int(cols[0]), int(match[2]))
            if hack in urls and urls[hack][:2] != pair:
                collisions.add(hack)
            urls[hack] = (*pair, line)
    for hack in collisions:
        del urls[hack]
    for i, row in enumerate(rows(base / "submissionCode.json")):
        codes[row["submissionID"]] = (i, row)
    stats = collections.Counter()
    problem_ids, verdicts, known_submissions = set(), collections.Counter(), set()
    for row in rows(base / "codehacks.json"):
        prob = row["problem"]
        pid = canonical(prob["contestId"], prob["index"])
        problem_ids.add(pid)
        stats["rows"] += 1
        sol = re.match(r"Solution verdict:\s*([A-Z_]+)", row.get("judgeProtocol", {}).get("protocol", ""))
        verdicts[sol[1] if sol else "unreported"] += 1
        reason = deny.match(pid, title=prob["name"])
        target = urls.get(row["id"])
        if target and str(target[0]) == str(prob["contestId"]):
            sid = target[1]
            known_submissions.add(sid)
            stats["resolved_submission_url_rows"] += 1
            src = codes.get(sid)
            reason = reason or deny.match(pid, submission_id=sid, code=src[1]["sourceCode"] if src else None)
            if src:
                stats["resolved_source_code_rows"] += 1
                if sol and sol[1] == "WRONG_ANSWER":
                    variants[pid][sid] = prob["name"]
        if reason:
            blocked[pid] = reason
    stats["unique_problems"] = len(problem_ids)
    stats["unique_resolved_submissions"] = len(known_submissions)
    stats["description_problem_ids"] = len(desc)
    stats["source_code_records"] = len(codes)
    stats["conflicting_url_hack_ids"] = len(collisions)
    return desc, codes, urls, blocked, stats, verdicts, variants


def transcript(protocol):
    """Recover the text in each published section, preserving its own trailing newline."""
    body = protocol
    segments = []
    for boundary in ("Checker", "Input", "Output", "Answer", "Time", "Memory"):
        marker = f"\n\n{boundary}:\n"
        if body.count(marker) != 1:
            return None
        head, body = body.split(marker, 1)
        segments.append(head)
    if segments[0] != "Solution verdict:\nWRONG_ANSWER" or not segments[2].strip():
        return None
    return tuple(segments[2:5])


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def numeric(value):
    tokens = value.split()
    return (value.isascii() and bool(tokens)
            and all(NUMBER.fullmatch(token) for token in tokens))


NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def lines(path, items):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for item in items:
            stream.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")


def construct(item, code, description, url):
    i, row, sections = item
    problem = row["problem"]
    hid = row["id"]
    sid = url[1]
    source_path = f"submissionCode.json#/{code[0]}/sourceCode" if code else None
    pointer = f"codehacks.json#/{i}"
    protocol = pointer + "/judgeProtocol/protocol"
    source_url = f"submissionUrls.txt#L{url[2]}"
    canonical_id = canonical(problem["contestId"], problem["index"])
    cid = f"C-codehacks-{sid}-{hid}"
    inp, actual, answer = sections
    def literal(value):
        return value if numeric(value) and len(value.encode("utf-8")) <= 512 else None
    test = {
        "stdin": literal(inp), "expected_stdout": literal(answer), "actual_stdout": literal(actual),
        "stdin_sha256": digest(inp), "expected_stdout_sha256": digest(answer), "actual_stdout_sha256": digest(actual),
        "stdin_locator": protocol + "::Input", "expected_stdout_locator": protocol + "::Answer",
        "actual_stdout_locator": protocol + "::Output", "failure_mode": "WA",
        "comparison_method": "historical_official_checker", "verification_status": "source_confirmed",
        "input_validity_status": "source_judged", "evidence_refs": [pointer, source_url],
    }
    d = description[1] if description else None
    c = code[1] if code else None
    case = {
        "id": cid,
        "problem": {"canonical_id": canonical_id, "title": problem["name"], "summary": None,
                    "tags": problem.get("tags", []), "constraints": [], "input_structure": None,
                    "output_semantics": None, "statement_artifact": None,
                    "statement_locator": f"problemDescriptions.json#/{description[0]}/statement" if d else None,
                    "statement_sha256": digest(d["statement"]) if d else None},
        "submission": {"id": str(sid), "language": c["programmingLanguage"] if c else None,
                       "verdict": "WRONG_ANSWER", "source_artifact": None, "source_locator": source_path,
                       "sha256": digest(c["sourceCode"]) if c else None},
        "reference": {"relation": "missing", "verdict": None, "source_artifact": None, "sha256": None},
        "bug": {"summary": None, "wrong_assumption": None, "mechanism": None, "wrong_code_excerpt": None,
                "correct_code_excerpt": None, "root_cause_status": "unknown", "generalization": None},
        "counterexamples": [test], "pattern_ids": [], "recipe_ids": [], "evidence_status": "source_confirmed",
        "provenance": [{"source_id": "codehacks", "record_locator": pointer, "submission_url_locator": source_url,
                        "license_status": "figshare_cc_by_4_0_derivatives_and_numeric_data_only",
                        "hack_id": hid, "protocol_sha256": digest(row["judgeProtocol"]["protocol"])}],
    }
    if hid not in REVIEW:
        return case, None, None
    (expected_sid, slug, name, summary, proof, signal, precondition, trigger, steps, validity,
     exception, verify, algo, structure, task) = REVIEW[hid]
    if expected_sid != sid or code is None:
        raise ValueError(f"Review source mismatch for {hid}")
    pid, rid = "P-" + slug, "R-" + slug
    case["problem"].update(summary=summary, input_structure=structure, output_semantics=task)
    assumption, parameter, meaning, values, variant, effect = ADAPTATIONS[hid]
    case["bug"].update(summary=name, wrong_assumption=assumption, mechanism=proof, root_cause_status="supported",
                       generalization=trigger)
    case.update(pattern_ids=[pid], recipe_ids=[rid])
    pattern = {"id": pid, "name": name, "category": "algorithmic", "algorithm_tags": [algo],
               "problem_tags": [task], "data_structure_tags": [structure], "aliases": [],
               "description": name + ". " + signal, "wrong_assumption": assumption, "code_signals": [signal],
               "preconditions": [precondition], "trigger_conditions": [trigger], "non_applicable_when": [exception],
               "failure_modes": ["WA"], "attack_summary": trigger, "case_ids": [cid], "recipe_ids": [rid],
               "knowledge_status": "supported"}
    recipe = {"id": rid, "name": trigger.rstrip("."), "pattern_ids": [pid], "case_ids": [cid],
              "input_structure_tags": [structure], "preconditions": [precondition],
              "parameters": [{"name": parameter, "description": meaning, "suggested_values": values}],
              "construction_steps": steps.split("|"), "validity_constraints": [validity],
              "variants": [variant], "non_applicable_when": [exception], "expected_effect": effect,
              "verification_hint": verify, "pseudocode": None, "knowledge_status": "hypothesis"}
    return case, pattern, recipe


def build(base, out, split_file, located):
    desc, codes, urls, blocked, stats, verdicts, _ = located
    rejects = collections.Counter()
    chosen = {}
    coded_problems = set()
    eligible = 0
    seen_excluded = set()
    for i, row in enumerate(rows(base / "codehacks.json")):
        prob = row["problem"]
        pid = canonical(prob["contestId"], prob["index"])
        if pid in blocked:
            rejects["split"] += 1
            seen_excluded.add(pid)
            continue
        if row.get("verdict") != "HACK_SUCCESSFUL" or row.get("judgeProtocol", {}).get("verdict") != "Successful hacking attempt":
            rejects["missing_successful_hack_evidence"] += 1
            continue
        raw = row["judgeProtocol"]["protocol"]
        if not raw.startswith("Solution verdict:\nWRONG_ANSWER\n"):
            rejects["not_functional_wrong_answer"] += 1
            continue
        if "interactive" in prob["name"].lower() or "interactive" in prob.get("tags", []):
            rejects["interactive"] += 1
            continue
        link = urls.get(row["id"])
        if not link or link[0] != prob["contestId"]:
            rejects["unresolved_target_url_or_contest"] += 1
            continue
        parts = transcript(raw)
        if not parts or "..." in raw or any("\x00" in part for part in parts):
            rejects["ambiguous_or_incomplete_protocol"] += 1
            continue
        if pid not in desc:
            rejects["no_matching_statement_record"] += 1
            continue
        code = codes.get(link[1])
        if code:
            coded_problems.add(pid)
            key = (pid, digest(code[1]["sourceCode"]))
        else:
            key = (pid, "")
        order = (row["id"] not in REVIEW, not numeric(parts[0]), len(parts[0]), row["id"])
        old = chosen.get(key)
        if old is None or order < old[0]:
            chosen[key] = (order, (i, row, parts), code, link)
        eligible += 1
    cases, patterns, recipes = [], [], []
    for (pid, source_sha), (_, item, code, link) in sorted(chosen.items()):
        if not source_sha and pid in coded_problems:
            continue
        case, pattern, recipe = construct(item, code, desc[pid], link)
        cases.append(case)
        if pattern:
            patterns.append(pattern)
            recipes.append(recipe)
    if len(patterns) != len(REVIEW):
        eligible_review = set(REVIEW) - {c["provenance"][0]["hack_id"] for c in cases}
        if any(not any(str(sid)==str(REVIEW[h][0]) and pid in blocked
                       for pid, sids in located[-1].items() for sid in sids) for h in eligible_review):
            raise ValueError(f"Reviewed cases missing after selection: {eligible_review}")
    rejects["representative_selection_and_duplicate_sources"] = eligible - len(cases)
    if sum(rejects.values()) + len(cases) != stats["rows"]:
        raise ValueError("Unbalanced import counts")
    for name, entries in (("cases", cases), ("pattern_proposals", patterns), ("recipe_proposals", recipes)):
        lines(out / (name + ".jsonl"), sorted(entries, key=lambda c: c["id"]))
    lines(out / "errors.jsonl", ({"problem_id": p, "reason": reason} for p, reason in sorted(blocked.items())))
    dump(out / "blocked_cf.json", sorted(blocked))
    input_files = ["codehacks.json", "problemDescriptions.json", "submissionUrls.txt", "submissionCode.json", "README.md"]
    stats.update(accepted_cases=len(cases), accepted_problems=len({c["problem"]["canonical_id"] for c in cases}),
                 cases_with_linked_code=sum(c["submission"]["sha256"] is not None for c in cases),
                 cases_with_inline_numeric_input=sum(c["counterexamples"][0]["stdin"] is not None for c in cases),
                 reviewed_mechanisms=len(patterns), split_affected_hack_problems=len(seen_excluded),
                 eligible_before_selection=eligible, source_confirmed=len(cases), locally_reproduced=0)
    dump(out / "stats.json", {"counts": stats, "exclusions": rejects, "solution_verdicts": verdicts,
         "release": "10.6084/m9.figshare.24773754.v2", "archive_sha256": "af709d8eea462d374d787f08f6c8a4a4a776faab8cef5592527fb2312e6708bb",
         "file_count": sum(p.is_file() for p in base.rglob("*")), "input_sha256": {f:file_sha(base/f) for f in input_files},
         "description_rows": sum(1 for _ in rows(base/"problemDescriptions.json")), "url_file_lines": sum(1 for _ in (base/"submissionUrls.txt").open()),
         "evidence": "Historical checker decision in the published protocol. Numeric strings preserve decoded protocol sections. Original judge transport bytes, independent input validity and local execution are unverified.",
         "selection": "One representative per problem and distinct published source text; otherwise one linked target per problem. Rank reviewed, then numeric input, then shortest input, then lowest hack ID. Unknown causes have no semantic links.",
         "join": "Join codehacks.id to submissionUrls hack ID and verify contest against problem.contestId; join submission ID to submissionCode.submissionID. The misleading submissionCode.hackId stores contest ID. Problem-wide Code4Bench fixture sets are not linked failure evidence.",
         "published_fields": "Problem title and CF tags; versioned statement/input/output descriptions in HTML; target source and language for a minority. Judge verdict, rendered input, participant output, jury answer and checker diagnostics. No identified fixed submission or independent code oracle used.",
         "license": "Figshare CC BY 4.0. Attribution: Max Hort and Leon Moonen. Third-party submissions, statements and nonnumeric test text represented by pointers and hashes. Competition permission not established."})
    outputs = ["cases.jsonl", "pattern_proposals.jsonl", "recipe_proposals.jsonl", "stats.json", "errors.jsonl", "blocked_cf.json"]
    dump(out / "DONE.json", {"source_id": "codehacks", "shard_id": "codehacks-all", "schema_version": 1,
         "input_split_sha256": file_sha(split_file), "input_records": stats["rows"], "accepted": len(cases),
         "sha256": {f: file_sha(out/f) for f in outputs}})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("split", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--inventory", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    data = locate(args.corpus, SplitIndex.load(args.split))
    desc, codes, urls, blocked, stats, verdicts, variants = data
    if args.inventory:
        dump(args.output / "blocked_cf.json", sorted(blocked))
        print(json.dumps([stats, verdicts, blocked], sort_keys=True))
    else:
        build(args.corpus, args.output, args.split, data)
        print((args.output / "stats.json").read_text())
