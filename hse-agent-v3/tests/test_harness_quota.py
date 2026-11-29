import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from email.utils import format_datetime

from harness.runtime.openrouter import ProviderError
from harness.runtime.requests import RequestPacing, retry_delay, rate_limit_delay
from harness.runtime.providers import HSE
from harness.agent import provider_failure, run_agent
from tests.test_harness_agent import Engine, FakeClock, QueueProvider, answer, call, request_state


class HseRequestPolicy(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.engine = Engine(self.root)
        self.clock = FakeClock()
        timer = patch("harness.agent.time", self.clock)
        timer.start()
        self.addCleanup(timer.stop)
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

    def test_two_rate_limits_back_off_and_recover_once(self):
        provider = QueueProvider(ProviderError("busy", http_status=429),
                                 ProviderError("busy", http_status=429, retry_after="malformed"),
                                 answer(call("only-once", "probe", {})))
        stats = run_agent(self.engine, max_calls=3, provider=provider, model_config=self.cfg)
        self.assertEqual((stats["llm_calls"], stats["retry_calls"], stats["recovered_requests"]), (3, 2, 1))
        self.assertEqual(len(self.engine.calls), 1)
        first, second = self.clock.waits
        self.assertTrue(4 <= first <= 8)
        self.assertTrue(8 <= second <= 16)
        self.assertAlmostEqual(stats["provider_wait_seconds"], first + second)
        self.assertEqual([request_state(r)["remaining_physical_requests"] for r in provider.requests], [3, 2, 1])

    def test_provider_deadline_shared_with_following_task(self):
        pacing = RequestPacing()
        error = ProviderError("busy", http_status=429, retry_after="90")
        stats = run_agent(self.engine, max_calls=4, provider=QueueProvider(error), pacing=pacing,
                          model_config={**self.cfg, "max_wall_seconds": 60})
        self.assertEqual((stats["stop_reason"], stats["llm_calls"], self.clock.waits), ("wall_budget", 1, []))
        meta = json.loads((self.root / "agent/calls/001/metadata.json").read_bytes())
        self.assertEqual(meta["retry_skipped"], "cooldown_exceeds_deadline")
        following = self.root / "next"
        following.mkdir()
        next_stats = run_agent(Engine(following), max_calls=1, provider=QueueProvider(answer(call("x", "probe", {}))),
                               pacing=pacing, model_config=self.cfg)
        self.assertEqual((next_stats["llm_calls"], self.clock.waits), (1, [90]))

    def test_retry_after_and_reset_hints(self):
        now = datetime(2026, 11, 29, tzinfo=timezone.utc)
        with patch("harness.runtime.requests.datetime") as clock:
            clock.now.return_value = now
            self.assertEqual(retry_delay(format_datetime(now.replace(minute=2), usegmt=True)), 120)
        self.assertEqual(retry_delay("75"), 75)
        for invalid in (None, "", "-5", "invalid", "inf", "NaN"):
            self.assertEqual(retry_delay(invalid), 0)
        with patch("harness.runtime.requests.time.time", return_value=now.timestamp()):
            reset = str(int(now.timestamp() + 150) * 1000)
            self.assertEqual(rate_limit_delay(0, reset), 150)
            self.assertLessEqual(rate_limit_delay(200, "invalid"), 60)

    def test_temporary_in_flight_budget_is_distinct_from_spent_credit(self):
        body = {"error": {"code": 402, "metadata": {"limit_source": "openrouter_in_flight_budget"}}}
        self.assertEqual(provider_failure(ProviderError("defer", http_status=402, retry_after="60", response=body)),
                         "rate_limit")
        self.assertEqual(provider_failure(ProviderError("spent", http_status=402, response=body)),
                         "insufficient_quota")
        self.assertEqual(provider_failure(ProviderError("upstream", http_status=200, response={"error":{"code":429}})),
                         "rate_limit")

    def test_denied_access_is_permanent(self):
        for status in (401, 403):
            stats = run_agent(self.engine, max_calls=3, provider=QueueProvider(ProviderError("denied", http_status=status)),
                              model_config=self.cfg)
            self.assertEqual((stats["llm_calls"], stats["retry_calls"], self.clock.waits), (1, 0, []))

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
