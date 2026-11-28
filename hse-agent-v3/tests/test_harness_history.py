import json
from pathlib import Path
import tempfile
import unittest

from harness.runtime.artifacts import Artifacts
from harness.runtime.openrouter import ProviderError, Reply
from harness.runtime.providers import HSE
from harness.runtime.trace import Trace
from harness.agent import run_agent
from harness.history import HISTORY_BYTES, hse_view, wire_size


def action(cid, name, arguments):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def append_group(messages, paths, number, calls):
    requests = [action(cid, name, args) for cid, name, args, _ in calls]
    messages.append({"role": "assistant", "content": None, "tool_calls": requests})
    for n, (cid, _, _, result) in enumerate(calls):
        paths[len(messages)] = f"agent/calls/{number:03}/tool-{n+1:02}.json"
        messages.append({"role": "tool", "tool_call_id": cid, "content": json.dumps(result, ensure_ascii=False)})


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.messages = [{"role": "system", "content": "fixed system"}, {"role": "user", "content": "full statement"}]
        self.paths = {}

    def test_digest_and_complete_multitool_groups(self):
        for n in range(9):
            append_group(self.messages, self.paths, n+1, [
                (f"A-{n}", "run_family", {"family": "digits", "scale": 7}, {"family_id": f"f-{n}", "tested": n}),
                (f"B-{n}", "read_submission", {"target": "1-2"}, {"source": "И"*1200})])
        self.messages.append({"role": "user", "content": "Repair the last call"})
        snapshot = json.dumps(self.messages)
        request, meta = hse_view(self.messages, self.paths)
        self.assertEqual(request[:2], self.messages[:2])
        self.assertEqual(request[-4:], self.messages[-4:])
        self.assertEqual(snapshot, json.dumps(self.messages))
        self.assertGreater(meta["omitted_groups"], 0)
        self.assertEqual(meta["sent_dynamic_bytes"], wire_size(request[2:]))
        self.assertLessEqual(meta["sent_dynamic_bytes"], HISTORY_BYTES)
        digest = json.loads(request[2]["content"])
        self.assertTrue(any(r["result"].get("family_id") and r["scale"] == 7 for r in digest["recent_observations"]))
        for i, message in enumerate(request):
            if message["role"] == "assistant":
                ids = [c["id"] for c in message["tool_calls"]]
                self.assertEqual(ids, [m["tool_call_id"] for m in request[i+1:i+1+len(ids)]])

    def test_large_batch_preview_with_reference_and_full_last_source(self):
        cid = "read-" + "unique"*60
        result = {"families": [{"family": "counts", "tested": 7, "observation_ids": list(range(6000)),
                                "example": {"input_preview": "α"*7000}}]}
        append_group(self.messages, self.paths, 2, [("batch", "screen_families", {}, result),
                     (cid, "read_submission", {"target":"1-1"}, {"source": "x"*23000})])
        request, meta = hse_view(self.messages, self.paths)
        self.assertEqual(request[2], self.messages[2])
        self.assertEqual(request[-1], self.messages[-1])
        preview = json.loads(request[-2]["content"])
        self.assertEqual(preview["result"]["families"], [{"family":"counts", "tested":7}])
        self.assertEqual(preview["artifact"], "agent/calls/002/tool-01.json")
        self.assertEqual(meta["preview_tool_ids"], ["batch"])
        self.assertIn("budget_exception", meta)
        self.assertEqual(len(json.loads(self.messages[-2]["content"])["families"][0]["observation_ids"]),6000)

    def test_live_loop_retries_exact_compacted_request_and_keeps_archive(self):
        class Engine:
            complete = False
            tools = [{"type":"function","function":{"name":"run_family","description":"family",
                      "parameters":{"type":"object","properties":{}}}}]
            context = {}
            def dispatch(self, name, args):
                return {"tested": 1, "example": {"input_preview": "д"*20000}}

        class Provider:
            name = "test-HSE"
            def __init__(self):
                self.requests = []
            def complete(self, request):
                self.requests.append(request)
                n = len(self.requests)
                if n == 3:
                    raise ProviderError("temporary", http_status=429)
                return Reply(None,{},finish_reason="tool_calls",tool_calls=[action(f"c-{n}","run_family",{})])

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            engine = Engine()
            engine.files = Artifacts(root)
            engine.trace = Trace("test",root,{})
            provider = Provider()
            result = run_agent(engine, max_calls=4, provider=provider,model_config={
                "provider":"hse","model":HSE.model,"request_interval_seconds":0,"timeout_seconds":1})
            self.assertEqual(result["llm_calls"],4)
            self.assertEqual(provider.requests[2], provider.requests[3])
            self.assertLessEqual(wire_size(provider.requests[3]["messages"][2:]),HISTORY_BYTES)
            archive = json.loads((root/"agent/messages.json").read_bytes())
            self.assertEqual(len(json.loads(archive[-1]["content"])["example"]["input_preview"]),20000)
            meta = json.loads((root/"agent/calls/004/metadata.json").read_bytes())
            self.assertEqual(meta["retry_of"], 3)
            self.assertTrue(meta["history"]["preview_tool_ids"])
