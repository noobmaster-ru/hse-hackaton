import unittest

from harness.contracts import contract_for


def shortest_edge_union(data):
    rows = [tuple(map(int, line.split())) for line in data.splitlines()]
    (n, m), *edges, (start, end) = rows
    adj = [[] for _ in range(n + 1)]
    for edge_id, (a, b) in enumerate(edges):
        adj[a].append((b, edge_id))
        adj[b].append((a, edge_id))
    paths = []

    def visit(v, visited, path):
        if v == end:
            paths.append(path)
            return
        for w, edge_id in adj[v]:
            if w not in visited:
                visit(w, visited | {w}, path + [edge_id])

    visit(start, {start}, [])
    length = min(map(len, paths))
    shortest = [path for path in paths if len(path) == length]
    used = {edge for path in shortest for edge in path}
    return len(shortest), m - len(used)


class CompetingRoutesTests(unittest.TestCase):
    def test_terminal_change_makes_detour_uniquely_shortest(self):
        contract = contract_for("8")
        for scale in (1, 35, 100):
            for seed in (0, 27):
                tied, unique = contract.generate("competing_routes", seed, count=2, scale=scale)
                self.assertEqual(tied.splitlines()[:-1], unique.splitlines()[:-1])
                outcomes = []
                for data, expected_paths in ((tied, 2), (unique, 1)):
                    path_count, unused = shortest_edge_union(data)
                    self.assertEqual(path_count, expected_paths)
                    self.assertEqual(contract.expected(contract.parse(data)), (unused,))
                    outcomes.append(unused)
                self.assertLess(outcomes[0], outcomes[1])
