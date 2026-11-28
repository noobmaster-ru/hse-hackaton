import unittest

from harness.contracts import contract_for


class PrefixCostCrossover(unittest.TestCase):
    def test_fixed_catalog_and_changed_optimum(self):
        c = contract_for("3")
        for seed in (0, 34):
            for scale in (1, 7, 100):
                controls = [c.parse(data) for data in c.generate("prefix_cost_crossover", seed, 3, scale)]
                base, itinerary = controls[0]
                distance = len(base) // 2
                costs = []
                for i, (names, targets) in enumerate(controls):
                    self.assertEqual(targets, itinerary)
                    self.assertEqual(names, [name[:1] * i + name for name in base])
                    self.assertTrue(any(a != b and a.startswith(b) for a in names for b in names))
                    cost = c.expected((names, targets))
                    self.assertEqual(cost[1], 0)
                    costs.append(cost[0])
                # Any Alt that changes the cursor must type at least one
                # suffix letter. A single such letter distinguishes the target.
                self.assertEqual(costs, [distance - 1, distance, distance])
