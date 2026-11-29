"""Independent small exhaustive controls and statements' upper-bound checks."""
from collections import deque
from itertools import combinations, permutations, product
from pathlib import Path
import random
import unittest

import dataset_eval as small
from rerun_dataset import admissible, answer, chameleons, colorings, garbage, parse, unbalanced, verdict


class SemanticTests(unittest.TestCase):
    def test_chameleon_enumeration(self):
        for n in range(1, 4):
            for k in range(1, 7):
                impartial = small.agc021_e([[str(n), str(k)]])[0]
                self.assertEqual(chameleons(n, k), impartial)

    def test_kenken_exhaustive(self):
        for n in (5, 6):
            for a, b, c, d in permutations(range(1, n + 1), 4):
                if not (a < b and a < c and b < d):
                    continue
                for rocks in product(".#", repeat=n-4):
                    extra = iter(rocks)
                    grid = "".join("." if i in (a,b,c,d) else next(extra) for i in range(1,n+1))
                    data = f"{n} {a} {b} {c} {d}\n{grid}\n".encode()
                    expect = small.expected_output("agc034_a", data).strip()
                    self.assertEqual(verdict("agc034_a", data, expect, expect), "semantic_match")

    def test_cell_distance_literal_placements(self):
        for n,m in ((1,8), (2,4), (3,3)):
            squares = list(product(range(n), range(m)))
            for k in range(2, len(squares)+1):
                literal = sum(abs(a-c)+abs(b-d) for chosen in combinations(squares,k)
                              for (a,b),(c,d) in combinations(chosen,2))
                self.assertEqual(answer("abc127_e",(n,m,k)),(literal,))

    def test_trash_trips(self):
        for points in ((1,3), (1,5,7), (3,7,9,10), (1,3,4,8,12)):
            n = len(points)
            for energy in (1, 6, 47):
                best = float("inf")
                # Enumerate every itinerary and every placement of unloading stops.
                for order in permutations(points):
                    for unload in product((False,True), repeat=n-1):
                        pos = carried = cost = 0
                        for dest, drop in zip(order, (*unload,True)):
                            cost += abs(dest-pos) * (carried+1)**2 + energy
                            pos = dest
                            carried += 1
                            if drop:
                                cost += pos * (carried+1)**2 + energy
                                pos = carried = 0
                        best = min(cost,best)
                self.assertEqual(garbage(energy,points),best)

    def test_colors_literal_swaps(self):
        rng = random.Random(31)
        for _ in range(40):
            balls = [(rng.randrange(1,4),rng.randrange(1,8)) for _ in range(5)]
            x,y = rng.randrange(1,12),rng.randrange(1,12)
            allowed = [(i,j) for i,j in combinations(range(len(balls)),2)
                       if balls[i][1]+balls[j][1] <= (x if balls[i][0]==balls[j][0] else y)]
            initial = tuple(range(5))
            seen, queue = {initial}, deque([initial])
            while queue:
                state = queue.popleft()
                for i,j in allowed:
                    updated = list(state)
                    updated[i],updated[j] = state[j],state[i]
                    key = tuple(updated)
                    if key not in seen:
                        seen.add(key)
                        queue.append(key)
            expected = {tuple(balls[t][0] for t in row) for row in seen}
            self.assertEqual(colorings(x,y,balls),len(expected))

    def test_wildcard_full_enumeration(self):
        for n in range(1,7):
            for seq in product(b"01?",repeat=n):
                best = n
                for fill in product(b"01", repeat=seq.count(63)):
                    it = iter(fill)
                    height = low = high = 0
                    for ch in seq:
                        active = next(it) if ch == 63 else ch
                        height += 1 if active == 49 else -1
                        low, high = min(low,height), max(high,height)
                    best = min(best, high-low)
                self.assertEqual(unbalanced(bytes(seq)), best)

    def test_domain_and_semantics(self):
        base = b"200000 1 199999 200000 2\n" + b"." * 200000 + b"\n"
        self.assertFalse(admissible("agc034_a", base))
        self.assertTrue(admissible("agc034_a", b"200000 1 2 200000 199999\n" + b"." * 200000))
        self.assertTrue(admissible("abc127_e", b"1 200000 200000"))
        self.assertTrue(admissible("agc045_b", b"?"*1000000))
        self.assertFalse(admissible("agc045_b", b"?"*1000001))
        self.assertFalse(admissible("agc027_b", b"2 1\n7 7"))
        self.assertFalse(admissible("agc012_d", b"1 3 4\n2 1"))
        self.assertEqual(verdict("abc127_e", b"1 0002 2", b"1", b"+001"), "semantic_match")
        self.assertEqual(verdict("abc156_c", b"1\n5", b"2", b"0"), "reference_failure")
        self.assertEqual(verdict("abc156_c", b"1\n5", b"0", b"1"), "accepted")
        self.assertEqual(verdict("abc156_c", b"2\n5", b"0", b"1"), "invalid_input")
        self.assertEqual(verdict("not_in_cohort", b"", b"0", b"1"), "unsupported")


if __name__ == "__main__":
    unittest.main()
