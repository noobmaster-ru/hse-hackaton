"""Chat Completions transports for the work server."""

import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import stat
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


def load_provider_key(provider):
    adapter = TRANSPORTS[provider]
    path = adapter.key_path
    try:
        with path.open("rb") as stream:
            if provider == "hse":
                mode = os.fstat(stream.fileno()).st_mode
                if not stat.S_ISREG(mode) or mode & 0o077:
                    raise ValueError(f"Expected an owner-only key file at {path} (mode 0600)")
            key = stream.read().strip()
    except FileNotFoundError:
        if provider == "openrouter":
            # Preserve the existing process-credential option for local runs.
            return
        raise ValueError(f"Missing team key file: {path}") from None
    if not key and provider == "openrouter":
        return
    if not key or any(byte < 33 or byte > 126 for byte in key):
        raise ValueError(f"Expected a single bearer token in {path}")
    os.environ[adapter.key_env] = key.decode("ascii")


class ChatCompletions:
    def __init__(self, settings):
        self.timeout = settings["timeout_seconds"]

    @staticmethod
    def request_options(model):
        return {}

    def connect(self):
        return http.client.HTTPSConnection(self.host, timeout=self.timeout, context=ssl.create_default_context())

    def complete(self, request):
        key = os.environ.get(self.key_env)
        if not key:
            raise ProviderError(f"Missing {self.name} credential: {self.key_path}")
        connection = self.connect()
        try:
            payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
            connection.request(
                "POST", self.path,
                body=payload,
                headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status != 200:
                detail = response.read(65536).lower()
                context = " (context limit)" if b"context" in detail or response.status == 413 else ""
                raise ProviderError(f"{self.name} returned HTTP {response.status}{context}, "
                                    f"request_bytes={len(payload)}, max_tokens={request.get('max_tokens')}")
            max_bytes = 4 * 1024 * 1024
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise ProviderError(f"{self.name} response exceeded the transport limit")
        except (OSError, http.client.HTTPException) as exc:
            raise ProviderError(f"{self.name} connection failed ({type(exc).__name__})") from None
        finally:
            connection.close()

        try:
            envelope = json.loads(body)
            if envelope.get("error"):
                raise ProviderError(f"{self.name} returned an error envelope")
            choice, = envelope["choices"]
            reason = choice["finish_reason"]
            message = choice["message"]
            text = message.get("content")
            if text is not None and not isinstance(text, str):
                raise ProviderError(f"Malformed {self.name} text content")
            usage = envelope.get("usage") or {}
            counts = {k: v for k, v in usage.items() if k in
                      ("prompt_tokens", "completion_tokens", "total_tokens") and type(v) is int}
            request_id = envelope.get("id")
            return Reply(text, counts, request_id if isinstance(request_id, str) else None,
                         reason, bool(message.get("tool_calls")))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError(f"Malformed {self.name} completion envelope") from None


class OpenRouter(ChatCompletions):
    name = "OpenRouter"
    host = "openrouter.ai"
    path = "/api/v1/chat/completions"
    key_path = Path("/etc/codehacker/openrouter.key")
    key_env = "OPENROUTER_API_KEY"

    @staticmethod
    def request_options(model):
        options = {"provider": {"require_parameters": True}}
        if model == "qwen/qwen3.6-27b":
            options["reasoning"] = {"enabled": False}
        return options

    def connect(self):
        return TunnelConnection(self.host, timeout=self.timeout, context=ssl.create_default_context())


class HSE(ChatCompletions):
    name = "HSE"
    host = "hack-contest.hse-hack-club.ru"
    path = "/v1/chat/completions"
    key_path = Path("/etc/codehacker/hse-team.key")
    key_env = "HSE_TEAM_API_KEY"


TRANSPORTS = {"openrouter": OpenRouter, "hse": HSE}
