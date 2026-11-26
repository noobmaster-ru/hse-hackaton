"""OpenRouter chat completions over the work server's authenticated TLS tunnel."""

import http.client
import json
import os
import socket
import ssl
from dataclasses import dataclass


class ProviderError(Exception):
    """The transport or provider did not deliver a complete chat response."""


class ResponseError(Exception):
    """The model response did not satisfy the role's contract."""


@dataclass(frozen=True)
class Reply:
    text: str | None
    usage: dict
    request_id: str | None = None
    finish_reason: str | None = "stop"
    has_tool_calls: bool = False


class TunnelConnection(http.client.HTTPSConnection):
    """Connect to the loopback forward while authenticating openrouter.ai."""

    def connect(self):
        raw = socket.create_connection(("127.0.0.1", 18443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


class OpenRouter:
    def __init__(self, settings):
        self.timeout = settings["timeout_seconds"]

    def complete(self, request):
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise ProviderError("OPENROUTER_API_KEY is missing from the calling process")
        connection = TunnelConnection(
            "openrouter.ai", timeout=self.timeout, context=ssl.create_default_context()
        )
        try:
            payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
            connection.request(
                "POST", "/api/v1/chat/completions",
                body=payload,
                headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status != 200:
                detail = response.read(65536).lower()
                context = " (context limit)" if b"context" in detail or response.status == 413 else ""
                raise ProviderError(f"OpenRouter returned HTTP {response.status}{context}, "
                                    f"request_bytes={len(payload)}, max_tokens={request.get('max_tokens')}")
            max_bytes = 4 * 1024 * 1024
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise ProviderError("OpenRouter response exceeded the transport limit")
        except (OSError, http.client.HTTPException) as exc:
            raise ProviderError(f"OpenRouter connection failed ({type(exc).__name__})") from None
        finally:
            connection.close()

        try:
            envelope = json.loads(body)
            if envelope.get("error"):
                raise ProviderError("OpenRouter returned an error envelope")
            choice, = envelope["choices"]
            reason = choice["finish_reason"]
            message = choice["message"]
            text = message.get("content")
            if text is not None and not isinstance(text, str):
                raise ProviderError("Malformed OpenRouter text content")
            usage = envelope.get("usage") or {}
            counts = {k: v for k, v in usage.items() if k in
                      ("prompt_tokens", "completion_tokens", "total_tokens") and type(v) is int}
            request_id = envelope.get("id")
            return Reply(text, counts, request_id if isinstance(request_id, str) else None,
                         reason, bool(message.get("tool_calls")))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError("Malformed OpenRouter completion envelope") from None
