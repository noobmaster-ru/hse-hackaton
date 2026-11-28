"""Numeric search domains and independent answer functions for apartments and gcd."""
from math import gcd
from .common import Contract, encode, integers, numbers, require, rows


def apartment_input(raw):
    lines = rows(raw)
    require(len(lines) == 1, "expected one address row")
    return numbers(lines[0], 5, 1, 10**6)


def apartment_answer(case):
    k, floors, known, entrance, floor = case
    if floor > floors:
        return (-1, -1)
    landing = (entrance - 1) * floors + floor - 1
    lo = (known - 1) // (landing + 1) + 1
    hi = (known - 1) // landing if landing else max(k, known)
    entrances = set()
    levels = set()
    while lo <= hi:
        # All sizes until the next quotient boundary produce the same address.
        quotient = (k - 1) // lo
        entrances.add(1 + quotient // floors)
        levels.add(1 + quotient % floors)
        if quotient == 0 or (len(entrances) > 1 and len(levels) > 1):
            break
        lo = (k - 1) // quotient + 1
    if not entrances:
        return (-1, -1)
    return (next(iter(entrances)) if len(entrances) == 1 else 0,
            next(iter(levels)) if len(levels) == 1 else 0)


def apartments(family, rng, i, scale):
    m = rng.choice((1, 2, 3, rng.randint(1, 12 + scale)))
    size = rng.choice((1, 2, rng.randint(1, 5 + 10 * scale)))
    known = rng.choice((1, size, size + 1, m * size, rng.randint(1, m * size * 3)))
    k = rng.choice((1, known, size, size + 1, rng.randint(1, m * size * 4)))
    q = (known - 1) // size
    p, n = 1 + q // m, 1 + q % m
    if family == "address_variations":
        mode = i % 4
        if mode == 0:
            n = m + rng.randint(1, 3)
        elif mode == 1:
            known, p = k, k + 1
        elif mode == 2:
            p += 1
        else:
            k = known
    return encode((k, m, known, p, n))


APARTMENTS = Contract("Apartments", "two integers: entrance and floor",
    {"hidden_layouts": "Choose an actual building layout and derive the known address; sample first/last units on a landing.",
     "address_variations": "Vary one known address component, including inconsistent and ambiguous addresses."},
    apartment_input, apartments, integers(2), apartment_answer,
    ((b"1 1 1 1 1\n", b"1 1\n", b"0 1"),))


def gcd_input(raw):
    lines = rows(raw)
    require(len(lines) == 2, "expected two rows")
    return tuple(numbers(line, 1, 1, 10**9)[0] for line in lines)


def gcd_pairs(family, rng, i, scale):
    cap = min(10**9, max(10, scale**5))
    if family == "small_grid":
        # Walk short co-prime, divisible and equal pairs in both orders.
        a, b = rng.randint(1, 11 + scale), rng.randint(1, 11 + scale)
    elif family == "bound_pairs":
        # The exact upper endpoint has probability almost zero under uniform sampling.
        gap = (0, 1, rng.randint(2, min(99, cap - 1)))[i % 3]
        a, b = cap, cap - gap
    elif family == "remainder_chains":
        a, b = 1, 1
        for _ in range(2 + i % (3 + scale // 3)):
            nxt = rng.choice((1, 1, 2, 3)) * a + b
            if nxt > cap:
                break
            a, b = nxt, a
        factor = rng.randint(1, max(1, min(100, cap // a)))
        a, b = factor * a, factor * b
    else:
        a = rng.randint(max(1, cap // 2), cap)
        b = (a, max(1, a - 1), rng.randint(max(1, cap // 2), cap))[i % 3]
    if rng.randrange(2):
        a, b = b, a
    return encode((a,), (b,))


GCD = Contract("Euclid", "one positive integer",
    {"small_grid": "Small independent positive inputs in either order.",
     "remainder_chains": "Construct a chain of Euclidean quotients backwards and scale both arguments.",
     "bound_pairs": "Sample equal, consecutive and nearby pairs at each scale endpoint; scale=100 includes 10^9.",
     "scaled_pairs": "Large equal, adjacent or independent canonical integers. scale=100 approaches the stated bound."},
    gcd_input, gcd_pairs, integers(), lambda case: (gcd(*case),),
    ((b"6\n15\n", b"3", b"3 3"),))
