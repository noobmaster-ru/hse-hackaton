import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from harness.runtime.sandbox import Execution
from harness.contracts import contract_for
from harness.prior import family_coverage
from tests import test_harness_engine


class MeasuredCoverageTests(unittest.TestCase):
    def test_graph_controls_keep_topology_and_change_expected_count(self):
        contract = contract_for("8")
        for seed in (2, 7):
            for scale in (1, 100):
                data = list(contract.generate("edge_copy_controls", seed, 3, scale))
                cases = [contract.parse(raw) for raw in data]
                counts = [contract.expected(case)[0] for case in cases]
                self.assertEqual(counts[0], counts[1])
                self.assertEqual(counts[2] - counts[0], len(cases[2][0]) - len(cases[0][0]))
                self.assertGreater(counts[2], counts[0])
                self.assertEqual(len(cases[2][0]), len(cases[1][0]))
                self.assertTrue(all(case[1:] == cases[0][1:] for case in cases))
                self.assertEqual(contract.input_metrics(data[0])["vertices"], 4 + scale)

    def test_file_prefix_pair_distribution(self):
        contract = contract_for("3")
        data = b"4\na\naaaaaaaax\naaaaaaaay\nb\n1\n1\n"
        self.assertEqual(contract.input_metrics(data), {"files": 4, "max_name_length": 9, "file_pairs": 6,
                         "pairs_lcp_at_least_1": 3, "pairs_lcp_at_least_8": 1,
                         "pairs_lcp_at_least_64": 0, "pairs_lcp_at_least_512": 0})

    def test_batch_counts_only_new_executed_inputs(self):
        contract = contract_for("8")
        fixture = test_harness_engine.EngineTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        def run(box, program, data):
            answer, = contract.expected(contract.parse(data))
            return Execution("success", str(answer).encode())
        engine = fixture.start(run, contract=contract)
        data = "3 3\n1 2\n2 1\n2 3\n1 3\n"
        result = engine.run_family("explicit", inputs=["invalid", data, data])
        self.assertEqual((result["duplicates"], result["invalid"]), (1, 1))
        self.assertEqual(result["coverage"], {"measured_inputs": 1, "ranges": {"vertices": [3, 3],
                         "edges": [3, 3], "distinct_edge_pairs": [2, 2],
                         "max_edge_multiplicity": [2, 2], "terminal_distance": [2, 2]}})
        summary = engine.screen_families(["edge_copy_controls"], count_per_family=3)["families"][0]
        self.assertEqual(summary["coverage"]["measured_inputs"], 3)
        self.assertEqual(summary["coverage"]["ranges"]["max_edge_multiplicity"][0], 1)
        self.assertGreater(summary["coverage"]["ranges"]["max_edge_multiplicity"][1], 1)

    def test_historical_family_report_backfills_only_executed_observations(self):
        task = SimpleNamespace(contract_id="8", submissions={"8-a": None})
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ids = ["case-0001", "case-0002"]
            for cid, executed in zip(ids, [True, False]):
                case = root / "observations" / cid
                (case / "8-a").mkdir(parents=True)
                (case / "input.txt").write_bytes(b"2 1\n1 2\n1 2\n")
                (case / "8-a/execution.json").write_text(json.dumps({"executed": executed}))
            result = family_coverage({"observation_ids": ids}, root, task)
            self.assertEqual(result["measured_inputs"], 1)
            self.assertEqual(result["ranges"]["vertices"], [2, 2])
