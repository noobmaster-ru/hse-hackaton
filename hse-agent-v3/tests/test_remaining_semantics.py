"""Independent finite-domain checks for the graph and polygon search families."""
from collections import Counter, defaultdict
from itertools import combinations, permutations, product
import unittest

from harness.contracts import contract_for


def brute_unused(edges, start, end):
    # Enumerate simple paths including the actual edge identities, then take
    # the union of every shortest path. This uses no distance-array formula.
    adjacency = defaultdict(list)
    for edge_id, (a, b) in enumerate(edges):
        adjacency[a].append((b, edge_id))
        adjacency[b].append((a, edge_id))
    paths = []
    def walk(node, visited, path):
        if node == end:
            paths.append(path)
            return
        for other, edge_id in adjacency[node]:
            if other not in visited:
                walk(other, visited | {other}, path + [edge_id])
    walk(start, {start}, [])
    distance = min(map(len, paths))
    used = {e for path in paths if len(path) == distance for e in path}
    return len(edges) - len(used)


class RemainingSemantics(unittest.TestCase):
    def test_exhaustive_labelled_multigraphs(self):
        c = contract_for("8")
        pairs = tuple(combinations((1, 2, 3), 2))
        domain = {(counts, terminals) for counts in product(range(3), repeat=3)
                  if counts.count(0) <= 1 for terminals in permutations((1, 2, 3), 2)}
        self.assertEqual(len(domain), 120)
        for seed in (0, 11):
            observed = set()
            for raw in c.generate("tiny_multigraphs", seed, 120):
                lines = raw.splitlines()
                _, m = map(int, lines[0].split())
                edges = [tuple(sorted(map(int, line.split()))) for line in lines[1:-1]]
                terminals = tuple(map(int, lines[-1].split()))
                self.assertEqual(len(edges), m)
                multiplicity = Counter(edges)
                item = (tuple(multiplicity[pair] for pair in pairs), terminals)
                self.assertNotIn(item, observed)
                observed.add(item)
                expected = brute_unused(edges, *terminals)
                self.assertEqual(c.expected(c.parse(raw)), (expected,))
            self.assertEqual(observed, domain)

    def test_slivers_use_strict_lattice_queries(self):
        c = contract_for("10")
        for seed in range(8):
            for scale in (1, 100):
                cases = list(c.generate("lattice_slivers", seed, 4, scale))
                self.assertEqual(len({raw.split(b'\n', 1)[1] for raw in cases}), 1)
                for index, raw in enumerate(cases):
                    edges, (x, y) = c.parse(raw)
                    signs = [(b[0]-a[0]) * (y-a[1]) - (b[1]-a[1]) * (x-a[0]) for a, b in edges]
                    self.assertNotIn(0, signs)
                    if index < 2:
                        self.assertEqual(min(map(abs, signs)), 1)
                    else:
                        self.assertTrue(any(y == a[1] for a, _ in edges))
                    # Independent half-plane characterization for a convex figure.
                    strictly_inside = min(signs) > 0 or max(signs) < 0
                    self.assertEqual(strictly_inside, index in (0, 2))
                    answer = b"YES" if strictly_inside else b"NO"
                    self.assertEqual(c.judge(raw, answer, answer)["status"], "match")
