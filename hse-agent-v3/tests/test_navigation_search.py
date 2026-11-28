import itertools
import unittest

from harness.contracts import contract_for


def literal_distances(names):
    """Small oracle using a direct circular scan and all-pairs relaxation."""
    n = len(names)
    prefixes = {word[:length] for word in names for length in range(1, len(word) + 1)}
    dist = [[n] * n for _ in names]
    for start in range(n):
        dist[start][start] = 0
        for end in ((start - 1) % n, (start + 1) % n):
            dist[start][end] = min(1, dist[start][end])
        for prefix in prefixes:
            for step in range(n):
                end = (start + step) % n
                if names[end].startswith(prefix):
                    dist[start][end] = min(dist[start][end], len(prefix) + 1)
                    break
    for via in range(n):
        for start in range(n):
            for end in range(n):
                dist[start][end] = min(dist[start][end], dist[start][via] + dist[via][end])
    return dist


class NavigationSearch(unittest.TestCase):
    def test_complete_ordered_pairs_and_metamorphic_costs(self):
        contract = contract_for("3")
        inputs = list(contract.generate("rotated_pair_sweep", seed=17, scale=1, count=72))
        pairs = set()
        for i in range(0, len(inputs), 2):
            base = contract.parse(inputs[i])
            twin = contract.parse(inputs[i + 1])
            self.assertEqual(len(base[0]), 12)
            self.assertNotEqual(base[0], twin[0])
            base_first, twin_first = base[1][0], twin[1][0]
            rotation = (base_first - twin_first) % 12
            self.assertNotEqual(rotation, 0)
            self.assertEqual(base[1], tuple((t + rotation) % 12 for t in twin[1]))
            pairs.update(zip(base[1][::2], base[1][1::2]))
            # The very first edit starts at file #1 in each order. All
            # subsequent transitions start at the corresponding previous target.
            self.assertEqual(contract.expected(base)[1:], contract.expected(twin)[1:])
        self.assertEqual(pairs, set(itertools.product(range(12), repeat=2)))

    def test_oracle_for_all_legs_and_prefix_depths(self):
        contract = contract_for("3")
        for scale in (1, 100):
            actual = list(contract.generate("rotated_pair_sweep", seed=23, scale=scale, count=72))
            cache = {}
            shortcuts = 0
            for data in actual:
                names, targets = contract.parse(data)
                key = tuple(names)
                if key not in cache:
                    cache[key] = literal_distances(names)
                legs = list(zip((0, *targets), targets))
                expected = tuple(cache[key][start][end] for start, end in legs)
                self.assertEqual(contract.expected((names, targets)), expected)
                for (start, end), cost in zip(legs, expected):
                    arrows = min((start - end) % len(names), (end - start) % len(names))
                    shortcuts += cost < arrows
            self.assertGreater(shortcuts, 0)
