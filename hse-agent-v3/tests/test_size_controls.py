from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock
from harness.runtime.artifacts import Artifacts
from acceptance.scale_controls import SizeStudy, sparse_series


class SizeControls(unittest.TestCase):
    def test_model_and_local_measurements_use_the_same_tiers_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = Mock()
            engine.complete = False
            engine.deadline = time.monotonic() + 10
            engine.solutions = {"8-4": {"status": "open"}}
            engine.task.statement = b"unused edges"
            engine.run_family.return_value = {"observation_ids":[]}
            prior = {"solutions":{"8-4":{"observations":20}}}
            cases = [({"vertices":i},str(i).encode()) for i in (3,4,5)]
            study = SizeStudy(engine,cases,Artifacts(Path(tmp)),Mock(),prior)
            self.assertIn("error", study.dispatch("measure_sizes", {"tiers":[True]}))
            self.assertEqual(study.dispatch("measure_sizes", {"tiers":[2,2]})["remaining"],[1,3])
            study.dispatch("measure_sizes", {"tiers":[]})
            self.assertTrue(study.complete)
            self.assertEqual([c["vertices"] for c in study.series],[4,3,5])
            self.assertEqual(engine.run_family.call_count,3)

    def test_path_and_cycle_have_known_answers(self):
        from harness.contracts import contract_for
        c = contract_for("8")
        for meta, raw in sparse_series():
            case = c.parse(raw)
            # A path from end to end uses every edge. Antipodal vertices of
            # an even cycle admit two shortest paths covering the entire cycle.
            self.assertEqual(c.expected(case),(0,),meta)

    def test_grouped_names_hold_size_and_itinerary_fixed(self):
        from acceptance.scale_controls import name_series
        from harness.contracts import contract_for
        contract = contract_for("3")
        controls = iter(name_series())
        for meta, raw in controls:
            grouped_meta, grouped_raw = next(controls)
            names, targets = contract.parse(raw)
            grouped, route = contract.parse(grouped_raw)
            self.assertEqual(meta["files"], len(grouped))
            self.assertEqual(targets, route)
            self.assertEqual(len(raw), len(grouped_raw))
            half = grouped_meta["stem_length"]
            self.assertEqual([n[half:] for n in names], [n[half:] for n in grouped])
            self.assertEqual(len(set(n[:half] for n in grouped)), 16)
