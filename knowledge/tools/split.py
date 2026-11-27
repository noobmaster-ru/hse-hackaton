"""Build and apply the problem-level evaluation split without loading semantic records."""

import argparse
import hashlib
import html
import json
import re
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit


def digest(data):
    return hashlib.sha256(data).hexdigest()


def text_bytes(value):
    if isinstance(value, bytes):
        return value
    return value.encode("utf-8")


def normalize_text(value):
    decoded = text_bytes(value).decode("utf-8", errors="replace")
    return " ".join(unicodedata.normalize("NFKC", decoded).split())


def title_key(title):
    text = normalize_text(html.unescape(title)).casefold()
    return re.sub(r"^[a-z]\d?\s*(?:[-–—]|\.\s)\s*", "", text)


def problem_key(value):
    key = str(value).strip().casefold()
    if key.startswith(("https://", "http://")):
        url = urlsplit(key)
        if url.hostname == "atcoder.jp" and "/tasks/" in url.path:
            return "atcoder:" + url.path.rstrip("/").split("/")[-1]
        if url.hostname in ("codeforces.com", "www.codeforces.com"):
            match = re.fullmatch(r"/(?:problemset/problem/(\d+)/(\w+)|(?:contest|gym)/(\d+)/problem/(\w+))/?", url.path)
            if match:
                contest, index = [part for part in match.groups() if part]
                return f"codeforces:{contest}/{index}"
        return key
    match = re.fullmatch(r"(?:cf|codeforces)[:/]([0-9]+)[:/_-]?([a-z][0-9]*)", key)
    if match:
        return "codeforces:" + "/".join(match.groups())
    return key


class SplitIndex:
    def __init__(self, rows, quarantine_ids=()):
        self.ids = set()
        self.titles = set()
        self.submissions = set()
        self.hashes = set()
        self.quarantine_ids = {problem_key(key) for key in quarantine_ids}
        for row in rows:
            self.ids.update(problem_key(key) for key in [row["problem_id"], *row.get("aliases", [])])
            self.titles.update(row.get("title_fingerprints", []))
            self.submissions.update(row.get("submission_ids", []))
            for field in ("statement_sha256", "statement_normalized_sha256", "code_sha256", "code_normalized_sha256"):
                self.hashes.update(row.get(field, []))

    @classmethod
    def load(cls, path, additional=None):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        rows = list(data["problems"])
        quarantine = list(data.get("quarantine_ids", []))
        if additional is not None:
            extra = json.loads(Path(additional).read_text(encoding="utf-8"))
            if isinstance(extra, dict):
                quarantine.extend(extra.get("quarantine_ids", []))
                extra = extra["problems"]
            rows.extend({"problem_id": item} if isinstance(item, str) else item for item in extra)
        return cls(rows, quarantine)

    def match(self, problem_id, *, aliases=(), title=None, statement=None, code=None, submission_id=None, hashes=()):
        keys = {problem_key(key) for key in (problem_id, *aliases)}
        if keys & self.ids:
            return "excluded_problem_id"
        if keys & self.quarantine_ids:
            return "quarantine_title_match"
        if submission_id is not None:
            scoped = str(submission_id).casefold()
            if ":" not in scoped:
                scoped = f"{problem_key(problem_id).split(':')[0]}:{scoped}"
            if scoped in self.submissions:
                return "excluded_submission_id"
        if title and digest(title_key(title).encode()) in self.titles:
            return "quarantine_title_match"
        if any(value in self.hashes for value in hashes):
            return "quarantine_fingerprint_match"
        for value in (statement, code):
            if value and (digest(text_bytes(value)) in self.hashes or digest(normalize_text(value).encode()) in self.hashes):
                return "quarantine_fingerprint_match"
        return None


def fingerprints(content):
    return (
        sorted({digest(data) for data in content}),
        sorted({digest(normalize_text(data).encode()) for data in content}),
    )


def record(problem_id, aliases, title, source, statement, programs, submissions):
    statements, normalized_statements = fingerprints([statement])
    codes, normalized_codes = fingerprints(programs)
    return {
        "problem_id": problem_id,
        "aliases": sorted(set(aliases)),
        "split": source,
        "title_fingerprints": [digest(title_key(title).encode())],
        "statement_sha256": statements,
        "statement_normalized_sha256": normalized_statements,
        "code_sha256": codes,
        "code_normalized_sha256": normalized_codes,
        "submission_ids": sorted(submissions),
    }


