import json
from pathlib import Path
import tempfile
import unittest

from harness.agent import run_agent
from harness.history import HISTORY_BYTES, hse_view, wire_size
from harness.runtime.openrouter import ProviderError
from harness.runtime.providers import HSE
from tests.test_harness_agent import Engine, QueueProvider, answer, call, request_state


class HistoryTests(unittest.TestCase):
    def test_digest_and_complete_multitool_groups(self):
        messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "full source"}]
        for n in range(15):
            calls = [call(f"{n}.{i}", "test_input", {"stdin": str(i)}) for i in range(2)]
            messages.append({"role": "assistant", "content": None, "tool_calls": calls})
            for fn in calls:
                result = {"status": "observed_match", "remaining_cases": 10,
                          "results": [{"candidate_id": "example-id"}], "preview": "И" * 700}
                messages.append({"role": "tool", "tool_call_id": fn["id"],
                                 "content": json.dumps(result, ensure_ascii=False)})
        snapshot = json.dumps(messages)
        view, meta = hse_view(messages)
        self.assertEqual(view[:2], messages[:2])
        self.assertEqual(view[-3:], messages[-3:])
        self.assertEqual(snapshot, json.dumps(messages))
        self.assertGreater(meta["omitted_groups"], 0)
        self.assertEqual(meta["sent_dynamic_bytes"], wire_size(view[2:]))
        self.assertLessEqual(meta["sent_dynamic_bytes"], HISTORY_BYTES)
        facts = json.loads(view[2]["content"])["last_recorded_observations"]
        self.assertEqual(facts[-1]["checked_candidate_ids"], ["example-id"])
        for i, message in enumerate(view):
            if message["role"] == "assistant":
                ids = [c["id"] for c in message["tool_calls"]]
                self.assertEqual(ids, [m["tool_call_id"] for m in view[i+1:i+1+len(ids)]])

    def test_retries_compacted_request_and_keeps_full_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine = Engine(root)
            pending = {"variant-1": {"recommended": [{"candidate_id": "persisted-example"}]}}
            engine.feedback = lambda: {"state": {"pending_count": 1, "pending_by_target": pending}}
            engine.dispatch = lambda *_: {"tested": 1, "preview": "д" * 20000}
            probe = answer(call("same", "probe", {}))
            provider = QueueProvider(probe, ProviderError("temporary", http_status=429), probe)
            result = run_agent(engine, max_calls=3, provider=provider, model_config={
                "provider": "hse", "model": HSE.model, "request_interval_seconds": 0, "timeout_seconds": 1})
            self.assertEqual(result["llm_calls"], 3)
            self.assertEqual([request_state(r)["remaining_physical_requests"] for r in provider.requests], [3, 2, 1])
            self.assertEqual(request_state(provider.requests[2])["pending_by_target"], pending)
            self.assertEqual(provider.requests[1]["messages"][2:], provider.requests[2]["messages"][2:])
            self.assertLessEqual(wire_size(provider.requests[2]["messages"][2:]), HISTORY_BYTES)
            archive = json.loads((root / "agent/messages.json").read_bytes())
            self.assertEqual(len(json.loads(archive[-1]["content"])["preview"]), 20000)
            meta = json.loads((root / "agent/calls/003/metadata.json").read_bytes())
            self.assertEqual(meta["retry_of"], 2)
            self.assertEqual(meta["history"]["omitted_groups"], 1)
