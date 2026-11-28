import unittest
from math import gcd

from harness.contracts import contract_for


class FamilyCoverage(unittest.TestCase):
    def test_gcd_samples_exact_endpoint_in_both_orders(self):
        c = contract_for("2")
        values = [c.parse(d) for d in c.generate("bound_pairs", 11, 6, scale=100)]
        self.assertIn((10**9, 10**9), values)
        self.assertTrue(any(abs(a-b) == 1 for a,b in values))
        for a, b in values:
            self.assertEqual(c.expected((a,b)), (gcd(a,b),))

    def test_file_catalogs_have_nested_names_and_valid_targets(self):
        c = contract_for("3")
        for scale, size in [(1, 12),(100,1000)]:
            for data in c.generate("prefix_catalogs", 8, 2, scale):
                names, targets = c.parse(data)
                self.assertEqual(len(names),size)
                self.assertEqual(len(set(names)),size)
                self.assertTrue(any(word + b"x" in names for word in names))
                self.assertEqual(targets[0], targets[1])
                self.assertEqual(targets[-2:], (0,size-1))

    def test_card_bundles_have_nearby_exact_optima(self):
        c = contract_for("6")
        cases = list(c.generate("exact_bundles", 33, 12, 100))
        # At this scale the isolated efficient tier dominates every other
        # price/duration ratio. Exact multiples have a direct lower bound.
        for i, data in enumerate(cases):
            target, offers = c.parse(data)
            unit = max(offers)
            price = 1 << offers.index(unit)
            self.assertEqual(offers, c.parse(cases[3 * (i // 3)])[1])
            delta = (0, -1, 1)[i % 3]
            copies, remainder = divmod(target-delta,unit)
            self.assertEqual(remainder,0)
            self.assertGreaterEqual(copies,2)
            if delta == 0:
                self.assertTrue(all(a*price <= unit*(1<<j) for j,a in enumerate(offers)))
                self.assertEqual(c.expected((target,offers)), (copies*price,))

    def test_cycles_preserve_multiplicity_and_off_path_edges(self):
        c = contract_for("8")
        different = set()
        for data in c.generate("cycles_and_spokes", 4, 8):
            case = c.parse(data)
            edges, _, _, _ = case
            self.assertLess(len({tuple(sorted(e)) for e in edges}),len(edges))
            (unused,) = c.expected(case)
            self.assertLess(unused,len(edges))
            different.add(unused)
        self.assertGreater(len(different),1)

    def test_vertex_neighbors_distinguish_boundary_from_bad_answer(self):
        c=contract_for("10")
        points=list(c.generate("vertex_neighborhoods",4,5))
        self.assertEqual(len({data.split(b"\n", 1)[1] for data in points}), 1)
        for data, expected in zip(points, (None, b"YES", b"NO", None, b"YES")):
            if expected is None:
                answer=c.judge(data,b"YES",b"NO")
                self.assertEqual(answer["status"],"inconclusive")
                self.assertTrue(answer["ambiguity"])
            else:
                wrong=b"NO" if expected==b"YES" else b"YES"
                self.assertEqual(c.judge(data,expected,expected)["status"],"match")
                self.assertEqual(c.judge(data,expected,wrong)["status"],"wrong_answer")
