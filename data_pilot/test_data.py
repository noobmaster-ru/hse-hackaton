import json
import unittest
from pathlib import Path
from unittest.mock import patch

from data_pilot.loader import _select, load_custom
from data_pilot.metrics import summarize


class DataTests(unittest.TestCase):
    def test_separate_reference_labels_and_duplicates(self):
        def entries(*codes):
            return [{"language": "cpp", "code": c} for c in codes]
        row = {
            "correct_submissions": entries("a", "a", "b", "c", "ambiguous"),
            "incorrect_submissions": entries("d", "e", "ambiguous") +
                                     [{"language": "py3", "code": "print(1)"}],
        }
        selected = _select(row)
        good = [selected["reference"], *(s["code"] for s in selected["correct"])]
        self.assertEqual(set(good), {"a", "b", "c"})
        self.assertEqual({s["code"] for s in selected["incorrect"]}, {"d", "e"})
        self.assertEqual(selected, _select(row))

    def test_custom_special_checker(self):
        row = {"id": "demo", "description": "demo", "validator": "val",
               "reference": "ref", "checker": "special", "standard": "c++20",
               "incorrect": [{"code": "wa"}], "tests": [{"input": "1\n", "output": "2\n"}]}
        with patch.object(Path, "read_text", return_value=json.dumps(row)):
            loaded = load_custom("demo.json")
            self.assertEqual(loaded["checker"], "special")
            self.assertEqual(loaded["standard"], "c++20")
            self.assertEqual(len(loaded["incorrect"][0]["id"]), 64)

    def test_paired_metrics_partial_budget(self):
        def record(i, label, before, after, targeted=False, confirmed=False):
            return dict(id=i, problem_id="p", label=label, before=before, after=after,
                        targeted=targeted, confirmed=confirmed)
        result = summarize([
            record(1, "correct", "pass", "pass"), record(2, "correct", "pass", "infra"),
            record(3, "incorrect", "pass", "fail", True, True),
            record(4, "incorrect", "pass", "pass"), record(5, "incorrect", "fail", "fail"),
            record(6, "incorrect", "pass", "infra", True),
        ], ["valid", "valid", "invalid", "infra"])
        self.assertEqual(result["paired"], 4)
        self.assertEqual(result["before"]["TPR"]["denominator"], 1)
        self.assertEqual(result["before"]["TNR"]["rate"], 1 / 3)
        self.assertEqual(result["after"]["TNR"]["rate"], 2 / 3)
        self.assertEqual(result["HSR"]["rate"], 1 / 2)
        self.assertEqual(result["target_coverage"]["rate"], 2 / 3)
        self.assertEqual(result["valid_inputs"]["rate"], 2 / 3)
        self.assertEqual(result["validation_coverage"]["rate"], 3 / 4)
        self.assertIsNone(summarize([], [])["HSR"]["rate"])


if __name__ == "__main__":
    unittest.main()
