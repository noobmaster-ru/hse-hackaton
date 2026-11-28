"""Read and authenticate a local v1 competitive-programming knowledge snapshot."""
from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit


class KnowledgeError(ValueError):
    """Stable diagnostic for an unavailable strategy."""


POLICY = "contest-math-cards-v1.1"
REQUIRED = ("patterns.jsonl", "cases.jsonl", "recipes.jsonl", "taxonomy.json",
            "sources.json", "excluded_problems.json")
OPTIONAL = ("reports/coverage.json", "reports/openr1_inventory.json", "reports/quality.json",
            "schemas/case.schema.json", "schemas/manifest.schema.json", "schemas/pattern.schema.json",
            "schemas/recipe.schema.json", "splits/codeforces-title-check.json",
            "splits/openr1-problem-aliases.json")
BUILD_REPORT = "reports/BUILD_REPORT.md"
# The v1 build report documents the exclusion before annotation. Bind this claim
# to the actual inspected build and split, never to a self-declared corpus flag.
SPLIT_EVIDENCE = ("088b6784c700b0754364d4d619366f9fe8369ee202ad022465077e157eb0855f",
                  "67289426adb2e19bcd949f37f56e65a9a8765dbf87477e47ebb9223e4cde55aa")
# Exact release built from the pre-excluded TrickyBugs shard and derived features.
TRICKY_MANIFEST = "5819490b31df920c262917a1b62605f033d9b4c1883001bc126caf84ff8eb9a1"
RESEARCH_LICENSES = {
    "trickybugs": "metadata_and_derived_only",
    "codehacks": "figshare_cc_by_4_0_derivatives_and_numeric_data_only",
    "openr1": "derived_metadata_only",
}
# Positive content attestations for the reviewed mathematical/algorithmic WA cards.
# Each digest binds the pattern AND all its original linked cases and recipes.
# JSONL order does not affect these digests. New material requires card review.
REVIEWED_GROUPS = frozenset("""
1ac8337d4f77729dec2a590eee2bf0bd8073c8289e845a1cfb0cdd2858a948d2
1b35d03cec301dae04e8ed862eb5b87511ab64f30856fff5cf33ae800c9fc96d
2ee5df77aa77bf4ae69f4f1d46a7e7102153ab51c189a74fa5b49cd779e8de9d
3b0ed697f0a3e2a340cabad6b55c774fbb50077520adef4acf798f765ed6b87e
3b170453ad4025152cb9dfa3252b31f88ef14c579b4ec53e59634bd689049606
3b210d6f2b4296638981b1337b6ba2a173dbb7fbd60269d49935f56ffda45f48
3b3389b45abd898f25678f76ee589197022f14cc153a9f5e22531dfe50633d69
3d353b030fb89c803576922321cd2d2f07e16e38a1c2446ff35a5c061363fb3b
4242c077027196199900512803f6b1cb3f0c8f26a0ed909326ec163338b9b7d1
478dcaf18ed6868dafcc9f08fb773724666f8be1d118b6fe7f84d7e75cd1ad64
4c2d668289d728ee391a1c31cf56effb913cd50f5abac7185ac720b5ca43b29f
4cd8561713518f65c294a84489496a22e5ca35ec9696a41688feeb54fc81feee
4f27a8fa5f150e814b0671d195e480ff85ada2686e304f187197184b5bf21a7f
50549305862a844cf638556f8c410a8590a8a2ba40ad241982790ff3ea4ca901
515e150df861a1e1e4ba6e62b4b056cc31dc7f01285a736a2f39c14998b70c32
51e8953d3a791e9673eeb729db77a8ca0b74c3070813d1a356a0c0eea63e68ab
5d6ba5cb388a689af3504273e56030cb9cbbde93ab36c9af3065d4b963a0a3a0
65c4b69d369cc012e92f02438ca1f0f18f52d239e9eff5cf424af9abafa95fcd
683372a3ce378dbe1f19c5c6d0694a3a1c05fefc80f2177771b03f81aacb843a
68fb0f2f04f20682944fe01607a8861e64974bd49ec42bb4838db80b42b658f5
6cad481545ca1a987f4e473a54e033612ac60d4ded77c3e4513ba73ab076e343
723ea445f27035dd5c1d3e3ee970500c48bb2f061a86c53526a9ee123daee71d
72a6696ad886995b85109d454692bfc3125584474d02928ba0d8357ce2c060c9
74df8f7e6bea6db226603e8678868c15c0f690c8fbe79330f5d445ed59afc952
7a2187e29e4f4d5e2c5f8e02efb3383f134e81dbdd17ca9b7d5bf5af6f58a98e
7c70f9f7ac4f10b627941fdca52c1b8c98d4f2600781b9b12cecfc5f64964ad9
7deae9dfd21f57862ed2f7a36ea705fbdcc14da8334c141499d1f71329cd19fd
7ee1a2f3d8242274d39f31dbabd14b807dbedb96e96cd13ff202da9c81d4f2c9
844e1ab3a83c882900167630743c7da5dadc031fb336487ff3b558f083db11d3
87e378b77ec87f866998782f630c861afcbdf8d340cd9aa1d04dc3359e7e726c
8853899a027da00d74bbe028e31c8e9ac96f6774d1988c4cefd5d79f00a4ad7a
88a4cb0632e74f5e8296f83aea8ad35f5949029de58293db804dca5a4e6381a5
8ba285788b2f366dccad1245dee5bf7025d8e6c6b2a81d4691d16ac76476f572
8dadd866cdaf0e48ae1247c8e20c5b4623fcefcbdf6cc61a5b5823491f40e485
9467621439ea8d7d2d562eb7c71f9adc888ae249e074820a3408281f564038ad
947d2f0dd1e85f806f440fd1a4f366550c27affb6c84f096e06bee00163eeb5d
97d60487559a47005f09b5a263d501c8ae5913547352edda0340caea686d949c
99febc7bf40df1de43f566d8950deb7af629a08d94d71058f37490faa5196c2f
9c2936eec7304d97b76e8e6d46d8ee842f6fcb1f12aa28afe91bb50b973c66d1
a8a6d76320f5790ba6842a15517cc98ae00d59eed71ce893e650adbbb342a0e4
ae6d35736337032f2dd8a9d33124da1cba500d90388d50bb44a11bc289e608bc
b377aa8fb6e80a6054919fcedf7efa10aaa8a34345a5b7606e4ee795aa3ca195
b46daf95bf9615b6c976ecfb07fdb7c97e39b8c1f12986ae8c364cd1d42cea30
b64e23ccc968f1bc1d05f3c16396082f27dee31f7cf6db7e8ad703671f319fcf
c00679da10c0a7ed6f233b9a8aa42274202ac260767197daacb46aabe7c92325
c3453ee9bfff2b98718d5c71b2cf8cbb7fc2bc39a848486a0dcf7f8aa87e3897
c72a44c0b281ed8af77d87212733d6c8cf8294e2d8d171ed0976a0e5719ef6b6
c9a7ee4205bc7d5e8e32ac6ab8b830de9daeee4912a6bad407645ed99b7af69e
ccb67b7851a8ec4e3e43e85d5827f9969e1c5087546da2f1e2f7905375cdabec
ce1ddb36912a13451779d4859f5e55231a906380dbc737c037270a7d2b1f5df0
d88d1dbb4f4554469a178b12a6ad0e1bcb4ca1e127ea6637bf89401474cafc87
da6b00ebd727ede60d49b1d5685bb945d0df59105eb347ccece9d077c3f77f4f
df2249a9e2edc7bfe10f23442151e0a7cd71a056125e8f07a80025ed793fb837
e07f3a40e2797caf710749444a633117af323d0fb3f82acd06cd817369cb4891
e695212358888fc13beb23104a3b52a55aac7d3f036c085353db753848f11ddf
eec7737e33a3118a9c8a53afd6a720e4f44270f9f122f22534fd9bc41b602473
eed0c62d567bb05364f263b7f2ff04eadbd850fc491a2d77b8ba104ab15106cf
f0275a495d3128bd2f184bee45e7e3d7d927a07edec9d18605fa76248637b7fc
f40452cc78fcaad7d6796b7dc20fae1c38446cfa8c232c1c2c1c7fc8c9301612
ffd2fd0bad7ffc303a4840b7f8d097278e7aab67abc4f91012c46792b738cc2a
""".split())
_LOCK = threading.Lock()
_CACHE = {}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(map(freeze, value))
    return value


