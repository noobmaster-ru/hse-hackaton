"""Extract bounded, derived search features on the host holding the TrickyBugs release."""
import argparse
from difflib import SequenceMatcher
import hashlib
import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

# Vocabulary is shared across languages. Only these labels leave the source host.
TOPICS = {
    "graphs": r"\b(?:graphs?|vertices|edges?|adjacency)\b",
    "trees": r"\btrees?\b", "shortest_path": r"shortest path",
    "geometry": r"polygon|coordinates?|collinear|euclidean distance|triangles?",
    "strings": r"substring|subsequence|characters?|lowercase|uppercase",
    "permutation": r"permutation", "number_theory": r"divisor|prime factor|greatest common divisor",
    "modular_arithmetic": r"modulo|modulus|remainder",
    "weighted_items": r"knapsack|capacity|total weight", "intervals": r"interval|overlap",
    "grid": r"grid|squares? of the board", "sequence": r"sequence|integer array",
    "combinatorics": r"number of ways|how many ways", "optimization": r"minimum|maximum|minimi|maximi",
    "probability": r"probability|expected value", "binary_sequence": r"binary string|zeros and ones",
}
OPERATIONS = {
    "sorting": r"\b(sort|sorted)\s*\(", "binary_search": r"lower_bound|upper_bound|bisect|binarySearch",
    "dynamic_programming": r"\bdp\s*[=\[]", "gcd": r"\bgcd\s*\(",
    "set_membership": r"\b(set|HashSet|unordered_set)\b", "square_root": r"\b(i?sqrt)\s*\(",
    "modular_arithmetic": r"%", "division": r"//| / ", "bitmasking": r"<<\s*\d|>>\s*\d",
    "priority_queue": r"priority_queue|heapq|PriorityQueue", "depth_first_search": r"\bdfs\s*\(",
    "breadth_first_search": r"\bbfs\s*\(", "floating_point": r"\b(double|float)\b",
    "rounding": r"\b(ceil|floor|round)\s*\(", "aggregation": r"\b(max|min|sum)\s*\(",
}
TOKEN = re.compile(r'\w+|<=|>=|!=|==|//|<<|>>|[^\s]')
OPERATORS = frozenset("< <= > >= == != + - * / // % min max 0 1".split())


def edit(before, after):
    left, right = TOKEN.findall(before), TOKEN.findall(after)
    if len(left) != len(right):
        return None
    changes = [(a, b) for a, b in zip(left, right) if a != b]
    if len(changes) == 1 and all(x in OPERATORS for x in changes[0]):
        return " to ".join(changes[0])
    return None


PATCH_GROUPS = {
    "comparison boundary": {"<", "<=", ">", ">=", "==", "!="},
    "integer division": {"/", "//", "%"},
    "numeric precision": {"double", "float", "long", "int64_t", "sqrt", "round"},
    "aggregation": {"min", "max", "sum", "min_element", "max_element"},
    "search endpoint": {"lower_bound", "upper_bound", "bisect_left", "bisect_right"},
    "loop boundary": {"range", "break", "continue", "while", "for"},
    "initial value": {"0", "1", "-1"},
}


def patch_features(before, after):
    left, right = TOKEN.findall(before), TOKEN.findall(after)
    if max(len(left), len(right)) > 2500:
        return []
    changes = [(*left[a:b], *right[c:d]) for kind, a, b, c, d
               in SequenceMatcher(None, left, right).get_opcodes() if kind != "equal"]
    if not changes or sum(map(len, changes)) > 48:
        return []
    touched = {token for change in changes for token in change}
    return [name for name, vocabulary in PATCH_GROUPS.items() if vocabulary & touched]


def input_features(data):
    rows = [row.split() for row in data.splitlines() if row.strip()]
    tokens = [v for row in rows for v in row]
    shape = set()
    if len(tokens) == 1:
        shape.add("single token")
    if len(rows) > 1 and all(len(row) == 2 for row in rows[1:]):
        shape.add("paired fields")
    if len(rows) > 2 and len(set(map(tuple, rows[1:]))) < len(rows) - 1:
        shape.add("duplicate records")
    if any(len(row) >= 2 and len(set(row)) == 1 for row in rows):
        shape.add("equal fields")
    if b"0" in tokens:
        shape.add("zero")
    if any(re.fullmatch(rb"-[0-9]+", v) for v in tokens):
        shape.add("negative integer")
    if any(re.fullmatch(rb"[0-9]{10,}", v) for v in tokens):
        shape.add("large integer")
    if any(re.fullmatch(rb"[a-zA-Z]{2,}", v) for v in tokens):
        shape.add("word")
    if any(re.fullmatch(rb"[+-]?[0-9]+\.[0-9]+", v) for v in tokens):
        shape.add("decimal")
    if len(tokens) >= 1000:
        shape.add("long input")
    return {"fields": len(tokens), "rows": len(rows), "traits": sorted(shape)}


def extract(cases, root):
    def checked(locator, expected):
        path = (root / locator).resolve()
        if not path.is_relative_to(root):
            raise ValueError(locator)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Changed archive member {locator}")
        return data

    @lru_cache(maxsize=512)
    def witness(locator, expected):
        return input_features(checked(locator, expected))

    @lru_cache(maxsize=256)
    def topics(locator, expected):
        statement = checked(locator, expected).decode(errors="replace").lower()
        labels = sorted(k for k, regex in TOPICS.items() if re.search(regex, statement))
        stop = set("that with have will from output input first second third given constraints sample print "
                   "integer integers example values each following where there lines contains value "
                   "space then case problem answer find number such numbers line task".split())
        counts = Counter(w for w in re.findall(r"[a-z]{4,}", statement) if w not in stop)
        keywords = sorted(counts, key=lambda word: (-counts[word], word))[:24]
        return labels, sorted(keywords)

    for line in cases:
        c = json.loads(line)
        if {p["source_id"] for p in c["provenance"]} != {"trickybugs"}:
            continue
        problem, sub, ref = c["problem"], c["submission"], c["reference"]
        source = checked(sub["source_locator"], sub["sha256"]).decode(errors="replace")
        patch = None
        changes = []
        if ref["relation"] == "same_submission_fix":
            fixed = checked(ref["source_locator"], ref["sha256"]).decode(errors="replace")
            patch = edit(source, fixed)
            changes = patch_features(source, fixed)
        labels, keywords = topics(problem["statement_locator"], problem["statement_sha256"])
        yield {"id": c["id"], "topics": labels, "keywords": keywords,
               "operations": sorted(k for k, regex in OPERATIONS.items() if re.search(regex, source)),
               "edit": patch, "patch_signals": changes, "tests": {t["stdin_sha256"]: witness(t["stdin_locator"], t["stdin_sha256"])
                                         for t in c["counterexamples"]}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("cases", type=Path)
    args = parser.parse_args()
    with args.cases.open() as lines:
        for row in extract(lines, args.release.resolve()):
            print(json.dumps(row, sort_keys=True))
