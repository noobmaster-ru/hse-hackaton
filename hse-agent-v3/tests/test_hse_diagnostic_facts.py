import json
import unittest

from harness.history import hse_view, wire_size
from tests.test_harness_history import append_group


class HseDiagnosticFacts(unittest.TestCase):
    def test_replayed_screen_evidence_survives_large_screen_and_newer_calls(self):
        replay = {"status": "reproduced_reference_disagreement", "case_id": "case-0001",
                  "verification": "diagnostics/variant-b/case-0001/summary.json"}
        sample = {"case": {"id": "case-0001"}, "reference": {"stdout": "YES\n"},
                  "variant-b": {"stdout": "NO"}, "outcomes": {"variant-b": {"diagnostic_replay": replay}}}
        screen = {"families": [{"family": "gen-001", "example": sample}]}
        transcript = [{"role": "system", "content": "rule"}, {"role": "user", "content": "task"}]
        paths = {}
        append_group(transcript, paths, 1, [("batch", "screen_families", {}, screen)])
        for number in range(2, 16):
            append_group(transcript, paths, number, [(str(number), "run_family", {},
                         {"tested": 1, "example": {"input_preview": "x" * 1200}})])
        request, meta = hse_view(transcript, paths, budget=4800)
        self.assertGreater(meta["omitted_groups"], 1)
        self.assertLessEqual(wire_size(request[2:]), 4800)
        digest = json.loads(request[2]["content"])
        self.assertEqual(digest["reproduced_disagreements"]["variant-b"],
                         {**replay, "reference": {"stdout": "YES\n"}, "variant-b": {"stdout": "NO"}})
