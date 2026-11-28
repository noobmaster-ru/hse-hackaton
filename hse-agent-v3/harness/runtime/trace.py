"""Local event journal with acknowledged Langfuse batch delivery."""
import base64
import hashlib
import http.client
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from .storage import StorageError

PRIVATE_FIELDS = {
    "authorization", "proxy-authorization", "api_key", "api-key", "x-api-key", "openrouter_api_key", "hse_team_api_key",
    "langfuse_public_key", "langfuse_secret_key", "password", "secret", "cookie", "set-cookie",
    "access_token", "refresh_token", "token", "client_secret",
}
TOKEN_PATTERN = re.compile(r"\b(?:sk-or-v1-|sk-lf-|pk-lf-)[A-Za-z0-9_-]{8,}")
QUERY_SECRET = re.compile(r"([?&](?:api[_-]?key|access_token|refresh_token|token|password|secret|key)=)[^&#\s]*", re.I)
URL_USERINFO = re.compile(r"(https?://)[^/@\s]+@", re.I)


_file_credentials = set()


def protect_file_credential(value):
    """Register a file-only credential for redaction without exporting it to child processes."""
    _file_credentials.add(value)


def environment_secrets():
    return tuple(_file_credentials) + tuple(value for name in ("OPENROUTER_API_KEY", "LANGFUSE_PUBLIC_KEY",
                                                               "LANGFUSE_SECRET_KEY", "HSE_TEAM_API_KEY")
                 if (value := os.environ.get(name)))


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="microseconds")


class DatasetID(str):
    """A directory or program label used as a map key, even when named 'token'."""


def sanitize(data, secrets):
    if isinstance(data, dict):
        return {key if isinstance(key, DatasetID) else str(key):
                "[redacted]" if not isinstance(key, DatasetID) and str(key).lower() in PRIVATE_FIELDS
                else sanitize(value, secrets) for key, value in data.items()}
    if isinstance(data, (tuple, list)):
        return [sanitize(value, secrets) for value in data]
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8")
        except UnicodeDecodeError:
            # Binary streams live in their original artifact files.
            return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if isinstance(data, Path):
        data = str(data)
    if isinstance(data, str):
        for value in secrets:
            data = data.replace(value, "[redacted]")
        data = TOKEN_PATTERN.sub("[redacted]", data)
        data = QUERY_SECRET.sub(r"\g<1>[redacted]", data)
        return URL_USERINFO.sub(r"\g<1>[redacted]@", data)
    return data


BATCH_BYTES = 2_800_000


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "backslashreplace")


def fragments(event):
    raw = wire(event)
    if len(raw) + 16 <= BATCH_BYTES:
        yield event
        return
    body = event["body"]
    step = (BATCH_BYTES - 2048) * 3 // 4
    total = (len(raw) + step - 1) // step
    for index in range(total):
        part = raw[index * step:(index + 1) * step]
        part_id = hashlib.sha256(f"{body['id']}/{index}".encode()).hexdigest()[:16] if index else body["id"]
        parent = body["id"] if index else body.get("parentObservationId")
        yield envelope("span-create", {
            "id": part_id, "traceId": body["traceId"], **({"parentObservationId": parent} if parent else {}),
            "name": f"{body['name']}.part.{index + 1}", "startTime": body["startTime"],
            "endTime": body["endTime"], "metadata": {"original_id": body["id"],
                "part": index + 1, "parts": total, "encoding": "base64-json-utf8"},
            "output": base64.b64encode(part).decode("ascii")}, event["timestamp"])


def envelope(kind, body, timestamp):
    return {"id": str(uuid.uuid4()), "type": kind, "timestamp": timestamp, "body": body}


