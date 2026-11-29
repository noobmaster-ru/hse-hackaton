"""Long episode journals, complete wire caps, and bounded recovery against a rejecting route."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from harness.agent import run_agent
from harness.context import fit_request
from harness.handoff import HandoffContextError
from harness.history import wire_size
from harness.runtime.openrouter import ProviderError
from tests.test_harness_agent import Engine, QueueProvider, answer, call


class ContextReliability(unittest.TestCase):
    def test_old_and_new_evidence_reachable_after_many_episodes(self):
        source = "def evaluate(value): return sum(value)\n"
        episodes = []
        for n in range(1, 51):
            alias = "variant-1"
            cid = f"candidate-{n:04d}"
            episodes.append({"episode": n, "search_calls": [n, n], "trigger": {"reason": "soft_stagnation"},
                "model_interpretation": {"hypotheses": [{"mechanism": "Check repeated values at range endpoints"}]},
                "facts": [{"call": n, "actions": [{"tool": "test_input", "status":"ok", "cases":[f"case-{n:04d}"],
                    "input_example": str(n) * 5000, "outcomes": {alias: {"candidates":[cid],
                    "statuses":{"candidate_output_difference":1}, "cpu_seconds_range":[.1,n]}}}]}]})
        task = {"statement":"Add the values", "limits":{"seconds":2}, "state":{"pending_count":50},
                "reference":{"source":source}, "submissions":{"variant-1":{"source":source + "# implementation"}},
                "task_checker":{"source":"def validate_input(data): return True"},
                "episode_memory":{"view":"detailed","episodes":episodes, "generator_sources":[]}}
        request = {"tools":[{"name":"probe"}], "messages":[{"role":"system","content":"rules"},
                   {"role":"user","content":json.dumps(task)}]}
        small, size, mode = fit_request(request, 60000)
        self.assertLess(size, 60000)
        self.assertEqual(small["messages"][0],request["messages"][0])
        saved = json.loads(small["messages"][1]["content"])
        for key in ("statement","limits","state","reference","submissions","task_checker"):
            self.assertEqual(saved[key],task[key])
        kept = saved["episode_memory"]["episodes"]
        self.assertEqual(len(kept), 50)
        for n in (1, 50):
            ev = kept[n-1]["evidence"]["variant-1"]
            self.assertEqual(ev["candidates"], [f"candidate-{n:04d}"])
            self.assertEqual(ev["measurements"]["cpu_seconds_range"], [.1,n])
        self.assertEqual(kept[0]["model_interpretation"]["hypotheses"][0]["mechanism"],
                         "Check repeated values at range endpoints")
        self.assertIn(mode, ("digest_recent","digest_all"))
        self.assertTrue(episodes[-1]["facts"][0]["actions"][0]["input_example"])

    def test_mandatory_request_size_includes_tool_schema(self):
        request={"tools":[{"description":"x"*15000}],"messages":[{"role":"system","content":"system"},
                {"role":"user","content":'{"reference":"preserve"}'}]}
        with self.assertRaisesRegex(HandoffContextError,"smallest complete request"):
            fit_request(request, 10000)

    def test_general_413_recovers_on_smaller_body_in_same_episode(self):
        with TemporaryDirectory() as tmp:
            engine=Engine(Path(tmp))
            native=answer(call("a","probe",{}))
            native.tool_calls[0]["function"]["arguments"] = " " * 15000 + "{}"
            provider=QueueProvider(native, ProviderError("too long",http_status=413), answer(call("b","probe",{})))
            stats=run_agent(engine,provider=provider,max_calls=3,model_config={"request_interval_seconds":0})
            self.assertEqual((stats["llm_calls"],stats["context_recoveries"],stats["restarts"]),(3,1,0))
            self.assertLess(wire_size(provider.requests[2]),wire_size(provider.requests[1]))
            meta=json.loads((Path(tmp)/"agent/calls/003/metadata.json").read_text())
            self.assertEqual(meta["retry_of"],2)
            self.assertEqual(meta["request_bytes"], wire_size(provider.requests[2]))
