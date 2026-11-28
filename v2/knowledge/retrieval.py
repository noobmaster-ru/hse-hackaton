"""Deterministic tag overlap and Okapi BM25 over compact, approved WA metadata."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
import math
import re
import threading
import unicodedata
from pathlib import Path

from .loader import POLICY, _title_hash, encode, load_snapshot, problem_key, text_hashes

GROUPS = ("algorithm_tags", "problem_tags", "data_structure_tags", "input_structure_tags")
STOP = frozenset("a an the of and or to is are in be with from it its for this that include using namespace std return main cin cout ios int void endl input output".split())
COMPOUNDS = {("priority", "queue"): "priority_queue", ("long", "long"): "long_long",
             ("lower", "bound"): "lower_bound", ("upper", "bound"): "upper_bound"}
ALIAS = {"dp": "dynamic_programming", "graph": "graphs", "string": "strings"}
_INDEX_LOCK = threading.Lock()
_INDEX_CACHE = {}


def tokens(text):
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    words = re.findall(r"[^\W_]+", text.casefold())
    return [w for w in words if w not in STOP] + [
        COMPOUNDS[pair] for pair in zip(words, words[1:]) if pair in COMPOUNDS]


def tag_key(text):
    return "_".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))


def plain(value):
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return list(map(plain, value))
    return value


class BM25:
    def __init__(self, documents):
        self.postings = defaultdict(list)
        self.length = {}
        n = len(documents)
        for ident in sorted(documents):
            values = tokens(documents[ident])
            self.length[ident] = len(values)
            for word, tf in Counter(values).items():
                self.postings[word].append((ident, tf))
        self.avgdl = sum(self.length.values()) / n if n else 0.0
        self.idf = {w: math.log1p((n - len(p) + 0.5) / (len(p) + 0.5)) for w, p in self.postings.items()}

    def score(self, query):
        result = defaultdict(float)
        if self.avgdl:
            for word in sorted(set(query)):
                for ident, tf in self.postings.get(word, ()):
                    norm = 1.5 * (0.25 + 0.75 * self.length[ident] / self.avgdl)
                    result[ident] += self.idf[word] * tf * 2.5 / (tf + norm)
        return dict(result)


def _text(record, fields):
    parts = []
    for key in fields.split():
        val = record.get(key)
        if isinstance(val, str):
            parts.append(val)
        elif isinstance(val, (tuple, list)):
            parts.extend(v for v in val if isinstance(v, str))
    return " ".join(parts)


def _case_text(c):
    return (_text(c["problem"], "summary tags input_structure constraints search_terms") + " " +
            _text(c["bug"], "summary wrong_assumption mechanism generalization") + " " + c.get("archive_observation", ""))


class _Index:
    def __init__(self, snapshot):
        self.s = snapshot
        self.pattern_bm = BM25({i: _text(v, "name aliases category algorithm_tags problem_tags data_structure_tags description wrong_assumption code_signals preconditions trigger_conditions attack_summary failure_modes")
                                for i, v in snapshot.patterns.items()})
        self.case_bm = BM25({i: _case_text(v) for i, v in snapshot.cases.items()})
        self.recipe_bm = BM25({i: _text(v, "name input_structure_tags preconditions construction_steps variants expected_effect verification_hint")
                               for i, v in snapshot.recipes.items()})
        # Only taxonomy labels used by reviewed cards can enter the profiler.
        known = {g: set() for g in GROUPS}
        for p in snapshot.patterns.values():
            for group in GROUPS[:3]:
                known[group].update(map(tag_key, p[group]))
        for r in snapshot.recipes.values():
            known["input_structure_tags"].update(map(tag_key, r["input_structure_tags"]))
        self.known = known
        declared = snapshot.taxonomy.get("algorithm_tag_aliases", {})
        self.aliases = {a: b for a, b in ALIAS.items() if declared.get(a) == b and b in known["algorithm_tags"]}

    def normalize(self, profile):
        out = {g: [] for g in GROUPS}
        unknown = set()
        for g in GROUPS:
            for raw in profile.get(g, [])[:8]:
                key = tag_key(raw[:240])
                if key not in self.known[g] and g == "algorithm_tags":
                    key = self.aliases.get(key, key)
                if key in self.known[g]:
                    out[g].append(key)
                elif key:
                    unknown.add(key)
            out[g] = sorted(set(out[g]))
        out["unknown_tags"] = sorted(unknown)
        for group, count, size in (("search_queries", 5, 200), ("code_signals", 8, 240)):
            out[group] = list(dict.fromkeys(x.strip()[:size] for x in profile.get(group, [])[:count] if x.strip()))
        return out


def _overlap(query, tags):
    return len(set(query) & {tag_key(t) for t in tags}) / len(query) if query else 0.0


def _mean(contributions):
    total = sum(w for w, _ in contributions)
    return sum(w * value for w, value in contributions) / total if total else 0.0


def _eligible(snapshot, target, statement, source):
    keys = {problem_key(x) for x in (target.get("canonical_id", ""), *target.get("aliases", [])) if x}
    keys.discard("")
    keys.update(snapshot.aliases.get(i, i) for i in tuple(keys))
    canonical = problem_key(target.get("canonical_id", "")) if target.get("canonical_id") else ""
    hashes = text_hashes(statement) | text_hashes(source)
    hashes.update(target[k] for k in ("normalized_statement_hash", "source_hash") if target.get(k))
    query_keys = keys | hashes
    if target.get("title"):
        query_keys.add(_title_hash(target["title"]))
    warnings = []
    if not keys:
        warnings.append("target_identity_limited_to_available_hashes")
    # Authenticate the actual statement against the pre-extraction manifest.
    # A caller-provided ID, digest, alias or title alone never certifies a split.
    actual_hashes = text_hashes(statement)
    held = [ids for ids, fingerprints in zip(snapshot.holdouts, snapshot.held_statements)
            if actual_hashes & fingerprints]
    split_ok = bool(snapshot.split_verified and len(held) == 1 and
                    (not canonical or canonical in held[0]) and not any(
                        valid_keys & query_keys for valid_keys in snapshot.case_identity.values()))
    if not split_ok:
        warnings.append("pre_extraction_target_holdout_unverified")
    if target.get("strict_benchmark") and not split_ok:
        return set(), set(), set(), warnings
    ids = {i for i, identity in snapshot.case_identity.items() if not identity & query_keys}
    patterns = {i for i, p in snapshot.patterns.items() if set(p["case_ids"]) <= ids}
    recipes = {i for i, r in snapshot.recipes.items() if set(r["case_ids"]) <= ids and
               set(r["pattern_ids"]) <= patterns}
    return patterns, ids, recipes, warnings


def _children(kind, p, s, allowed, scores, profile, query):
    records = s.cases if kind == "cases" else s.recipes
    linked = sorted(set(p["case_ids" if kind == "cases" else "recipe_ids"]) & allowed)
    max_bm = max((scores.get(i, 0) for i in linked), default=0)
    result = []
    for i in linked:
        r = records[i]
        if kind == "cases":
            groups = (("problem_tags", r["problem"]["tags"]),
                      ("input_structure_tags", (r["problem"]["input_structure"] or "",)))
            evidence = (r["evidence_status"] == "locally_reproduced" and any(
                e["verification_status"] == "locally_reproduced" and e["input_validity_status"] == "validated"
                for e in r["counterexamples"]), r["bug"]["root_cause_status"] in {"demonstrated", "supported"},
                        r["evidence_status"] == "source_confirmed")
        else:
            groups = (("input_structure_tags", r["input_structure_tags"]),)
            evidence = (r["knowledge_status"] == "supported",)
        active = [_overlap(profile[g], tags) for g, tags in groups if profile[g]]
        bm = scores.get(i, 0) / max_bm if max_bm else 0.0
        overlap = sum(active) / len(active) if active else 0.0
        score = _mean(([(.6, bm)] if query else []) + ([(.4, overlap)] if active else []))
        result.append({"id": i, "score": score, "bm25": bm, "tag_overlap": overlap,
                       "selection": "positive_signal" if score else "linked_evidence_fallback",
                       "_evidence": evidence})
    result.sort(key=lambda item: (-item["score"], tuple(-int(x) for x in item["_evidence"]), item["id"]))
    for item in result:
        del item["_evidence"]
    return result


class KnowledgeIndex:
    def __init__(self, settings):
        from ..generation import knowledge_config
        self._config = knowledge_config(settings)
        root = Path(__file__).resolve().parents[2]
        snapshot = load_snapshot(root / self._config["path"], self._config["usage_mode"])
        key = ((root / self._config["path"]).resolve(), POLICY, self._config["usage_mode"])
        with _INDEX_LOCK:
            if key not in _INDEX_CACHE or _INDEX_CACHE[key].s is not snapshot:
                _INDEX_CACHE[key] = _Index(snapshot)
            self._index = _INDEX_CACHE[key]

    @property
    def metadata(self):
        return {**plain(self._index.s.metadata), "retrieval_mode": self._config["retrieval_mode"],
                "weights": dict(self._config["weights"])}

    @property
    def taxonomy(self):
        taxonomy = {g: [] for g in GROUPS}
        taxonomy["algorithm_tag_aliases"] = self._index.aliases.copy()
        for group in GROUPS:
            for tag in sorted(self._index.known[group]):
                taxonomy[group].append(tag)
                if len(encode(taxonomy).encode()) > 7168:
                    taxonomy[group].pop()
                    break
        return taxonomy

    def target_status(self, statement, source, target=None):
        patterns, _, _, warnings = _eligible(self._index.s, target or {}, statement, source)
        return {"eligible_patterns": len(patterns), "warnings": warnings}

    def retrieve(self, profile, statement, source, target=None):
        index, config = self._index, self._config
        s = index.s
        pr = index.normalize(profile or {})
        query = set(tokens(" ".join(t for seq in pr.values() for t in seq)))
        fallback = not any(pr.values())
        if fallback:
            # Bound each channel to keep a long statement from swallowing identifiers.
            for raw, limit in ((statement, 96), (source, 64)):
                query.update(list(dict.fromkeys(tokens(raw[:8192])))[:limit])
        patterns, cases, recipes, warnings = _eligible(s, target or {}, statement, source)
        if fallback:
            warnings.append("bounded_raw_fallback")
        if not s.patterns:
            warnings.append("no_approved_patterns")
        raw = index.pattern_bm.score(query)
        case_scores = index.case_bm.score(query)
        case_search = s.metadata.get("case_retrieval", False)
        case_high = max((case_scores.get(i, 0) for i in cases), default=0) if case_search else 0
        high = max((raw.get(i, 0) for i in patterns), default=0.0)
        w = config["weights"]
        mode = config["retrieval_mode"]
        ranking = []
        for i in sorted(patterns):
            row = s.patterns[i]
            components = {g[:-5]: _overlap(pr[g], row[g]) for g in GROUPS[:3]}
            components["text"] = raw.get(i, 0) / high if high else 0.0
            if case_high:
                best_case = max(case_scores.get(cid, 0) for cid in row["case_ids"])
                components["case_text"] = best_case / case_high
                # Score either a mechanism match or a concrete historical case match.
                components["text"] = max(components["text"], 0.85 * components["case_text"])
            contributions = [(w[g[:-5]], components[g[:-5]]) for g in GROUPS[:3] if pr[g] and mode != "bm25_only"]
            if query and mode != "tags_only":
                contributions.append((w["text"], components["text"]))
            score = _mean(contributions)
            if score > 0:
                ranking.append({"pattern_id": i, "score": score, "components": components,
                                "bm25_raw": raw.get(i, 0.0)})
        ranking.sort(key=lambda item: (-item["score"], item["pattern_id"]))
        if case_search:
            # Keep the strongest concrete example of each proposed construction first.
            seen = set()
            first, repeated = [], []
            for hit in ranking:
                pid = hit["pattern_id"]
                family = s.patterns[pid].get("transfer_family", pid)
                if family in seen:
                    repeated.append(hit)
                else:
                    first.append(hit)
                    seen.add(family)
            ranking = first + repeated
        ranking = ranking[:config["top_k_patterns"]]
        recipe_scores = index.recipe_bm.score(query)
        for item in ranking:
            pat = s.patterns[item["pattern_id"]]
            item["cases"] = _children("cases", pat, s, cases, case_scores, pr, query)
            item["recipes"] = _children("recipes", pat, s, recipes, recipe_scores, pr, query)
        return {"ranking": ranking, "normalized_profile": pr, "warnings": warnings,
                "excluded_counts": {"patterns": len(s.patterns) - len(patterns), "cases": len(s.cases) - len(cases),
                                    "recipes": len(s.recipes) - len(recipes)}}

    def bundle(self, ranking, presented_pattern_ids, round_number):
        from .context import build_bundle
        return build_bundle(self._index.s, self._config, ranking, presented_pattern_ids, round_number)
