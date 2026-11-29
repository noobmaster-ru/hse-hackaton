import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from harness.runtime.artifacts import Artifacts
from harness.runtime.openrouter import MODEL, OpenRouter, ProviderError, Reply
from harness.runtime.trace import Trace
from harness.agent import run_agent
from tests.fixtures.transport import smoke


def call(cid, name, args):
    return {"type": "function", "id": cid, "function": {"name": name, "arguments": json.dumps(args)}}


def request_state(request):
    return json.loads(request["messages"][1]["content"])["state"]


def answer(*calls):
    return Reply(text=None, usage={"prompt_tokens": 8}, finish_reason="tool_calls", has_tool_calls=True,
                 envelope={"choices": [{"message": {"role": "assistant", "tool_calls": list(calls)}}]},
                 tool_calls=list(calls))


class FakeClock:
    time = staticmethod(time.time)

    def __init__(self):
        self.now = 1000.0
        self.waits = []

    def monotonic(self):
        return self.now

    def sleep(self, delay):
        self.waits.append(delay)
        self.now += delay


class QueueProvider:
    name = "offline"

    def __init__(self, *items):
        self.items = iter(items)
        self.requests = []

    def complete(self, request):
        self.requests.append(request)
        item = next(self.items)
        if isinstance(item, Exception):
            raise item
        return item(request) if callable(item) else item


