import itertools
import unittest

from harness.contracts import CONTRACTS, contract_for
from harness.families.common import encode


class ContractTests(unittest.TestCase):
    def test_all_controls_and_families(self):
        for name, c in CONTRACTS.items():
            for data, good, bad in c.controls():
                with self.subTest(problem=name):
                    c.validate(data)
                    self.assertEqual(c.judge(data, good, good)["status"], "match")
                    self.assertEqual(c.judge(data, good, bad)["status"], "wrong_answer")
                    self.assertEqual(c.judge(data, bad, good)["status"], "inconclusive")
            for family in c.describe()["families"]:
                for scale in (1, 30, 100):
                    with self.subTest(problem=name, family=family, scale=scale):
                        cases = list(c.generate(family, 11, 5, scale))
                        self.assertEqual(cases, list(c.generate(family, 11, 5, scale)))
                        self.assertEqual(len(cases), 5)
                        for data in cases:
                            c.validate(data)

    def test_apartment_oracle_bruteforce(self):
        c = contract_for("1")
        for k, floors, known, p, floor in itertools.product(range(1, 6), range(1, 4), range(1, 6), range(1, 4), range(1, 4)):
            def address(unit, size):
                landing = (unit - 1) // size
                return landing // floors + 1, landing % floors + 1
            addresses = [address(k, size) for size in range(1, max(k, known) + 1)
                         if address(known, size) == (p, floor)]
            expected = (-1, -1) if not addresses else tuple(
                values[0] if len(set(values)) == 1 else 0 for values in zip(*addresses))
            self.assertEqual(c.expected((k, floors, known, p, floor)), expected)

    def test_semantic_numeric_output(self):
        c = contract_for("2")
        data = b"21\n14\n"
        self.assertEqual(c.judge(data, b"7\n", b" 007 ")["status"], "match")
        self.assertEqual(c.judge(data, b"7", b"7 7")["status"], "wrong_answer")
        self.assertEqual(c.judge(data, b"1", b"7")["status"], "inconclusive")

    def test_file_moves(self):
        c = contract_for("3")
        data = b"6\naba\nx\ny\nabb\nabc\nz\n3\n4 5 5\n"
        # Prefix a matches the current file. The shortest way to file 4 here is
        # a three-key arrow sequence. File 5 then takes a single key.
        valid = b"3\ndown\ndown\ndown\n1\ndown\n0\n"
        self.assertEqual(c.judge(data, valid, valid)["status"], "match")
        self.assertEqual(c.judge(data, valid, b"2\nAlt\na\n1\ndown\n0\n")["status"], "wrong_answer")
        data, via_arrows, _ = c.controls()[0]
        self.assertEqual(c.judge(data, via_arrows, c.controls()[1][1])["status"], "match")

    def test_tournament_feasibility(self):
        c = contract_for("7")
        n = 4
        possible = set()
        for results in itertools.product(range(3), repeat=6):
            scores = [0] * n
            for (a, b), x in zip(itertools.combinations(range(n), 2), results):
                scores[a] += x
                scores[b] += 2 - x
            possible.add(tuple(sorted(scores, reverse=True)))
        for small_first in itertools.combinations_with_replacement(range(7), n):
            scores = small_first[::-1]
            data = encode((n,), scores)
            if scores in possible:
                c.validate(data)
            else:
                with self.assertRaises(ValueError):
                    c.validate(data)
        data, a, _ = c.controls()[0]
        self.assertEqual(c.judge(data, a, c.controls()[1][1])["status"], "match")

    def test_graph_and_shifts(self):
        c = contract_for("8")
        with self.assertRaises(ValueError):
            c.validate(b"4 3\n1 2\n2 3\n2 1\n1 3\n")
        c = contract_for("5")
        data = b"3\n23 59 0 2\n0 0 0 0\n0 1 0 3\n"
        self.assertEqual(c.judge(data, b"1", b"1\n")["status"], "match")

    def test_fibonacci_domain(self):
        c = contract_for("9")
        data = b"4\n-1\n0\n1\n1" + b"0" * 4999 + b"\n"
        valid = b"No\nNo\nYes\nNo\n"
        self.assertEqual(c.judge(data, valid, valid)["status"], "match")
        for data in (b"1\n00\n", b"0\n", b"1\n" + b"7" * 5001,
                     b"500000\n" + b"1\n" * 500000):
            with self.assertRaises(ValueError):
                c.validate(data)

    def test_polygon_boundary_and_crossing(self):
        c = contract_for("10")
        shape = b"0 0\n6 0\n4 2\n6 4\n0 4\n"
        outside = b"5 5 2\n" + shape
        self.assertEqual(c.judge(outside, b"NO", b"YES")["status"], "wrong_answer")
        self.assertEqual(c.judge(b"5 4 2\n" + shape, b"YES", b"NO")["status"], "inconclusive")
        with self.assertRaises(ValueError):
            c.validate(b"4 0 0\n0 0\n3 3\n0 3\n3 0\n")
