import json
from pathlib import Path
import tempfile
import unittest

from study import CAP, INFORMATION, Ledger, TASKS, initial, make_engine, parse_stdin, plan, study_config
from harness.dataset import Program, TaskSet


class StudyTests(unittest.TestCase):
    def test_order_and_accounting(self):
        rows = plan()
        self.assertEqual(len(set(rows)), len(rows))
        self.assertEqual(len(rows)*CAP+1, 97)
        self.assertEqual([t for t in TASKS if (t,INFORMATION[0]) in rows], list(TASKS[:2]))
        with tempfile.TemporaryDirectory() as d:
            ledger=Ledger(Path(d)/"ledger")
            for _ in range(CAP):
                ledger.reserve("t","arm")
            with self.assertRaises(RuntimeError):
                ledger.reserve("t","arm")
            for i in range(99-CAP):
                ledger.reserve(str(i),"arm")
            with self.assertRaises(RuntimeError):
                ledger.reserve("other","arm")

    def test_interventions(self):
        p=Program(b"print(21)","py")
        t=TaskSet("abc156_c",b"example",p,{"one":Program(b"print(6)","py")},{})
        for arm in ("full","no_fewshot","no_target","no_restart","basic_agent",*INFORMATION):
            cfg=study_config(arm)
            ctx=make_engine(arm,t.problem_id)(t,cfg,None,None).context
            messages=initial(arm,t.problem_id)(ctx,{})
            self.assertEqual("print(21)" in messages[1]["content"],arm!="hidden_reference")
            self.assertEqual("print(6)" in messages[1]["content"],arm!="black_box")
            self.assertEqual("# Synthetic examples" in messages[0]["content"],arm not in ("basic_agent","no_fewshot"))
            self.assertEqual("distinguishing predicate" in messages[0]["content"],arm!="basic_agent")
            self.assertEqual(cfg["restart"]["enabled"],arm not in ("basic_agent","no_restart"))
            self.assertEqual(cfg["target_search"]["enabled"],arm not in ("basic_agent","no_restart","no_target"))
        self.assertIsNone(parse_stdin('{"stdin":5}'))
        self.assertIsNone(parse_stdin('example'))
        self.assertEqual(parse_stdin(json.dumps({"stdin":"1\n"})),"1\n")


if __name__ == "__main__":
    unittest.main()
