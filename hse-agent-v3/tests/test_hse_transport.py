import json
import os
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import patch

from harness.runtime.artifacts import Artifacts
from harness.runtime.openrouter import ProviderError
from harness.runtime.providers import HSE, LLM_PROFILES, select_transport
from harness.runtime.config import ROOT, configuration
from harness.runtime.trace import Trace
from tests.fixtures.transport import smoke


class HseTransport(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "hse.key"
        self.path.write_bytes(b"test-team-credential\n")
        self.path.chmod(0o600)
        self.patch = patch.object(HSE, "key_path", self.path)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.cfg = configuration(ROOT / "tests/fixtures/fast.json", harness=True, llm="hse-coder-next")
        self.cfg["model"]["retry_limit"] = 0
        self.provider = select_transport(self.cfg["model"])

    def test_explicit_profiles_and_no_crossed_routes(self):
        self.assertEqual((self.cfg["model"]["provider"], self.cfg["model"]["model"]), LLM_PROFILES["hse-coder-next"])
        default = configuration(ROOT / "config.json", harness=True)
        self.assertEqual((default["model"]["provider"], default["model"]["model"]), LLM_PROFILES["openrouter-coder-next"])
        with self.assertRaises(ValueError):
            select_transport({**self.cfg["model"], "provider": "openrouter"})
        with self.assertRaises(ValueError):
            configuration(ROOT / "config.json", llm="hse-coder-next")
        # Reopening HSE artifacts is supported in harness mode, without requiring the CLI override.
        snapshot = self.root / "config.json"
        snapshot.write_text(json.dumps(self.cfg))
        self.assertEqual(configuration(snapshot, harness=True), self.cfg)
        with self.assertRaises(ValueError):
            configuration(snapshot)

    def test_direct_tls_despite_proxy_variables(self):
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://proxy.invalid:1", "ALL_PROXY": "http://proxy.invalid:1"}):
            conn = self.provider.connect()
        self.assertEqual((conn.host, conn.port), ("hack-contest.hse-hack-club.ru", 443))
        self.assertIsNone(conn._tunnel_host)
        self.assertTrue(conn._context.check_hostname)
        self.assertEqual(conn._context.verify_mode, ssl.CERT_REQUIRED)
        conn.close()

    def test_native_tool_exchange_with_dedicated_bearer(self):
        requests = []
        def post(method, path, *, body, headers):
            self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
            self.assertEqual(headers["Host"], self.provider.host)
            self.assertEqual(headers["Authorization"], "Bearer test-team-credential")
            req = json.loads(body)
            self.assertEqual(req["model"], HSE.model)
            self.assertNotIn("provider", req)
            self.assertNotIn("route", req)
            self.assertNotIn("test-team-credential", body.decode())
            requests.append(req)

        def read_body(limit):
            if len(requests) == 1:
                name, arguments = "observe_pair", {}
            else:
                last = requests[-1]["messages"][-1]
                self.assertEqual((last["tool_call_id"], last["role"]), ("call-1", "tool"))
                seen = json.loads(last["content"])
                name, arguments = "submit_sum", {"ticket": seen["ticket"], "value": seen["a"] + seen["b"]}
            call = {"type": "function", "id": f"call-{len(requests)}",
                    "function": {"name": name, "arguments": json.dumps(arguments)}}
            return json.dumps({"choices": [{"message": {"tool_calls": [call], "content": None},
                                             "finish_reason": "tool_calls"}]}).encode()

        artifacts = self.root / "artifacts"
        artifacts.mkdir()
        trace = Trace("synthetic-hse", artifacts, self.cfg)
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "unrelated-credential"}), \
                patch.object(self.provider, "connect") as connect:
            conn = connect.return_value
            conn.request.side_effect = post
            response = conn.getresponse.return_value
            response.status = 200
            response.getheader.return_value = None
            response.read.side_effect = read_body
            outcome = smoke(Artifacts(artifacts), trace, self.cfg, self.provider)
        self.assertEqual(outcome["status"], "verified")
        self.assertEqual(outcome["agent"]["llm_calls"], 2)
        self.assertEqual((outcome["agent"]["provider"], outcome["agent"]["model"]), ("HSE", HSE.model))
        for p in artifacts.rglob("*"):
            if p.is_file():
                self.assertNotIn(b"test-team-credential", p.read_bytes())
                self.assertNotIn(b"unrelated-credential", p.read_bytes())

    def test_missing_or_unsafe_key_never_uses_shared_credentials(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "wrong", "HSE_TEAM_API_KEY": "not-file"}), \
                patch.object(self.provider, "connect") as connect:
            self.path.chmod(0o644)
            with self.assertRaisesRegex(ProviderError, "owner-only"):
                self.provider.complete({})
            self.path.chmod(0o600)
            self.path.write_bytes(b"bad token")
            with self.assertRaises(ProviderError):
                self.provider.complete({})
            self.path.unlink()
            with self.assertRaisesRegex(ProviderError, "unavailable"):
                self.provider.complete({})
            connect.assert_not_called()

    def test_error_body_redacted(self):
        with patch.object(self.provider, "connect") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 400
            response.getheader.return_value = None
            response.read.return_value = b'{"error":"backend echoed test-team-credential"}'
            with self.assertRaises(ProviderError) as result:
                self.provider.complete({"model": HSE.model, "messages": []})
            self.assertEqual(result.exception.response, {"error": "backend echoed [redacted]"})
            self.assertEqual(result.exception.http_status, 400)
            self.assertEqual(connect.call_count, 1)
