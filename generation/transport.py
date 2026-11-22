"""Text-only Qwen adapter; all compiler/executor operations belong to the caller."""
import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


MODEL = "qwen/qwen3.6-27b"


class ModelError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Reply:
    text: str
    usage: dict
    provider: str
    response_id: str
    status: int


class OpenRouter:
    name = "OpenRouter"

    def __init__(self, credential_file=None):
        self.base_url = os.environ["LLM_BASE_URL"].rstrip("/")
        endpoint = urlsplit(self.base_url)
        if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment):
            raise ValueError("expected an HTTPS model API base URL")
        self.name = self.base_url
        if credential_file is None:
            credential_file = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "llm-api-key"
        self.credential_file = Path(credential_file)

    def __call__(self, body):
        key = self.credential_file.read_text(encoding="utf-8").strip()
        if not key or any(ch.isspace() for ch in key):
            raise ModelError("invalid credential format")
        request = Request(self.base_url + "/chat/completions", data=json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            with build_opener(NoRedirect()).open(request, timeout=120) as response:
                payload = response.read(2_000_001)
                status = response.status
        except HTTPError as error:
            # Provider bodies can echo request parameters. Keep only the status.
            raise ModelError(f"OpenRouter HTTP {error.code}") from None
        except OSError as error:
            raise ModelError(f"OpenRouter transport {type(error).__name__}") from None
        if len(payload) > 2_000_000:
            raise ModelError("OpenRouter response exceeded the byte limit")
        try:
            data = json.loads(payload)
            choice = data["choices"][0]
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise ValueError
            return Reply(content, data.get("usage") or {}, str(data.get("provider", "")),
                         str(data.get("id", "")), status)
        except (KeyError, TypeError, IndexError, ValueError):
            raise ModelError("invalid OpenRouter completion envelope") from None


class Scripted:
    """Fixture transport. Each fresh request consumes one pre-defined JSON reply."""
    name = "scripted"

    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = 0

    def __call__(self, body):
        self.calls += 1
        try:
            item = next(self.replies)
        except StopIteration:
            raise ModelError("fixture replies exhausted") from None
        text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return Reply(text, {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0},
                     "fixture", str(self.calls), 200)
