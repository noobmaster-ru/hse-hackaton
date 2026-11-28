import json
import unittest
from types import SimpleNamespace

from harness.profile import Profile
from harness.generated import ExperimentTools
from harness.history import hse_view, wire_size
from harness.tools.experiments import experiment_tools
from tests.test_harness_history import append_group


class HseDiagnosticFacts(unittest.TestCase):
    def test_reduction_is_available_only_for_a_verified_case_with_budget(self):
        rows = {"10-4": {"status": "open", "reference_disagreement": {"case_id": "case-0004"}},
                "10-5": {"status": "open"}}
        engine = SimpleNamespace(solutions=rows, target_counts=dict.fromkeys(rows, 0),
                                 target_limits=dict.fromkeys(rows, 1), checked=None, cases={}, shared=0,
                                 tools=experiment_tools(["polygons"], rows), context={}, files=None, trace=None)
        experiments = ExperimentTools(engine, {"sandbox": {}}, None, float("inf"))
        profile = Profile(experiments)
        profile.messages.append({"role": "assistant", "content": "First screen complete"})

        def offers():
            return {tool["function"]["name"]: tool["function"] for tool in profile.request_tools("hse", experiments)}

        self.assertNotIn("shrink_case", offers())
        rows["10-5"].update(status="verified", case_id="case-0006")
        schema = offers()["shrink_case"]["parameters"]["properties"]
        self.assertEqual(schema["id"]["enum"], ["case-0006"])
        self.assertEqual(schema["target"]["enum"], ["10-5"])
        engine.target_counts["10-5"] = 1
        self.assertNotIn("shrink_case", offers())

    def test_replayed_screen_evidence_survives_large_screen_and_newer_calls(self):
        replay = {"status": "reproduced_reference_disagreement", "case_id": "case-0033",
                  "verification": "diagnostics/10-5/case-0033/summary.json"}
        sample = {"case": {"id": "case-0033"}, "reference": {"stdout": "YES\n"},
                  "10-5": {"stdout": "NO"}, "outcomes": {"10-5": {"diagnostic_replay": replay}}}
        screen = {"families": [{"family": "polygons", "example": sample}]}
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
        self.assertEqual(digest["reproduced_disagreements"]["10-5"],
                         {**replay, "reference": {"stdout": "YES\n"}, "10-5": {"stdout": "NO"}})