def problem_key(value):
    key = value.strip().casefold()
    if key.startswith(("http://", "https://")):
        url = urlsplit(key)
        if url.hostname == "atcoder.jp" and "/tasks/" in url.path:
            return "atcoder:" + url.path.rstrip("/").split("/")[-1]
        if url.hostname in {"codeforces.com", "www.codeforces.com"}:
            match = re.fullmatch(r"/(?:problemset/problem/(\d+)/(\w+)|(?:contest|gym)/(\d+)/problem/(\w+))/?", url.path)
            if match:
                return "codeforces:" + "/".join(filter(None, match.groups()))
    match = re.fullmatch(r"(?:cf|codeforces)[:/](\d+)[:/_-]?([a-z]\d*)", key)
    if match:
        return "codeforces:" + "/".join(match.groups())
    return key if ":" in key else ""  # An unqualified title/number is ambiguous.


def text_hashes(text):
    if not text:
        return set()
    normalized = " ".join(unicodedata.normalize("NFKC", text).split())
    return {digest(text.encode()), digest(normalized.encode())}


def _title_hash(title):
    text = " ".join(unicodedata.normalize("NFKC", html.unescape(title)).split()).casefold()
    return digest(re.sub(r"^[a-z]\d?\s*(?:[-–—]|\.\s)\s*", "", text).encode())


