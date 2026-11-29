import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from rerun_study import CALLS, CASES, PLAN, config, enforce_target_budget, messages_for, parse_direct, profile, reserve


class RerunTests(unittest.TestCase):
    def test_stock_and_ablations(self):
        ctx={"statement":"test"}
        stock=profile.initial_messages(ctx,{})
        self.assertEqual(messages_for("full")(ctx,{}), stock)
        for arm in ("no_fewshot","basic_agent"):
            msg=messages_for(arm)(ctx,{})
            self.assertNotIn("# Synthetic examples",msg[0]["content"])
            self.assertEqual(msg[1],stock[1])
        self.assertIn("distinguishing predicate", messages_for("no_fewshot")(ctx,{})[0]["content"])
        self.assertNotIn("distinguishing predicate", messages_for("basic_agent")(ctx,{})[0]["content"])
        self.assertFalse(config("no_target")["target_search"]["enabled"])
        self.assertFalse(config("no_restart")["restart"]["enabled"])

    def test_common_cap_at_transition(self):
        controller=SimpleNamespace(config={})
        self.assertTrue(enforce_target_budget(controller,13,102,182))
        self.assertEqual(controller.config,dict(max_calls=CALLS-13,max_cases_per_task=CASES-102,task_seconds=182))
        self.assertFalse(enforce_target_budget(controller,CALLS,102,182))

    def test_ledger_parallel(self):
        with tempfile.TemporaryDirectory() as root:
            with ThreadPoolExecutor(3) as pool:
                counts=list(pool.map(lambda _:reserve(Path(root)/"db","a","full"),range(CALLS)))
            self.assertEqual(sorted(counts),list(range(1,CALLS+1)))
            with self.assertRaises(RuntimeError):
                reserve(Path(root)/"db","a","full")
        self.assertEqual(len(set(PLAN["tasks"])),10)

    def test_direct_contract(self):
        self.assertEqual(parse_direct('```json\n{"stdin":"4"}\n```'),"4")
        self.assertIsNone(parse_direct('Here is the answer: {"stdin":"4"}'))


if __name__=="__main__":
    unittest.main()
