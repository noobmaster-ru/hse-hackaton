"""Decimal strings up to 5000 digits, interpreted independently of host int-string limits."""
from math import isqrt
import re

from .common import Contract, encode, numbers, require, rows


def parse(raw):
    require(len(raw) <= 1_000_000, "exceeds problem-specific input size")
    lines = rows(raw)
    n, = numbers(lines[0], 1, 1, 1_000_000)
    require(len(lines) == n + 1, "wrong number of queries")
    query = []
    for line in lines[1:]:
        token = line.strip()
        require(re.fullmatch(rb"(?:0|-?[1-9][0-9]{0,4999})", token), "expected a canonical signed decimal of at most 5000 digits")
        query.append(token)
    return query


def oracle(case):
    known = {}
    for token in set(case):
        x = 0
        if token[0] != 45:
            for i in range(0, len(token), 9):
                limb = token[i:i + 9]
                x = x * 10 ** len(limb) + int(limb)
        found = x > 0 and any(isqrt(v) ** 2 == v for v in (5 * x * x - 4, 5 * x * x + 4))
        known[token] = b"Yes" if found else b"No"
    return [known[token] for token in case]


def decode(case, raw):
    answers = raw.split(None, len(case))
    require(len(answers) == len(case) and all(s in (b"Yes", b"No") for s in answers), "expected Yes or No per query")
    return answers


def build(family, rng, i, scale):
    n = rng.randint(1, min(16, 4 + scale))
    values = []
    for j in range(n):
        if family == "members_and_neighbors":
            a, b = 1, 1
            for _ in range(rng.randint(0, 10 + scale * 4)):
                a, b = b, a + b
            values.append(str(a + ((i + j) % 3 - 1)))
        else:
            digits = rng.choice((1, 2, 3, min(5000, 1 + scale**2)))
            s = rng.choice("123456789") + "".join(rng.choices("0123456789", k=digits-1))
            values.append(("-" if (i + j) % 4 == 0 else "") + s)
    return encode((n,), *((v,) for v in values))


FIB = Contract("Fibonacci membership", "Yes or No for each query in order",
    {"members_and_neighbors": "Generate exact sequence members and nearby integers across indices.",
     "decimal_lengths": "Canonical positive and negative decimal strings within the digit and total byte caps."},
    parse, build, decode, oracle,
    ((b"3\n1\n0\n4\n", b"Yes\nNo\nNo\n", b"Yes\nYes\nNo\n"),))
