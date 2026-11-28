"""Statement-based input domains, deterministic generation and output interpretation."""
from dataclasses import dataclass, field
from functools import lru_cache
from random import Random
import re
from typing import Callable


def require(condition, message):
    if not condition:
        raise ValueError(message)


def rows(raw):
    require(isinstance(raw, bytes) and len(raw) <= 10_000_000, "input exceeds byte limit")
    # All ten statements specify ASCII input grammars. Keep row boundaries.
    require(raw.isascii(), "expected ASCII")
    return raw.rstrip(b" \t\r\n").split(b"\n")


def integer(token):
    require(re.fullmatch(rb"[+-]?[0-9]+", token), "expected an integer")
    magnitude = token.lstrip(b"+-").lstrip(b"0") or b"0"
    require(len(magnitude) <= 20, "integer magnitude exceeds this field")
    return -int(magnitude) if token.startswith(b"-") else int(magnitude)


def numbers(line, count, low=None, high=None):
    parts = line.split(None, count)
    require(len(parts) == count, f"expected {count} integer field(s)")
    values = tuple(integer(item) for item in parts)
    if low is not None:
        require(all(low <= n <= high for n in values), "input field outside its bounds")
    return values


def encode(*lines):
    return ("\n".join(" ".join(map(str, row)) for row in lines) + "\n").encode("ascii")


def integers(count=1):
    def decode(case, raw):
        return numbers(raw, count)
    return decode


def verdict(status, detail):
    return {"status": status, "detail": detail}


class Ambiguous(ValueError):
    """The statement leaves the expected interpretation unspecified."""


@dataclass(frozen=True, eq=False)
class Contract:
    name: str
    output: str
    families: dict
    parse: Callable
    build: Callable
    decode: Callable
    expected: Callable
    examples: tuple
    group_sizes: dict = field(default_factory=dict)
    measure: Callable | None = None

    def describe(self):
        return {"name": self.name, "output": self.output, "families": dict(self.families)}

    @lru_cache(maxsize=2)
    def _parsed(self, data):
        return self.parse(data)

    def validate(self, data):
        self._parsed(data)

    def input_metrics(self, data):
        return self.measure(self._parsed(data)) if self.measure else {}

    def generate(self, family, seed, count, scale=1):
        require(family in self.families, f"unknown family: {family}")
        require(type(count) is int and 1 <= count <= 200, "count must be 1..200")
        require(type(scale) is int and 1 <= scale <= 100, "scale must be 1..100")
        require(type(seed) is int, "seed must be an integer")
        rng = Random(seed)
        group = self.group_sizes.get(family)
        for index in range(count):
            if group and index % group == 0:
                group_seed = rng.getrandbits(64)
            # Paired controls share a generated base. Only the case-indexed
            # experimental variable changes within a group.
            case_rng = Random(group_seed) if group else rng
            data = self.build(family, case_rng, index, scale)
            self.validate(data)
            yield data

    def controls(self):
        return list(self.examples)

    @lru_cache(maxsize=2)
    def _reference(self, data, raw):
        case = self._parsed(data)
        observed = self.decode(case, raw)
        expected = self.expected(case)
        if expected is not None:
            require(expected == observed, "reference disagrees with independent oracle")
        return observed

    def judge(self, data, reference, actual):
        try:
            expected = self._reference(data, reference)
        except Ambiguous as exc:
            return {"status": "inconclusive", "ambiguity": True, "detail": str(exc)}
        except ValueError as exc:
            return verdict("inconclusive", str(exc))
        try:
            observed = self.decode(self._parsed(data), actual)
        except ValueError as exc:
            return verdict("wrong_answer", str(exc))
        if observed != expected:
            return verdict("wrong_answer", "decoded answer differs from checked reference")
        return verdict("match", "answer satisfies the contract")
