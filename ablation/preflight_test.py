import unittest

from preflight import official_samples


class PreflightTests(unittest.TestCase):
    def test_raw_inputs_and_order(self):
        text = b"Problem\nSample Input 1\n1 2\n\nSample Output 1\n3\n"
        case, = official_samples(text, 1)
        self.assertEqual((case.stdin, case.expected), (b"1 2\n", b"3\n"))

    def test_missing_example_is_an_error(self):
        with self.assertRaises(ValueError):
            official_samples(b"Sample Input 1\n1\n", 1)
