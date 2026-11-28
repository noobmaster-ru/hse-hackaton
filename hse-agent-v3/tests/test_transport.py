import json
import os
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from harness.runtime.openrouter import MODEL, OpenRouter, ProviderError
from harness.runtime.trace import Trace
from harness.runtime.artifacts import Artifacts


class Transport(unittest.TestCase):
    def test_route(self):
        provider = OpenRouter({"timeout_seconds": 1})
        response = MagicMock(status=200)
        response.read.return_value = json.dumps({"id": "receipt", "choices": [
            {"finish_reason": "stop", "message": {"content": "{}"}}], "usage": {"prompt_tokens": 5}}).encode()
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-private-marker"}), \
                patch("socket.create_connection") as sock, patch.object(ssl.SSLContext, "wrap_socket") as tls:
            conn = provider.connect()
            self.assertTrue(conn._context.check_hostname)
            self.assertEqual(conn._context.verify_mode, ssl.CERT_REQUIRED)
            conn.connect()
            sock.assert_called_once_with(("127.0.0.1", 18443), 1)
            tls.assert_called_once_with(sock.return_value, server_hostname="openrouter.ai")
            with patch.object(provider, "connect") as connect:
                c = connect.return_value
                c.getresponse.return_value = response
                reply = provider.complete({"messages": []})
                call = c.request.call_args
                self.assertEqual(call.args, ("POST", "/api/v1/chat/completions"))
                self.assertEqual(call.kwargs["headers"]["Host"], "openrouter.ai")
                self.assertEqual(json.loads(call.kwargs["body"]),
                                 {"messages": [], "model": MODEL, "provider": {"require_parameters": True}})
                self.assertEqual((reply.request_id, reply.usage), ("receipt", {"prompt_tokens": 5}))
                c.request.side_effect = OSError("offline")
                with self.assertRaises(ProviderError):
                    provider.complete({})
                self.assertEqual(c.request.call_count, 2)

    def test_model_rejected(self):
        for extra in ({"model": "other"}, {"provider": "hse"}):
            with self.assertRaises(ValueError):
                OpenRouter({"timeout_seconds": 1, **extra})

    def test_local_trace_delivery(self):
        for mode in ("off", "partial", "timeout", "success"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                    "OPENROUTER_API_KEY": "private-marker", "LANGFUSE_PUBLIC_KEY": "pk",
                    "LANGFUSE_SECRET_KEY": "secret-marker", "LANGFUSE_PROJECT_ID": "project"}):
                cfg = {"tracking": {"langfuse": {"enabled": mode != "off"}}}
                t = Trace("run", tmp, cfg)
                values = {"secret": "private-marker", "url": "https://example.org/?token=query-marker",
                          "Authorization": "Bearer header-marker"}
                t.event("test", values, "secret-marker")
                Artifacts(Path(tmp)).json("request.json", values)
                with patch("http.client.HTTPConnection") as http:
                    conn = http.return_value
                    response = conn.getresponse.return_value
                    response.status = 207
                    def body(cap):
                        events = json.loads(conn.request.call_args.args[2])["batch"]
                        if mode == "partial":
                            events = events[:1]
                        return json.dumps({"successes": [{"id": e["id"], "status": 201} for e in events],
                                           "errors": []}).encode()
                    response.read.side_effect = body
                    if mode == "timeout":
                        conn.request.side_effect = TimeoutError()
                    result = t.finish("verified")
                self.assertEqual(result["status"], {"partial": "error", "timeout": "error",
                                                    "success": "delivered", "off": "skipped"}[mode])
                if mode == "partial":
                    self.assertEqual((result["acknowledged_events"], len(result["unconfirmed_ids"])), (1, 1))
                for p in Path(tmp).iterdir():
                    self.assertNotIn(b"-marker", p.read_bytes())
