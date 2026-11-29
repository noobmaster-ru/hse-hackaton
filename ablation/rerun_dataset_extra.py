"""Bounded mathematical validation and independent answers for three AtCoder tasks."""
from functools import lru_cache
import re


def _numbers(row, length, maximum):
    if len(row) != length or any(not re.fullmatch(rb"[+]?[0-9]+", token) for token in row):
        raise ValueError("invalid integer row")
    normalized = [(token.lstrip(b"+").lstrip(b"0") or b"0") for token in row]
    if any(len(token) > len(str(maximum)) for token in normalized):
        raise ValueError("integer outside task bounds")
    nums = tuple(int(token) for token in normalized)
    if not all(1 <= n <= maximum for n in nums):
        raise ValueError("integer outside task bounds")
    return nums


def parse_extra(task, rows):
    if task == "abc164_b" and len(rows) == 1:
        return _numbers(rows[0], 4, 100)
    if task == "abc100_a" and len(rows) == 1:
        a, b = _numbers(rows[0], 2, 16)
        if a + b <= 16:
            return a, b
    if task == "abc154_a" and len(rows) == 3 and len(rows[0]) == 2 and len(rows[2]) == 1:
        s, t = rows[0]
        u, = rows[2]
        a, b = _numbers(rows[1], 2, 10)
        if (re.fullmatch(rb"[a-z]{1,10}", s) and re.fullmatch(rb"[a-z]{1,10}", t)
                and s != t and u in (s, t)):
            return s, t, a, b, u
    raise ValueError("invalid task or input structure")


@lru_cache(maxsize=1)
def _cake_counts():
    # 0 is an untaken slice. 1 and 2 designate the two birthday guests.
    possible = set()
    for first in range(3):
        states = {(first, int(first == 1), int(first == 2))}
        for _ in range(15):
            states = {(owner, a + int(owner == 1), b + int(owner == 2))
                      for previous, a, b in states for owner in range(3)
                      if owner == 0 or owner != previous}
        possible.update((a, b) for last, a, b in states if last == 0 or last != first)
    return possible


def answer_extra(task, parsed):
    if task == "abc164_b":
        a, b, c, d = parsed
        while True:
            c -= b
            if c <= 0:
                return ("Yes",)
            a -= d
            if a <= 0:
                return ("No",)
    if task == "abc100_a":
        return ("Yay!" if parsed in _cake_counts() else ":(",)
    if task == "abc154_a":
        s, t, a, b, u = parsed
        return a - int(s == u), b - int(t == u)
    raise ValueError("unknown task")