class Trace:
    def __init__(self, run_id, workdir, config):
        self.run_id = run_id
        self.path = Path(workdir) / "events.jsonl"
        self.started = time.time()
        self.settings = {"enabled": False, "base_url": "http://127.0.0.1:3137", "timeout_seconds": 5,
                         **config.get("tracking", {}).get("langfuse", {})}
        self.secrets = environment_secrets()
        self.config = sanitize(config, self.secrets)
        self.confirmed = set()
        self.sequence = 0
        self._append({"name": "run.open", "input": self.config, "timestamp": utc(self.started)})

    def _append(self, event):
        self.sequence += 1
        row = sanitize({"run_id": self.run_id, "sequence": self.sequence, **event},
                       self.secrets + environment_secrets())
        try:
            with self.path.open("ab") as stream:
                stream.write(wire(row) + b"\n")
        except OSError as exc:
            raise StorageError(self.path, exc) from exc

    def event(self, name, inputs, outputs, *, started=None, kind="span", usage=None, parent_id=None):
        ended = time.time()
        event_id = uuid.uuid4().hex[:16]
        self._append({
            "id": event_id, "parent_observation_id": parent_id, "name": name, "kind": kind, "timestamp": utc(ended),
            "start": utc(ended if started is None else started), "end": utc(ended),
            "input": inputs, "output": outputs, "usage": usage,
        })
        return event_id

    def _events(self, status):
        stamp = utc(self.started)
        trace_body = sanitize({
            "id": self.run_id, "name": "pipeline-v3", "timestamp": stamp,
            "input": self.config, "output": {"status": status},
            "metadata": {"artifacts": str(self.path.parent)}, "public": False,
        }, self.secrets + environment_secrets())
        yield envelope("trace-create", trace_body, stamp)
        with self.path.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if "kind" not in row:
                    continue
                inputs = row["input"]
                context = inputs if isinstance(inputs, dict) else {}
                body = {
                    "id": row["id"], "traceId": self.run_id, "name": row["name"],
                    "startTime": row["start"], "endTime": row["end"],
                    "input": inputs, "output": row["output"],
                    "metadata": {k: context[k] for k in ("generator", "call_id", "attempt", "execution_id", "example_id") if k in context},
                }
                if row.get("parent_observation_id"):
                    body["parentObservationId"] = row["parent_observation_id"]
                is_generation = row["kind"] == "generation"
                if is_generation:
                    model_config = self.config.get("model", {})
                    model = model_config.get("model") if isinstance(model_config, dict) else model_config
                    if context.get("model", model):
                        body["model"] = context.get("model", model)
                    if row["usage"]:
                        fields = {"prompt_tokens": "input", "completion_tokens": "output", "total_tokens": "total"}
                        body["usageDetails"] = {fields[k]: v for k, v in row["usage"].items()
                                                if k in fields and type(v) is int}
                yield from fragments(envelope("generation-create" if is_generation else "span-create", body, row["end"]))

    def _deliver(self, status):
        base = self.settings["base_url"].rstrip("/")
        address = urlsplit(base)
        if (address.scheme != "http" or address.hostname not in ("127.0.0.1", "localhost", "::1")
                or address.path or address.username is not None or address.query or address.fragment):
            raise ValueError("expected a loopback Langfuse HTTP origin")
        public = os.environ.get("LANGFUSE_PUBLIC_KEY")
        secret = os.environ.get("LANGFUSE_SECRET_KEY")
        project = os.environ.get("LANGFUSE_PROJECT_ID")
        if not all((public, secret, project)):
            raise ValueError("Langfuse client credentials or project ID unavailable")
        token = base64.b64encode(f"{public}:{secret}".encode()).decode()
        conn = http.client.HTTPConnection(address.hostname, address.port, timeout=self.settings["timeout_seconds"])
        headers = {"Authorization": "Basic " + token, "Content-Type": "application/json"}
        sent = 0

        def send(batch):
            payload = wire({"batch": batch})
            conn.request("POST", "/api/public/ingestion", payload, headers)
            response = conn.getresponse()
            raw = response.read(1024 * 1024)
            if response.status not in (200, 207):
                raise ValueError(f"Langfuse ingestion returned HTTP {response.status}")
            reply = json.loads(raw)
            success = {item["id"] for item in reply["successes"] if 200 <= item["status"] < 300}
            self.confirmed.update(event["body"]["id"] for event in batch if event["id"] in success)
            if reply["errors"] or success != {item["id"] for item in batch}:
                raise ValueError("Langfuse did not acknowledge every event")

        try:
            batch, size = [], len(wire({"batch": []}))
            for event in self._events(status):
                n = len(wire(event)) + 1
                if batch and size + n > BATCH_BYTES:
                    send(batch)
                    sent += len(batch)
                    batch, size = [], len(wire({"batch": []}))
                batch.append(event)
                size += n
            if batch:
                send(batch)
                sent += len(batch)
        finally:
            conn.close()
        return {"status": "delivered", "url": f"{base}/project/{quote(project, safe='')}/traces/{quote(self.run_id, safe='')}",
                "acknowledged_events": sent}

    def finish(self, status):
        if not self.settings["enabled"]:
            result = {"status": "skipped", "url": None, "reason": "Langfuse export disabled"}
        else:
            try:
                result = self._deliver(status)
            except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
                result = {"status": "error", "url": None,
                          "error": sanitize(str(exc), self.secrets), "type": type(exc).__name__,
                          "acknowledged_events": len(self.confirmed),
                          "unconfirmed_ids": [e["body"]["id"] for e in self._events(status)
                                              if e["body"]["id"] not in self.confirmed],
                          "delivery_incomplete": True}
        result = sanitize(result, self.secrets + environment_secrets())
        self._append({"name": "trace.delivery", "timestamp": utc(time.time()), "output": result})
        return result
