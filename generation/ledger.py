"""Durable single-dispatch requests. SQLite reservations serialize competing workers."""
import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING

from .transport import MODEL, ModelError


class BudgetStop(RuntimeError):
    pass


class RequestUncertain(ModelError):
    pass


def dump(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(obj):
    return hashlib.sha256(dump(obj).encode("utf-8")).hexdigest()


def micros(usd):
    value = Decimal(str(usd))
    if not value.is_finite() or value < 0:
        raise ValueError("invalid cost")
    return int((value * 1_000_000).to_integral_value(rounding=ROUND_CEILING))


@dataclass(frozen=True)
class Limits:
    requests: int = 250
    tokens: int = 1_000_000
    usd: str = "5"
    output_tokens: int = 1024
    input_bytes: int = 65_536
    input_usd_per_million: str = "0.50"
    output_usd_per_million: str = "4.00"

    def __post_init__(self):
        if min(self.requests, self.tokens, self.output_tokens, self.input_bytes) < 1:
            raise ValueError("all count limits must be positive")
        for value in (self.usd, self.input_usd_per_million, self.output_usd_per_million):
            micros(value)


class Ledger:
    def __init__(self, path, limits=None, *, model=MODEL):
        self.limits = limits or Limits()
        self.model = model
        self._trace = ContextVar('ledger_trace', default={})
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, scope TEXT NOT NULL, body TEXT NOT NULL,
                state TEXT NOT NULL, reserve_tokens INTEGER NOT NULL, reserve_micro INTEGER NOT NULL,
                input_tokens INTEGER, output_tokens INTEGER, cost_micro INTEGER,
                response TEXT, provider TEXT, response_id TEXT, http_status INTEGER, error TEXT, usage_json TEXT,
                started TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished TEXT
            );
            CREATE TABLE IF NOT EXISTS trace_events (
                sequence INTEGER PRIMARY KEY,
                record TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS assessments (
                id TEXT PRIMARY KEY, record TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
        """)

    @contextmanager
    def trace_scope(self, **fields):
        token = self._trace.set({**self._trace.get(), **fields})
        try:
            yield
        finally:
            self._trace.reset(token)

    def event(self, event, status, *, started=None, **fields):
        context = self._trace.get()
        if "run_id" not in context:
            return
        record = {
            **context, **fields, "event": event, "status": status,
            "timestamp_unix": time.time(),
            "duration_ms": round((time.monotonic() - started) * 1000, 3)
            if started is not None else None,
        }
        with self.db:
            self.db.execute("INSERT INTO trace_events(record) VALUES(?)", (dump(record),))

    def export_trace(self, path):
        temp = path.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8") as output:
            for sequence, record in self.db.execute("SELECT sequence,record FROM trace_events ORDER BY sequence"):
                output.write(dump({"sequence": sequence, **json.loads(record)}) + "\n")
        temp.replace(path)

    def totals(self):
        stats = dict(self.db.execute("""
            SELECT COUNT(*) requests, COALESCE(SUM(input_tokens),0) known_input_tokens,
              COALESCE(SUM(output_tokens),0) known_output_tokens, COALESCE(SUM(cost_micro),0) known_cost_micro,
              COALESCE(SUM(COALESCE(input_tokens+output_tokens,reserve_tokens)),0) charged_or_reserved_tokens,
              COALESCE(SUM(COALESCE(cost_micro,reserve_micro)),0) charged_or_reserved_micro,
              COUNT(*)-COUNT(input_tokens+output_tokens) missing_usage,
              COUNT(*)-COUNT(cost_micro) missing_cost,
              COUNT(CASE WHEN state='failed' THEN 1 END) errors,
              COUNT(CASE WHEN state='pending' THEN 1 END) pending
            FROM requests""").fetchone())
        exact_cost = Decimal(0)
        for row in self.db.execute("SELECT usage_json FROM requests WHERE cost_micro IS NOT NULL"):
            exact_cost += Decimal(str(json.loads(row[0])["cost"]))
        stats["known_cost_usd"] = str(exact_cost)
        return stats

    def completion(self, transport, scope, messages):
        limits = self.limits
        price_in = Decimal(limits.input_usd_per_million)
        price_out = Decimal(limits.output_usd_per_million)
        body = {"model": self.model, "messages": messages, "temperature": 0, "max_tokens": limits.output_tokens,
                "reasoning": {"effort": "none"}, "provider": {"require_parameters": True,
                      "max_price": {"prompt": float(price_in), "completion": float(price_out), "request": 0}}}
        key = digest([transport.name, scope, body])
        # Qwen's byte-level tokenizer cannot emit more tokens than input bytes.
        # Reserve extra framing tokens for the text-only chat template.
        prompt_bytes = len(dump(messages).encode("utf-8"))
        prompt_bound = prompt_bytes + 512
        reserve_tokens = prompt_bound + limits.output_tokens
        reserve_micro = int((prompt_bound * price_in + limits.output_tokens * price_out)
                            .to_integral_value(rounding=ROUND_CEILING))
        started = time.monotonic()
        try:
            old = self._reserve(key, scope, body, prompt_bytes, reserve_tokens, reserve_micro)
        except BudgetStop as error:
            self.event("model_request", "budget_stop", started=started, request_id=key, reason=str(error))
            raise
        if old is not None:
            if old["state"] == "done":
                self.event("model_request", "cache_hit", started=started, request_id=key)
                return old["response"]
            self.event("model_request", "delivery_uncertain", started=started, request_id=key)
            raise RequestUncertain(old["error"] or "previous request is in flight or delivery is unknown")
        self.event("model_request", "reserved", request_id=key)
        return self._dispatch(transport, body, key, started)

    def _reserve(self, key, scope, body, prompt_bytes, reserve_tokens, reserve_micro):
        limits = self.limits
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.db.execute("SELECT state,response,error FROM requests WHERE id=?", (key,)).fetchone()
            if old is not None:
                return old
            totals = self.totals()
            if prompt_bytes > limits.input_bytes:
                raise BudgetStop("prompt byte limit")
            if totals["requests"] + 1 > limits.requests:
                raise BudgetStop("request limit")
            if totals["charged_or_reserved_tokens"] + reserve_tokens > limits.tokens:
                raise BudgetStop("token limit")
            if totals["charged_or_reserved_micro"] + reserve_micro > micros(limits.usd):
                raise BudgetStop("cost limit")
            self.db.execute("INSERT INTO requests(id,scope,body,state,reserve_tokens,reserve_micro) "
                            "VALUES(?,?,?,'pending',?,?)", (key, scope, dump(body), reserve_tokens, reserve_micro))
        return None

    def _dispatch(self, transport, body, key, started):
        try:
            reply = transport(body)
            counts = [reply.usage.get(k) for k in ("prompt_tokens", "completion_tokens")]
            if not all(type(n) is int and n >= 0 for n in counts):
                counts = [None, None]
            try:
                cost = micros(reply.usage["cost"])
            except (KeyError, InvalidOperation, TypeError, ValueError):
                cost = None
            with self.db:
                self.db.execute("UPDATE requests SET state='done',response=?,provider=?,response_id=?,http_status=?,"
                                "input_tokens=?,output_tokens=?,cost_micro=?,usage_json=?,finished=CURRENT_TIMESTAMP WHERE id=?",
                                (reply.text, reply.provider, reply.response_id, reply.status, *counts, cost,
                                 dump(reply.usage), key))
        except Exception as error:
            reason = str(error) if isinstance(error, ModelError) else type(error).__name__
            with self.db:
                self.db.execute("UPDATE requests SET state='failed',error=?,finished=CURRENT_TIMESTAMP WHERE id=?",
                                (reason, key))
            self.event("model_request", "failed", started=started, request_id=key,
                       error_type=type(error).__name__)
            raise RequestUncertain(reason) from None
        self.event("model_request", "completed", started=started, request_id=key,
                   provider_response_id=reply.response_id, input_tokens=counts[0],
                   output_tokens=counts[1], cost_micro_usd=cost)
        return reply.text

    def has_requests(self, scope):
        return self.db.execute("SELECT 1 FROM requests WHERE scope=? LIMIT 1", (scope,)).fetchone() is not None

    def assessments(self, scope):
        records = self.db.execute(
            "SELECT record FROM assessments WHERE json_extract(record,'$.scope')=?", (scope,),
        )
        for (record,) in records:
            yield json.loads(record)

    def saved(self, key):
        row = self.db.execute("SELECT record FROM assessments WHERE id=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, key, record):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO assessments(id,record) VALUES(?,?)", (key, dump(record)))
        return self.saved(key)