def build(root):
    cohort = root / "datasets/trickybugs50"
    manifest = json.loads((cohort / "manifest.json").read_text("utf-8"))
    provenance = json.loads((cohort / "provenance.json").read_text("utf-8"))["pairs"]
    historical_path = root / "reports/trickybugs50-20261124T212259Z-ykm09fx_/source-manifest.json"
    historical = json.loads(historical_path.read_text("utf-8"))
    tasks = {Path(row["statement"]).parent.name: row for row in manifest}
    if set(tasks) != {pair["task"] for pair in provenance} or len(tasks) != len(manifest):
        raise ValueError("Evaluation manifest and provenance differ")
    records = []
    for pair in provenance:
        paths = tasks[pair["task"]]
        data = {role: (cohort / loc).read_bytes() for role, loc in paths.items()}
        for role, value in data.items():
            full_path = (cohort / paths[role]).relative_to(root).as_posix()
            expected = pair["sha256"][role]
            if historical[full_path] != expected or expected not in (digest(value), digest(value.replace(b"\r\n", b"\n"))):
                raise ValueError(f"Evaluation provenance mismatch for {full_path}")
        pid = pair["trickybugs_id"]
        row = record("atcoder:" + pair["task"], ["trickybugs:" + pid, pair["task_url"]], pair["title"],
                     "trickybugs50", data["statement"], [data["submission"], data["reference"]],
                     ["trickybugs:" + pair["archive_sources"][role] for role in ("submission","reference")])
        row["statement_sha256"] = sorted(set(row["statement_sha256"] + [pair["archive_statement_sha256"],pair["sha256"]["statement"]]))
        row["code_sha256"] = sorted(set(row["code_sha256"] + [pair["sha256"]["submission"],pair["sha256"]["reference"]]))
        records.append(row)
    acceptance = root / "acceptance"
    for folder in sorted(acceptance.iterdir()):
        statement = folder / "statement.txt"
        if not statement.is_file():
            continue
        data = statement.read_bytes()
        title = data.decode("utf-8-sig").splitlines()[0]
        provenance_path = folder / "provenance.md"
        locators, submissions = [], []
        problem_id = "local:" + folder.name
        if provenance_path.exists():
            source = provenance_path.read_text("utf-8")
            locators = re.findall(r"https://codeforces\.com/contest/\d+/problem/[A-Z][0-9]*", source)
            submissions = ["codeforces:" + value for value in re.findall(r"codeforces\.com/contest/\d+/submission/(\d+)", source)]
            if locators:
                problem_id = problem_key(locators[0])
        records.append(record(problem_id, locators, title, "acceptance", data,
                              [(folder / "submission.cpp").read_bytes()], set(submissions)))
    cf_title_path = root / "knowledge/splits/codeforces-title-check.json"
    matches = json.loads(cf_title_path.read_text("utf-8"))["matches"]
    by_id = {r["problem_id"]: r for r in records}
    for item in matches:
        if item["title_sha256"] not in by_id[item["held_out"]]["title_fingerprints"]:
            raise ValueError(f"Catalog title fingerprint mismatch: {item['candidate']}")
    quarantine = sorted(item["candidate"] for item in matches if problem_key(item["candidate"]) != item["held_out"])
    openr1_path = root / "knowledge/splits/openr1-problem-aliases.json"
    for pair in json.loads(openr1_path.read_text("utf-8"))["relationships"]:
        canonical = problem_key(pair["canonical"])
        if canonical in by_id:
            row = by_id[canonical]
            row["aliases"] = sorted(set(row["aliases"] + [pair["alias"]]))
        elif canonical in {problem_key(key) for key in quarantine}:
            quarantine.append(pair["alias"])
        else:
            raise ValueError(f"Unknown affected Open-R1 problem ID: {canonical}")
    return {"schema_version": 1, "scope": "Known project evaluation manifests and acceptance pairs",
            "inputs": [p.relative_to(root).as_posix() for p in (cohort / "manifest.json", cohort / "provenance.json", historical_path, cf_title_path, openr1_path)],
            "quarantine_ids": sorted(set(quarantine)),
            "problems": sorted(records, key=lambda row: row["problem_id"])}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    output = args.output or root / "knowledge/excluded_problems.json"
    with output.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(build(root), stream, ensure_ascii=False, indent=2)
        stream.write("\n")
