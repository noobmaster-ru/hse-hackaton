import json
from pathlib import Path
import tempfile
import unittest

from harness.runtime.openrouter import ProviderError
from harness.runtime.providers import HSE
from harness.agent import run_agent
from tests.test_harness_agent import Engine, QueueProvider, answer, call, request_state


class HseRequestPolicy(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.engine = Engine(self.root)
        self.cfg = {"provider": "hse", "model": HSE.model, "retry_limit": 2,
                    "request_interval_seconds": 0, "max_tokens": 4096}

    def test_quota_exhaustion_stops_on_its_first_explicit_reply(self):
        for key in ("type", "code"):
            with self.subTest(key=key):
                error = ProviderError("HSE HTTP 429", http_status=429, retry_after="60",
                                      response={"error": {key: "insufficient_quota"}})
                provider = QueueProvider(error)
                summary = run_agent(self.engine, max_calls=6, provider=provider, model_config=self.cfg)
                self.assertEqual((summary["llm_calls"], summary["stop_reason"]), (1, "insufficient_quota"))
                self.assertEqual(summary["provider_failure_counts"], {"insufficient_quota": 1})
                self.assertEqual(summary["last_provider_error"]["retry_after"], "60")
                meta = json.loads((self.root / "agent/calls/001/metadata.json").read_bytes())
                self.assertEqual(meta["failure_kind"], "insufficient_quota")
                self.assertFalse((self.root / "agent/calls/002").exists())

    def test_rate_limit_and_transport_have_distinct_terminal_reasons(self):
        for exc, name in ((ProviderError("no body", http_status=429), "rate_limit"),
                          (ProviderError("offline"), "transport_error"),
                          (ProviderError("HTTP timeout", http_status=408), "request_timeout"),
                          (ProviderError("service", http_status=503), "service_error")):
            with self.subTest(name=name):
                provider = QueueProvider(exc, exc)
                summary = run_agent(self.engine, max_calls=5, provider=provider,
                                    model_config={**self.cfg, "retry_limit": 1})
                self.assertEqual((summary["llm_calls"], summary["stop_reason"]), (2, name))
                self.assertEqual(summary["provider_failure_counts"], {name: 2})
                self.assertEqual([request_state(r)["remaining_physical_requests"] for r in provider.requests], [5, 4])
                self.assertEqual([r["tools"] for r in provider.requests], [self.engine.tools] * 2)

    def test_configured_response_budget_applies_to_every_turn(self):
        provider = QueueProvider(answer(call("first", "probe", {})), answer(call("second", "probe", {})))
        summary = run_agent(self.engine, max_calls=2, provider=provider, model_config=self.cfg)
        self.assertEqual(summary["stop_reason"], "complete")
        self.assertEqual([r["tool_choice"] for r in provider.requests], ["auto", "auto"])
        self.assertEqual([r["max_tokens"] for r in provider.requests], [4096, 4096])

    def test_unadvertised_tool_is_not_executed(self):
        provider = QueueProvider(answer(call("invented", "invented_tool", {})))
        summary = run_agent(self.engine, max_calls=1, provider=provider, model_config=self.cfg)
        self.assertEqual(summary["tool_errors"], 1)
        self.assertEqual(self.engine.calls, [])

    def test_openrouter_quota_stops_without_retry(self):
        from harness.runtime.openrouter import MODEL
        provider = QueueProvider(ProviderError("quota", http_status=429, response={"error":{"code":"insufficient_quota"}}))
        summary = run_agent(self.engine, max_calls=5, provider=provider, model_config={
            **self.cfg, "provider": "openrouter", "model": MODEL})
        self.assertEqual((summary["llm_calls"], summary["stop_reason"]), (1, "insufficient_quota"))
