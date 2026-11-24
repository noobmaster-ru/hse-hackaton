"""Verify strategy attribution and pair outcomes with scripted replies."""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from experiment_fixtures import CASES
from experiments import search
from generation.ledger import Ledger, Limits
from generation.transport import Scripted


class ExperimentTests(unittest.TestCase):
    def run_case(self, variant, case, replies, *, request_limit=2):
        task = case.record()
        transport = Scripted(replies)
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(
                Path(directory) / "state.sqlite", Limits(requests=request_limit)
            )
            with closing(ledger.db):
                result = search(
                    ledger, transport, variant, task, task["incorrect"][0], case.check
                )
        return result, transport.calls

    def test_boundary_strategy_adds_one_shot_miss(self):
        case = CASES[1]
        result, calls = self.run_case("A", case, [{"stdin": "2\n"}], request_limit=1)
        self.assertEqual((result["status"], calls), ("not_found", 1))

        result, calls = self.run_case("B", case, [{"stdin": "2\n"}], request_limit=1)
        self.assertEqual(
            (result["stdin"], result["strategy"], calls), ("0\n", "boundary", 1)
        )
        self.assertEqual([check["verdict"] for check in result["checks"]], ["WA", "WA"])

    def test_feedback_can_add_boundary_miss(self):
        case = CASES[-1]
        result, calls = self.run_case("C", case, [{"stdin": "2\n"}, {"stdin": "10\n"}])
        self.assertEqual(
            (result["stdin"], result["strategy"], calls), ("10\n", "feedback", 2)
        )

    def test_invalid_response_causes_one_shot_miss(self):
        result, calls = self.run_case("A", CASES[0], [{"invalid": "1"}])
        self.assertEqual(
            (result["status"], result["parse_errors"], calls), ("not_found", 1, 1)
        )
