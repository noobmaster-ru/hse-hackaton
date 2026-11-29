import unittest

from demo import TASKS, cases, parse_code, repair_case


class DemoTest(unittest.TestCase):
    def test_holdout_independent_and_disjoint(self):
        for task in TASKS:
            suite = cases(task, b"")
            self.assertEqual(suite, cases(task, b""))
            self.assertEqual(len(set(c.stdin for c in suite)), 12)
            self.assertEqual(sum(c.partition == "holdout" for c in suite), 6)
            ctl = {c.label: {"status": "pass"} for c in suite}
            initial = {c.label: {"status": "wrong_answer" if c.partition == "holdout" else "pass"}
                       for c in suite}
            self.assertIsNone(repair_case(suite, ctl, initial))
            initial[suite[0].label]["status"] = "wrong_answer"
            self.assertEqual(repair_case(suite, ctl, initial), suite[0])
            ctl[suite[0].label]["status"] = "infrastructure_error"
            self.assertIsNone(repair_case(suite, ctl, initial))

    def test_source_extraction(self):
        self.assertEqual(parse_code("```python\nprint(5)\n```"), b"print(5)\n")
        self.assertEqual(parse_code("print(1)"), b"print(1)\n")
        self.assertIsNone(parse_code("  "))
        self.assertIsNone(parse_code("```python\nprint(1)"))
