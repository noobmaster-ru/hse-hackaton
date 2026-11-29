"""Run input-domain tests and check all selected official sample answers."""
import argparse
import itertools
import json
from pathlib import Path
import re
import unittest

from dataset_eval import evaluate, expected_output, validate_small
from dataset_sample import select


class EvaluatorTests(unittest.TestCase):
    def test_grid_placements_against_literal_enumeration(self):
        for n, m in ((1, 4), (2, 3), (3, 3)):
            points = list(itertools.product(range(n), range(m)))
            for k in range(2, len(points) + 1):
                cost = sum(abs(i - x) + abs(j - y)
                           for subset in itertools.combinations(points, k)
                           for (i, j), (x, y) in itertools.combinations(subset, 2))
                self.assertEqual(expected_output("abc127_e", f"{n} {m} {k}\n".encode()), f"{cost}\n".encode())

    def test_semantic_controls(self):
        controls = [
            ("agc034_a", b"4 1 2 3 4\n....\n", b"Yes", b"No"),
            ("abc156_c", b"2\n1 3\n", b"2", b"3"),
            ("abc127_e", b"2 2 2\n", b"8", b"7"),
        ]
        for task, data, right, wrong in controls:
            with self.subTest(task=task):
                self.assertTrue(validate_small(task, data))
                self.assertEqual(evaluate(task, data, right, right), "semantic_match")
                self.assertEqual(evaluate(task, data, right, wrong), "accepted")
                self.assertEqual(evaluate(task, data, wrong, right), "reference_failure")

    def test_invalid_and_unknown(self):
        for task, data, verdict in [
            ("agc034_a", b"4 1 2 2 4\n....\n", "invalid_input"),
            ("agc034_a", b"4 1 2 3 4\n..#.\n", "invalid_input"),
            ("agc034_a", b"21 1 2 3 4\n" + b"." * 21 + b"\n", "unsupported"),
            ("abc156_c", b"2\n1 101\n", "invalid_input"),
            ("abc156_c", b"2\n1 4 5\n", "invalid_input"),
            ("abc127_e", b"4 4 17\n", "invalid_input"),
            ("abc127_e", b"3 6 2\n", "unsupported"),
        ]:
            with self.subTest(task=task, data=data):
                self.assertFalse(validate_small(task, data))
                self.assertEqual(evaluate(task, data, b"", b""), verdict)

    def test_integer_equivalence(self):
        self.assertEqual(evaluate("abc127_e", b"2 2 2", b"8", b"\t+008\n"), "semantic_match")


def check_samples(dataset):
    results = {}
    for pair in select(dataset)["pairs"]:
        task = pair["task"]
        statement = (dataset / pair["paths"]["statement"]).read_text()
        parts = re.split(r"^Sample (Input|Output) (\d+)\r?\n", statement, flags=re.MULTILINE)
        inputs, outputs = {}, {}
        for role, i, value in zip(parts[1::3], parts[2::3], parts[3::3]):
            (inputs if role == "Input" else outputs)[int(i)] = (value.strip() + "\n").encode()
        if len(inputs) != pair["official_sample_count"] or inputs.keys() != outputs.keys():
            raise ValueError(f"Sample extraction failed for {task}")
        statuses = {i: evaluate(task, data, outputs[i], outputs[i]) for i, data in inputs.items()}
        if any(s not in ("semantic_match", "unsupported") for s in statuses.values()):
            raise ValueError(f"Official sample mismatch for {task}: {statuses}")
        results[task] = statuses
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    args = parser.parse_args()
    checks = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(EvaluatorTests))
    if not checks.wasSuccessful():
        raise SystemExit(1)
    print(json.dumps(check_samples(args.dataset), indent=2, sort_keys=True))