def _require(condition, message):
    if not condition:
        raise KnowledgeError(message)


def _dict(obj, field, kind):
    _require(isinstance(obj, dict) and type(obj.get(field)) is kind, f"invalid field {field}")
    return obj[field]


def _strings(value, field):
    _require(isinstance(value, list) and all(isinstance(x, str) and x for x in value), f"invalid {field}")
    return value


def _fields(obj, names, kind):
    for name in names.split():
        v = _dict(obj, name, kind)
        if kind is list:
            _strings(v, name)


def _nullable(obj, names):
    for k in names.split():
        _require(k in obj and (obj[k] is None or isinstance(obj[k], str)), f"invalid {k}")


def _version(obj):
    _require(_dict(obj, "schema_version", int) == 1, "unsupported schema_version")


def _validate(kind, row):
    _version(row)
    ident = _dict(row, "id", str)
    _require(re.fullmatch({"cases": "C", "patterns": "P", "recipes": "R"}[kind] + r"-[a-zA-Z0-9._-]+", ident), "invalid record ID")
    if kind == "cases":
        _fields(row, "pattern_ids recipe_ids", list)
        _fields(row, "evidence_status", str)
        problem = _dict(row, "problem", dict)
        _fields(problem, "canonical_id", str)
        _require(problem_key(problem["canonical_id"]), "case missing platform")
        _fields(problem, "tags constraints", list)
        _strings(problem.get("aliases", []), "case aliases")
        _nullable(problem, "title summary input_structure output_semantics statement_artifact")
        _nullable(_dict(row, "submission", dict), "id language verdict sha256 source_artifact")
        _nullable(_dict(row, "reference", dict), "relation verdict sha256 source_artifact")
        bug = _dict(row, "bug", dict)
        _nullable(bug, "summary wrong_assumption mechanism wrong_code_excerpt correct_code_excerpt generalization")
        _fields(bug, "root_cause_status", str)
        _require(bug["root_cause_status"] in {"unknown", "hypothesis", "supported", "demonstrated"}, "unknown root cause status")
        _require(row["evidence_status"] in {"source_confirmed", "locally_reproduced", "verdict_only", "hypothesis", "unverified", "conflicting"}, "unknown evidence status")
        for evidence in _dict(row, "counterexamples", list):
            _nullable(evidence, "stdin actual_stdout expected_stdout")
            _fields(evidence, "failure_mode input_validity_status comparison_method verification_status", str)
            _fields(evidence, "evidence_refs", list)
        for prov in _dict(row, "provenance", list):
            _fields(prov, "source_id record_locator license_status", str)
    elif kind == "patterns":
        _fields(row, "case_ids recipe_ids algorithm_tags problem_tags data_structure_tags aliases code_signals preconditions trigger_conditions non_applicable_when failure_modes", list)
        _fields(row, "name category description wrong_assumption attack_summary knowledge_status", str)
        support = _dict(row, "support", dict)
        for k in ("case_count", "verified_case_count"):
            _require(_dict(support, k, int) >= 0, f"invalid {k}")
        _require(support["case_count"] == len(set(row["case_ids"])), "inconsistent pattern support count")
    else:
        _fields(row, "pattern_ids case_ids input_structure_tags preconditions construction_steps validity_constraints variants non_applicable_when", list)
        _fields(row, "name expected_effect verification_hint knowledge_status", str)
        _nullable(row, "pseudocode")
        for param in _dict(row, "parameters", list):
            _fields(param, "name description", str)
            _dict(param, "suggested_values", list)


