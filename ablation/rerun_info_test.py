import unittest

from rerun_dataset_extra import parse_extra, answer_extra


class ContestOraclesTest(unittest.TestCase):
    def test_battle_same_turn(self):
        parsed = parse_extra("abc164_b", [[b"005", b"1", b"5", b"1"]])
        self.assertEqual(answer_extra("abc164_b", parsed), ("Yes",))

    def test_cake_bound(self):
        self.assertEqual(answer_extra("abc100_a", (8, 8)), ("Yay!",))
        self.assertEqual(answer_extra("abc100_a", (9, 1)), (":(",))
        with self.assertRaises(ValueError):
            parse_extra("abc100_a", [[b"9", b"9"]])

    def test_balls(self):
        rows = [[b"blue", b"red"], [b"2", b"1"], [b"red"]]
        self.assertEqual(answer_extra("abc154_a", parse_extra("abc154_a", rows)), (2, 0))
        with self.assertRaises(ValueError):
            parse_extra("abc154_a", [rows[0], rows[1], [b"green"]])


if __name__ == "__main__":
    unittest.main()
