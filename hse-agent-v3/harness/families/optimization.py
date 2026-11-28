"""Small exact oracles and structured input families for item and interval problems."""
from .common import Contract, encode, integers, numbers, require, rows


def bag_input(raw):
    lines = rows(raw)
    require(len(lines) == 3, "expected three rows")
    n, cap = numbers(lines[0], 2)
    require(1 <= n <= 100 and 1 <= cap <= 10000, "invalid dimensions")
    return cap, numbers(lines[1], n, 1, 100), numbers(lines[2], n, 1, 100)


def bag_answer(case):
    cap, weights, prices = case
    if len(weights) <= 10:
        totals = [(0, 0)]
        for weight, price in zip(weights, prices):
            totals.extend([(w + weight, p + price) for w, p in totals if w + weight <= cap])
        return (max(price for _, price in totals),)
    dp = [0] * (cap + 1)
    for w, p in zip(weights, prices):
        for limit in range(cap, w - 1, -1):
            dp[limit] = max(dp[limit], dp[limit - w] + p)
    return (dp[-1],)


def bag_family(family, rng, i, scale):
    n = rng.choice((1, 2, rng.randint(2, min(100, 4 + scale))))
    weights = [rng.randint(1, min(100, scale + 5)) for _ in range(n)]
    prices = [rng.randint(1, min(100, scale + 7)) for _ in range(n)]
    if family == "capacity_edges":
        bound = rng.choice((min(weights), max(weights), sum(weights), weights[0]))
        capacity = max(1, min(10000, bound + i % 3 - 1))
    else:
        if i % 3 == 0:
            weights = [weights[0]] * n
        capacity = rng.randint(1, min(10000, sum(weights) + 4))
    return encode((n, capacity), weights, prices)


BAG = Contract("Knapsack", "one integer optimum",
    {"capacity_edges": "Take capacities just below, on and above a weight or total weight.",
     "item_sets": "Include repeated weights, varying prices and independent item order."},
    bag_input, bag_family, integers(), bag_answer,
    ((b"2 1\n4 5\n2 3\n", b"0", b"-1"),))


def shift_input(raw):
    lines = rows(raw)
    n, = numbers(lines[0], 1, 1, 1000)
    require(len(lines) == n + 1, "wrong number of shifts")
    result = []
    for line in lines[1:]:
        h, m, hh, mm = numbers(line, 4)
        require(0 <= h < 24 and 0 <= hh < 24 and 0 <= m < 60 and 0 <= mm < 60, "invalid time")
        result.append((h * 60 + m, hh * 60 + mm))
    return result


def shift_answer(case):
    # A 1440-bit occupancy bitmap, including the wrap at midnight.
    day = (1 << 1440) - 1
    common = day
    for start, end in case:
        occupied = (1 << end) - (1 << start) if start < end else day
        if start > end:
            occupied ^= (1 << start) - (1 << end)
        common &= occupied
    return (common.bit_count(),)


def shift_family(family, rng, i, scale):
    n = rng.randint(1, min(1000, 4 + scale))
    first = rng.randrange(1440)
    later = (first + rng.randint(1, 120)) % 1440
    if family == "meeting_endpoints":
        spans = [(first, later), ((later + i % 3 - 1) % 1440, (later + 120) % 1440)]
        if i % 4 == 3:
            spans = [(first, first)] * n
    else:
        spans = []
        for j in range(n):
            start = rng.choice((first, rng.randrange(1440), 1439))
            end = rng.choice((0, later, rng.randrange(1440), start, (start + 1) % 1440))
            spans.append((start, end))
        if i % 3 == 0:
            spans = [(s, (s - 1) % 1440) for s, _ in spans]
    return encode((len(spans),), *(divmod(a, 60) + divmod(b, 60) for a, b in spans))


SHIFTS = Contract("Ticket offices", "one integer duration in minutes",
    {"meeting_endpoints": "Touching endpoints and one-minute overlap or gap; includes all-day shifts.",
     "cyclic_schedule": "Mix night/day and all-day shifts on the 1440-minute circle."},
    shift_input, shift_family, integers(), shift_answer,
    ((b"1\n0 0 0 0\n", b"1440", b"0"),))


def card_input(raw):
    lines = rows(raw)
    require(len(lines) == 2, "expected duration and 31 offers")
    return numbers(lines[0], 1, 1, 10**9)[0], numbers(lines[1], 31, 1, 10**9)


def card_answer(case):
    target, seconds = case
    if target <= 2048:
        dp = [0] * (target + 1)
        for t in range(1, target + 1):
            dp[t] = min((1 << i) + dp[max(0, t - a)] for i, a in enumerate(seconds))
        return (dp[-1],)
    # Each power-of-two budget can buy one card or two optimal half-budgets.
    best = [seconds[0]]
    for card in seconds[1:]:
        best.append(max(card, 2 * best[-1]))
    lo, hi = 0, target
    while lo < hi:
        budget = (lo + hi) // 2
        obtainable = sum(s for i, s in enumerate(best) if budget & (1 << i))
        if obtainable >= target:
            hi = budget
        else:
            lo = budget + 1
    return (lo,)


def card_family(family, rng, i, scale):
    offers = [rng.randint(1, 7 + scale) for _ in range(31)]
    if family == "exact_bundles":
        # One efficient tier, many alternative purchases. Vary both operands
        # of the integer multiple independently across most of the input range.
        tier = rng.randint(0, 9)
        copies = rng.randint(2, 32)
        upper = min((10**9 - 1) // copies, 4096 * scale**3)
        unit = rng.randint(max(2, upper // 2), upper)
        offers[tier] = unit
        # Interleave exact bundles with the two neighbors (most useful control
        # for detecting rounding a purchase up or down by one card).
        offset = (0, -1, 1)[i % 3]
        target = unit * copies + offset
    elif family == "near_cover":
        offers[0] = rng.randint(1, 10)
        tier = rng.randint(1, 5)
        offers[tier] = rng.randint(4, scale + 15)
        target = max(1, rng.randint(1, 6) * offers[tier] + i % 3 - 1)
    else:
        for j in range(1, 31):
            if j < 8 or rng.randrange(3):
                offers[j] = max(1, min(10**9, offers[j-1] * 2 + rng.randint(-3, 4)))
        target = rng.choice((1, rng.randint(2, 300 + scale), rng.choice(offers)))
    return encode((target,), offers)


CARDS = Contract("Internet cards", "one integer minimum cost",
    {"near_cover": "Durations around exact multiples of offers, allowing oversupply and repeat purchases.",
     "exact_bundles": "One efficient tier; compare exact integer multiples of its duration and their unit neighbors over a broad range.",
     "relative_prices": "Compare one tier to combinations of lower tiers; include both efficient and dominated offers."},
    card_input, card_family, integers(), card_answer,
    ((encode((7,), [2] * 31), b"4", b"3"),), group_sizes={"exact_bundles": 3})
