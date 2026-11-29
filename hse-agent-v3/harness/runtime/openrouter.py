"""Chat Completions protocol, with a TLS tunnel adapter for OpenRouter."""

import http.client
import json
import os
from pathlib import Path
import socket
import ssl
from dataclasses import dataclass

from .trace import environment_secrets, sanitize

MODEL = "qwen/qwen3-coder-next"
KEY_ENV = "OPENROUTER_API_KEY"
KEY_PATH = Path("/etc/codehacker/openrouter.key")
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class ProviderError(Exception):
    """The transport or provider did not deliver a complete chat response."""

    def __init__(self, message, *, http_status=None, retry_after=None, response=None, request_id=None, rate_limit_reset_ms=None):
        super().__init__(message)
        self.http_status = http_status
        self.retry_after = retry_after
        self.rate_limit_reset_ms = rate_limit_reset_ms
        self.response = response
        self.request_id = request_id


@dataclass(frozen=True)
class Reply:
    text: str | None
    usage: dict
    request_id: str | None = None
    finish_reason: str | None = "stop"
    has_tool_calls: bool = False
    envelope: dict | None = None
    http_status: int = 200
    retry_after: str | None = None
    tool_calls: list | None = None


class TunnelConnection(http.client.HTTPSConnection):
    """Connect to the loopback forward while authenticating openrouter.ai."""

    def connect(self):
        raw = socket.create_connection(("127.0.0.1", 18443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def load_provider_key():
    key = os.environ.get(KEY_ENV)
    if not key:
        try:
            key = KEY_PATH.read_bytes().strip().decode("ascii")
        except (OSError, UnicodeDecodeError):
            raise ProviderError(f"OpenRouter credential unavailable in {KEY_ENV} or {KEY_PATH}") from None
    if not key or any(not 33 <= ord(char) <= 126 for char in key):
        raise ProviderError("Expected a single OpenRouter bearer token")
    os.environ[KEY_ENV] = key
    return key


class ChatCompletions:
    def __init__(self, settings):
        self.timeout = settings["timeout_seconds"]
        if settings.get("model", self.model) != self.model or settings.get("provider", self.provider) != self.provider:
            raise ValueError(f"Expected {self.name} model {self.model}")

    @staticmethod
    def request_options():
        return {}

    def connect(self):
        return http.client.HTTPSConnection(self.host, timeout=self.timeout, context=ssl.create_default_context())

    def complete(self, request):
        if request.get("model", self.model) != self.model or any(key in request for key in ("models", "route")):
            raise ValueError(f"Expected a single {self.name} model {self.model}")
        options = self.request_options()
        if "provider" in request and ("provider" not in options or request["provider"] != options["provider"]):
            raise ValueError(f"Unexpected provider options for {self.name}")
        request = {**request, **options, "model": self.model}
        key = self.load_key()
        connection = self.connect()
        try:
            payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
            connection.request(
                "POST", self.path,
                body=payload,
                headers={"Host": self.host, "Authorization": "Bearer " + key, "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            request_id = response.getheader("X-Request-ID")
            retry_after = response.getheader("Retry-After")
            body = response.read(MAX_RESPONSE_BYTES + 1)
            error_meta = {"http_status": response.status, "request_id": request_id, "retry_after": retry_after}
            if response.status == 429 and self.provider == "openrouter":
                error_meta["rate_limit_reset_ms"] = response.getheader("X-RateLimit-Reset")
            if len(body) > MAX_RESPONSE_BYTES:
                raise ProviderError(f"{self.name} response exceeded the transport limit",
                                    response={"truncated": True, "prefix": sanitize(body[:MAX_RESPONSE_BYTES],
                                                                                   environment_secrets())}, **error_meta)
            if response.status != 200:
                try:
                    diagnostic = json.loads(body)
                except (ValueError, UnicodeDecodeError):
                    diagnostic = body
                raise ProviderError(f"{self.name} returned HTTP {response.status}",
                                    response=sanitize(diagnostic, environment_secrets()), **error_meta)
        except (OSError, http.client.HTTPException) as exc:
            raise ProviderError(f"{self.name} connection failed ({type(exc).__name__})") from None
        finally:
            connection.close()

        try:
            envelope = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise ProviderError(f"Malformed {self.name} response JSON", response=sanitize(body, environment_secrets()), **error_meta) from None
        safe_envelope = sanitize(envelope, environment_secrets())
        try:
            if envelope.get("error"):
                raise ProviderError(f"{self.name} returned an error envelope", **error_meta,
                                    response=safe_envelope)
            choice, = envelope["choices"]
            reason = choice["finish_reason"]
            message = choice["message"]
            text = message.get("content")
            if text is not None and not isinstance(text, str):
                raise ProviderError(f"Malformed {self.name} text content", **error_meta,
                                    response=safe_envelope)
            usage = envelope.get("usage") or {}
            counts = {k: v for k, v in usage.items() if k in
                      ("prompt_tokens", "completion_tokens", "total_tokens") and type(v) is int}
            request_id = envelope.get("id") or request_id
            calls = message.get("tool_calls")
            if calls is not None and not isinstance(calls, list):
                raise ProviderError(f"Malformed {self.name} tool_calls array", response=safe_envelope, **error_meta)
            return Reply(text, counts, request_id if isinstance(request_id, str) else None,
                         reason, bool(calls), safe_envelope, response.status, retry_after, calls)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError(f"Malformed {self.name} completion envelope", **error_meta,
                                response=safe_envelope) from None


class OpenRouter(ChatCompletions):
    provider = "openrouter"
    model = MODEL
    name = "OpenRouter"
    host = "openrouter.ai"
    path = "/api/v1/chat/completions"

    @staticmethod
    def request_options():
        return {"provider": {"require_parameters": True}}

    @staticmethod
    def load_key():
        return load_provider_key()

    def connect(self):
        return TunnelConnection(self.host, timeout=self.timeout, context=ssl.create_default_context())
