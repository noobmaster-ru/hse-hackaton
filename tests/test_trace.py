import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from v2.trace import Trace


class TestTrace(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.config = {"tracing": {"enabled": True, "base_url": "http://127.0.0.1:3137", "timeout_seconds": 2}}
        self.creds = patch.dict(os.environ, {
            "LANGFUSE_PUBLIC_KEY": "pk-lf-test-key-fake", "LANGFUSE_SECRET_KEY": "sk-lf-test-key-fake",
            "LANGFUSE_PROJECT_ID": "countertests", "OPENROUTER_API_KEY": "example-provider-secret",
        })
        self.creds.start()
        self.addCleanup(self.creds.stop)

    def server(self, partial=False):
        records = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                events = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["batch"]
                records.extend(events)
                self.send_response(207)
                self.end_headers()
                success = [] if partial else [{"id": e["id"], "status": 201} for e in events]
                self.wfile.write(json.dumps({"successes": success, "errors": []}).encode())

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.config["tracing"]["base_url"] = f"http://127.0.0.1:{server.server_port}"
        worker = threading.Thread(target=server.handle_request, daemon=True)
        worker.start()
        return records

    def test_delivered_run_and_generation(self):
        records = self.server()
        trace = Trace("a" * 32, self.path, self.config)
        trace.event("generator", {"model": "qwen/qwen3.6-27b", "role": "generator",
                                "iteration": 0}, {"stdin": " 7\n", "auth": "example-provider-secret"},
                    kind="generation", usage={"prompt_tokens": 10})
        result = trace.finish("semantic_unknown")
        self.assertEqual(result["status"], "delivered")
        self.assertTrue(result["url"].endswith("/project/countertests/traces/" + trace.run_id))
        self.assertEqual([r["type"] for r in records], ["trace-create", "generation-create"])
        self.assertEqual(records[1]["body"]["usageDetails"], {"input": 10})
        self.assertEqual(records[1]["body"]["output"]["stdin"], " 7\n")
        self.assertNotIn("example-provider-secret", (self.path / "events.jsonl").read_text())
        self.assertNotIn("example-provider-secret", json.dumps(records))

    def test_delivery_failure_keeps_local_evidence(self):
        self.server(partial=True)
        trace = Trace("b" * 32, self.path, self.config)
        trace.event("select", {}, {"priority": 1})
        result = trace.finish("semantic_unknown")
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["url"])
        rows = [json.loads(line) for line in (self.path / "events.jsonl").read_text().splitlines()]
        self.assertEqual(rows[-2]["output"]["priority"], 1)
        self.assertEqual(rows[-1]["output"], result)

    def test_large_event_reconstructs_sanitized_envelope(self):
        import base64
        from v2.trace import wire
        trace = Trace("f" * 32, self.path, self.config)
        payload = ("строка\\" + chr(10) + "🌳") * 8000 + "example-provider-secret"
        trace.event("judge.judge", {"request": payload}, {"selected_candidate_id": "c0003"}, kind="generation")
        with patch("v2.trace.BATCH_BYTES", 12000):
            _, *parts = trace._events("semantic_unknown")
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(wire({"batch": [p]})) <= 12000 for p in parts))
        self.assertEqual([p["body"]["metadata"]["part"] for p in parts], list(range(1, len(parts)+1)))
        original = json.loads(b"".join(base64.b64decode(p["body"]["output"]) for p in parts))
        self.assertEqual(original["body"]["input"]["request"], payload.replace("example-provider-secret", "[redacted]"))
        for p in parts:
            self.assertEqual(p["body"]["metadata"]["original_id"], original["body"]["id"])
            self.assertEqual(p["body"]["traceId"], trace.run_id)

    def test_disabled(self):
        self.config["tracing"]["enabled"] = False
        trace = Trace("c" * 32, self.path, self.config)
        self.assertEqual(trace.finish("no_candidate")["status"], "skipped")

    def test_missing_credentials(self):
        del os.environ["LANGFUSE_SECRET_KEY"]
        trace = Trace("d" * 32, self.path, self.config)
        self.assertIn("credentials", trace.finish("input_rejected")["error"])
