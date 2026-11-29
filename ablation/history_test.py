import unittest
from history import prefix, reconstruct


class TestHistory(unittest.TestCase):
    def test_audit_confirmation_appears_only_when_verified(self):
        def event(t, kind, data, output=None):
            return (t, t, "a", dict(name=kind, input=data, output=output or {}))

        events = [
            event(1, "llm_request_started", {}),
            event(2, "case_completed", {"id":"c", "sha256":"x"}, {"outcomes":{"v":{"executed":True}}}),
            event(3, "llm_request_started", {}),
            event(4, "verification_completed", {"candidate_id":"z"}, {"verified":True, "input_sha256":"x"}),
            event(5, "harness_finished", {}),
        ]
        audit = {"cases":{("a","c","x"):{"v"}}, "finals":{("a","z","x"):("v",True)}}
        points = reconstruct(events, {"a":{"v"}, "b":{"w"}}, audit, 0)
        early = prefix(points, "calls", 1)
        self.assertEqual((early["oracle"], early["accepted"], early["active"], early["unstarted"]), (1,0,1,1))
        self.assertEqual((points[-1]["accepted"], points[-1]["active"], points[-1]["search_executions"]), (1,0,2))