def _records(raw, kind):
    records = {}
    for n, line in enumerate(raw.splitlines(), 1):
        try:
            row = json.loads(line)
            _validate(kind, row)
            _require(row["id"] not in records, "duplicate ID")
            records[row["id"]] = row
        except (ValueError, TypeError, KeyError) as exc:
            raise KnowledgeError(f"{kind}.jsonl line {n}: {exc}") from exc
    return records


def _validate_links(groups):
    for kind, rows in groups.items():
        for row in rows.values():
            for other, targets in groups.items():
                if other == kind:
                    continue
                field = other[:-1] + "_ids"
                ids = row[field]
                _require(len(ids) == len(set(ids)), "duplicate relation")
                for ident in ids:
                    _require(ident in targets and row["id"] in targets[ident][kind[:-1] + "_ids"],
                             f"inconsistent relation {row['id']} -> {ident}")


def group_digest(pattern, cases, recipes):
    return digest(encode([pattern, [cases[i] for i in sorted(pattern["case_ids"])],
                          [recipes[i] for i in sorted(pattern["recipe_ids"])]]).encode())


def _case_identity(row, aliases):
    p = row["problem"]
    ids = {problem_key(x) for x in [p["canonical_id"], *p.get("aliases", [])]}
    ids.update(aliases.get(i, i) for i in tuple(ids))
    ids.discard("")
    hashes = {p.get("statement_sha256"), p.get("statement_normalized_sha256"),
              row["submission"].get("sha256"), row["reference"].get("sha256")}
    hashes.discard(None)
    submission = row["submission"].get("id")
    if submission:
        hashes.add(submission)
    if p["title"]:
        hashes.add(_title_hash(p["title"]))
    return frozenset(ids | hashes)


@dataclass(frozen=True)
class Snapshot:
    identity: str
    metadata: object
    taxonomy: object
    patterns: object
    cases: object
    recipes: object
    case_identity: object
    aliases: object
    holdouts: object
    held_statements: object
    denied: frozenset
    split_verified: bool


def _read(root, name):
    file = root / name
    _require(file.resolve().is_relative_to(root), "snapshot file outside root")
    return file.read_bytes()


def _stats(root):
    stamp = []
    for name in ("manifest.json", *REQUIRED, *OPTIONAL, BUILD_REPORT):
        path = root / name
        if path.exists():
            _require(path.resolve().is_relative_to(root), "snapshot file outside root")
            s = path.stat()
            stamp.append((name, s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns))
    return tuple(stamp)