class Engine:
    tools = [{"type": "function", "function": {"name": "probe", "description": "Run an experiment.",
             "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}}]
    context = {"statement": "Synthetic task", "submissions": ["1"]}
    complete = False

    def __init__(self, folder):
        self.files = Artifacts(folder)
        self.trace = Trace("sample", folder, {})
        self.calls = []

    def feedback(self):
        return {"state": {"open_targets": [] if self.complete else ["variant-1"], "pending_count": 0}}

    def dispatch(self, name, args):
        self.calls.append((name, args))
        self.complete = len(self.calls) >= 2
        return {"observed": len(self.calls)}


class ModelLoop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = Engine(self.root)
        self.cfg = {"request_interval_seconds": 0, "max_wall_seconds": 4}

    def run_search(self, provider, budget):
        return run_agent(self.engine, max_calls=budget, provider=provider, model_config=self.cfg)

    def test_native_feedback_and_budget(self):
        provider = QueueProvider(answer(call("a", "probe", {})), answer(call("b", "probe", {})))
        summary = self.run_search(provider, 8)
        self.assertEqual((summary["stop_reason"], summary["llm_calls"]), ("complete", 2))
        self.assertEqual(summary["tool_calls"], 2)
        self.assertEqual(summary["token_usage"]["prompt_tokens"]["known_sum"], 16)
        self.assertEqual(summary["token_usage"]["completion_tokens"]["unknown_calls"], 2)
        follow = provider.requests[1]["messages"]
        self.assertEqual(follow[-2]["tool_calls"][0]["id"], "a")
        self.assertEqual(follow[-1], {"role": "tool", "tool_call_id": "a", "content": '{"observed": 1}'})
        self.assertEqual((self.root / "agent/calls/002/request.json").exists(), True)
        self.assertEqual(summary["initial_prompt_tokens"], 8)
        saved = json.loads((self.root / "agent/calls/001/request.json").read_bytes())
        self.assertEqual(summary["initial_request_bytes"], len(json.dumps(saved, ensure_ascii=False).encode()))

    def test_smoke_model_uses_issued_ticket_in_next_turn(self):
        class ObservingProvider:
            name = "offline"

            def complete(self, request):
                last = request["messages"][-1]
                if last["role"] == "user":
                    return answer(call("observe", "observe_pair", {}))
                if last["role"] == "tool" and last["tool_call_id"] == "observe":
                    obj = json.loads(last["content"])
                    return answer(call("confirm", "submit_sum", {"ticket": obj["ticket"], "value": obj["a"] + obj["b"]}))
                raise AssertionError("unexpected tool turn")

        result = smoke(self.engine.files, self.engine.trace, {"model": self.cfg}, ObservingProvider())
        self.assertEqual(result["status"], "verified")
        self.assertEqual((result["agent"]["llm_calls"], result["agent"]["tool_calls"]), (2, 2))
        root = self.root / "agent/calls"
        first = json.loads((root / "001/tool-01.json").read_bytes())
        second = json.loads((root / "002/tool-01.json").read_bytes())
        self.assertEqual(json.loads(second["arguments"])["ticket"], first["result"]["ticket"])

    def test_retry_records_distinct_physical_call(self):
        provider = QueueProvider(ProviderError("busy", http_status=429, retry_after="0"), answer(call("x", "probe", {})))
        self.cfg["max_wall_seconds"] = 30
        with patch("harness.agent.time", FakeClock()):
            summary = self.run_search(provider, 2)
        self.assertEqual((summary["llm_calls"], summary["provider_errors"], summary["stop_reason"]), (2, 1, "llm_call_budget"))
        self.assertEqual([request_state(r)["remaining_physical_requests"] for r in provider.requests], [2, 1])
        self.assertEqual([len(r["messages"]) for r in provider.requests], [2, 2])
        meta = self.root / "agent/calls/002/metadata.json"
        self.assertEqual(json.loads(meta.read_bytes())["retry_of"], 1)

    def test_premature_final_with_pending_gets_one_reminder(self):
        self.engine.feedback = lambda: {"state": {"pending_count": 1, "checker_ready": True}}
        final = Reply("Finished.", {}, finish_reason="stop")
        provider = QueueProvider(final, final)
        result = self.run_search(provider, 4)
        self.assertEqual((result["llm_calls"], result["finish_reminders"], result["stop_reason"]),
                         (2, 1, "model_finished"))
        self.assertIn("verify_candidates", provider.requests[1]["messages"][-1]["content"])
        self.assertEqual(request_state(provider.requests[1])["remaining_physical_requests"], 3)

    def test_last_request_reminds_only_when_pending(self):
        for pending in (0, 1):
            self.engine.feedback = lambda: {"state": {"pending_count": pending}}
            provider = QueueProvider(Reply("Finished.", {}, finish_reason="stop"))
            result = self.run_search(provider, 1)
            self.assertEqual(result["llm_calls"], 1)
            self.assertEqual("reminder" in request_state(provider.requests[0]), bool(pending))

    def test_cached_observation_always_uses_current_state(self):
        def state():
            pending = {} if len(self.engine.calls) > 1 else {"variant-1": {"recommended": ["early"]}}
            return {"state": {"pending_count": len(pending), "pending_by_target": pending}}
        self.engine.feedback = state
        def dispatch(name, args):
            self.engine.calls.append((name, args))
            return {"observed": len(self.engine.calls)}
        self.engine.dispatch = dispatch
        reuse = call("reuse", "probe", {})
        provider = QueueProvider(answer(reuse), answer(call("check", "probe", {})), answer(reuse),
                                 Reply("Finished.", {}, finish_reason="stop"))
        self.run_search(provider, 4)
        saved = json.loads((self.root / "agent/calls/003/tool-01.json").read_bytes())
        self.assertTrue(saved["replayed"])
        self.assertEqual(saved["result"]["observed"], 1)
        self.assertEqual(saved["result"]["state"]["pending_by_target"], {})
        self.assertEqual(request_state(provider.requests[-1])["remaining_physical_requests"], 1)
        for message in provider.requests[-1]["messages"]:
            if message["role"] == "tool":
                self.assertNotIn("state", json.loads(message["content"]))

    def test_single_bad_id_does_not_execute_partial_turn(self):
        provider = QueueProvider(answer(call("dup", "probe", {}), call("dup", "probe", {})),
                                 answer(call("valid", "probe", {})))
        summary = self.run_search(provider, 2)
        self.assertEqual((summary["protocol_errors"], len(self.engine.calls)), (1, 1))
        self.assertEqual(provider.requests[1]["messages"][-1]["role"], "user")
        self.assertIn("tool_call_id", provider.requests[1]["messages"][-1]["content"])

    def test_duplicate_id_is_idempotent_and_unknown_tool_is_bounded(self):
        repeated = call("reuse", "probe", {})
        provider = QueueProvider(answer(repeated), answer(repeated), answer(call("u", "missing", {})),
                                 answer(call("v", "missing", {})), answer(call("ok", "probe", {})))
        summary = self.run_search(provider, 10)
        self.assertEqual((summary["tool_errors"], summary["stop_reason"]), (2, "complete"))
        self.assertEqual(len(self.engine.calls), 2)
        self.assertTrue(json.loads((self.root / "agent/calls/002/tool-01.json").read_bytes())["replayed"])

    def test_bad_argument_gets_correct_tool_observation(self):
        invalid = call("bad", "probe", {})
        invalid["function"]["arguments"] = '{"x":1,"x":2}'
        provider = QueueProvider(answer(invalid), answer(call("good", "probe", {})))
        summary = self.run_search(provider, 2)
        error = provider.requests[1]["messages"][-1]
        self.assertEqual((error["role"], error["tool_call_id"]), ("tool", "bad"))
        self.assertIn("duplicate", error["content"])
        self.assertEqual(summary["tool_errors"], 1)

    def test_invalid_id_cannot_be_rebound_on_later_request(self):
        provider = QueueProvider(answer(call("attempt", "probe", {"bogus": 1})),
                                 answer(call("attempt", "probe", {})),
                                 answer(call("new", "probe", {})))
        summary = self.run_search(provider, 3)
        self.assertEqual((summary["tool_errors"], len(self.engine.calls)), (2, 1))
        self.assertIn("reused", provider.requests[-1]["messages"][-1]["content"])

    def test_cancelled_provider_attempt_records_usage_and_prior_observations(self):
        def cancel(_):
            raise KeyboardInterrupt()
        provider = QueueProvider(answer(call("first", "probe", {})), cancel)
        with self.assertRaises(KeyboardInterrupt):
            self.run_search(provider, 5)
        saved = json.loads((self.root / "agent/summary.json").read_bytes())
        self.assertEqual((saved["stop_reason"], saved["llm_calls"]), ("cancelled", 2))
        log = json.loads((self.root / "agent/messages.json").read_bytes())
        self.assertEqual(log[-1]["tool_call_id"], "first")

    def test_truncated_calls_never_dispatch_and_text_final_is_retained(self):
        partial = Reply(None, {}, finish_reason="length", tool_calls=[call("truncated", "probe", {})])
        final = Reply("All done.", {}, finish_reason="stop")
        provider = QueueProvider(partial, partial, final)
        summary = self.run_search(provider, 5)
        self.assertEqual(summary["stop_reason"], "model_finished")
        self.assertEqual((summary["protocol_errors"], self.engine.calls), (2, []))
        self.assertIn("Shorten", provider.requests[-1]["messages"][-1]["content"])
        saved = json.loads((self.root / "agent/messages.json").read_bytes())
        self.assertEqual(saved[-1], {"role": "assistant", "content": final.text})

    def test_provider_context_error_preserves_all_source_bytes(self):
        source = "λ" * 90000
        self.engine.context = {"source": source}
        provider = QueueProvider(ProviderError("rejected", http_status=400,
                                  response={"error": {"code": "context_length_exceeded"}}))
        result = self.run_search(provider, 7)
        self.assertEqual((result["llm_calls"], result["stop_reason"]), (1, "context_budget"))
        self.assertEqual(json.loads(provider.requests[0]["messages"][1]["content"])["source"], source)

    def test_multi_call_stops_additional_execution_after_budget(self):
        provider = QueueProvider(answer(*(call(str(n), "probe", {}) for n in range(3))))
        summary = self.run_search(provider, 1)
        self.assertEqual(summary["tool_calls"], 3)
        self.assertEqual(len(self.engine.calls), 2)
        saved = json.loads((self.root / "agent/messages.json").read_bytes())
        self.assertEqual([msg["tool_call_id"] for msg in saved[-3:]], ["0", "1", "2"])
        self.assertEqual(json.loads(saved[-1]["content"])["status"], "skipped")

    def test_expired_deadline_does_not_contact_model(self):
        self.engine.deadline = time.monotonic() - 1
        summary = self.run_search(QueueProvider(), 1)
        self.assertEqual((summary["stop_reason"], summary["llm_calls"]), ("wall_budget", 0))

    def test_transport_exposes_real_tool_envelope(self):
        provider = OpenRouter(self.cfg | {"timeout_seconds": 2})
        native = call("abcdef", "probe", {})
        response = MagicMock(status=200)
        response.read.return_value = json.dumps({"id": "request-id", "choices": [{
            "message": {"role": "assistant", "content": None, "tool_calls": [native]},
            "finish_reason": "tool_calls"}]}).encode()
        with patch("harness.runtime.openrouter.load_provider_key", return_value="fake"), patch.object(provider, "connect") as connect:
            connect.return_value.getresponse.return_value = response
            result = provider.complete({"model": MODEL, "tools": self.engine.tools})
        self.assertTrue(result.has_tool_calls)
        self.assertEqual(result.tool_calls, [native])
        self.assertEqual(result.finish_reason, "tool_calls")