def _load(root, mode):
    manifest_bytes = _read(root, "manifest.json")
    manifest_hash = digest(manifest_bytes)
    manifest = json.loads(manifest_bytes)
    _version(manifest)
    status = _dict(manifest, "status", str)
    _require(status in {"research_only", "competition_approved"} and
             (mode == "research" or status == "competition_approved"), "snapshot usage not authorized")
    _require(_dict(manifest, "split", str) == "excluded_problems.json", "unsupported split")
    build = _dict(manifest, "build_id", str)
    files = _dict(manifest, "files", dict)
    _require(set(REQUIRED) <= files.keys() <= set(REQUIRED + OPTIONAL), "incomplete or unsupported manifest files")
    payload = {}
    for name, spec in files.items():
        raw = _read(root, name)
        _require(_dict(spec, "bytes", int) == len(raw) and _dict(spec, "sha256", str) == digest(raw),
                 f"checksum mismatch: {name}")
        if name in REQUIRED or name.startswith("splits/"):
            payload[name] = raw
    sources, tax, split = (json.loads(payload[f]) for f in ("sources.json", "taxonomy.json", "excluded_problems.json"))
    for data in (sources, tax, split):
        _version(data)
    if mode == "contest":
        _require(sources.get("competition_use") == "approved", "sources have no competition approval")
    tags = _dict(tax, "tags", dict)
    for category, values in tags.items():
        _strings(values, category)
    aliases_data = _dict(tax, "algorithm_tag_aliases", dict)
    _require(all(isinstance(v, str) for v in aliases_data.values()), "invalid taxonomy aliases")
    source_ids = set()
    declared_sources = set()
    for source in _dict(sources, "sources", list):
        sid = _dict(source, "source_id", str)
        _require(sid not in declared_sources, "duplicate source ID")
        declared_sources.add(sid)
        if source.get("license") and (mode == "research" or source.get("competition_use") == "approved"):
            source_ids.add(sid)
    groups = {kind: _records(payload[kind + ".jsonl"], kind) for kind in ("patterns", "cases", "recipes")}
    for kind, records in groups.items():
        _require(_dict(manifest["counts"], kind, int) == len(records), f"manifest count mismatch: {kind}")
    _validate_links(groups)
    ps, cs, rs = (groups[k] for k in ("patterns", "cases", "recipes"))
    aliases = {}
    if "splits/openr1-problem-aliases.json" in payload:
        for pair in json.loads(payload["splits/openr1-problem-aliases.json"])["relationships"]:
            aliases[problem_key(pair["alias"])] = problem_key(pair["canonical"])
    denied = {problem_key(x) for x in _strings(split.get("quarantine_ids", []), "quarantine IDs")}
    holdouts = []
    held_statements = []
    for row in _dict(split, "problems", list):
        pid = _dict(row, "problem_id", str)
        keys = {problem_key(x) for x in [pid, *_strings(row.get("aliases", []), "heldout aliases")]}
        keys.update(aliases.get(k, k) for k in tuple(keys))
        keys.discard("")
        for name in ("statement_sha256", "statement_normalized_sha256", "code_sha256",
                     "code_normalized_sha256", "title_fingerprints", "submission_ids"):
            keys.update(_strings(row.get(name, []), name))
        holdouts.append(frozenset(keys))
        held_statements.append(frozenset(row.get("statement_sha256", []) + row.get("statement_normalized_sha256", [])))
        denied.update(keys)
    denied.update(aliases.get(k, k) for k in tuple(denied))
    identities = {i: _case_identity(c, aliases) for i, c in cs.items()}
    licensed = {i for i, c in cs.items() if c["provenance"] and all(
        p["source_id"] in source_ids and p["license_status"] == RESEARCH_LICENSES.get(p["source_id"])
        and (mode == "research" or p.get("competition_use") == "approved") for p in c["provenance"])}
    tricky_release = manifest_hash == TRICKY_MANIFEST
    if build.startswith("trickybugs-"):
        _require(tricky_release, "unrecognized TrickyBugs research snapshot")
    eligible = {}
    for i, p in ps.items():
        if p["category"] != "algorithmic" or p["failure_modes"] != ["WA"] or not p["case_ids"]:
            continue
        supporting = set(p["case_ids"])
        for rid in p["recipe_ids"]:
            supporting.update(rs[rid]["case_ids"])
        if not supporting <= licensed or any(identities[c] & denied for c in supporting):
            continue
        if tricky_release or group_digest(p, cs, rs) in REVIEWED_GROUPS:
            eligible[i] = p
    cases = {i: cs[i] for p in eligible.values() for i in p["case_ids"]}
    recipes = {i: rs[i] for p in eligible.values() for i in p["recipe_ids"]
               if rs[i]["case_ids"] and set(rs[i]["case_ids"]) <= cases.keys()
               and set(rs[i]["pattern_ids"]) <= eligible.keys()}
    split_verified = (manifest_hash == SPLIT_EVIDENCE[0] and (root / BUILD_REPORT).is_file()
                      and digest(_read(root, BUILD_REPORT)) == SPLIT_EVIDENCE[1])
    split_verified = split_verified or tricky_release
    metadata = {"build_id": build, "schema_version": 1, "manifest_sha256": manifest_hash,
                "snapshot_id": build, "retrieval_policy_version": POLICY, "usage_mode": mode,
                "snapshot_status": status, "pre_extraction_split_verified": split_verified,
                "counts": {k: len(v) for k, v in groups.items()},
                "eligible_counts": {"patterns": len(eligible), "cases": len(cases), "recipes": len(recipes)}}
    if tricky_release:
        metadata["case_retrieval"] = True
    return Snapshot(manifest_hash, freeze(metadata), freeze(tax), freeze(eligible), freeze(cases), freeze(recipes),
                    freeze({i: identities[i] for i in cases}), freeze(aliases), tuple(holdouts), tuple(held_statements), frozenset(denied), split_verified)


def load_snapshot(path, usage_mode="research"):
    _require(usage_mode in {"research", "contest"}, "unknown usage mode")
    root = Path(path).resolve()
    key = (root, usage_mode, POLICY)
    try:
        with _LOCK:
            before = _stats(root)
            cached = _CACHE.get(key)
            if cached and cached[0] == before:
                return cached[1]
            snapshot = _load(root, usage_mode)
            _require(before == _stats(root), "snapshot changed during load")
            _CACHE[key] = before, snapshot
            return snapshot
    except KnowledgeError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise KnowledgeError(f"invalid or unavailable snapshot: {type(exc).__name__}: {exc}") from exc
