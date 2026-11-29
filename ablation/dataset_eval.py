"""Independent semantic oracles for bounded, valid mathematical inputs.

No user programs, search checkers, archived witnesses or model outputs are used
to compute the expected answer. Inputs outside the audit domain are unknown.
"""
from bisect import bisect_right
from collections import Counter, deque
from itertools import accumulate, combinations, permutations, product
from math import comb
import re


class InvalidInput(ValueError):
    """Input violates a statement constraint or row shape."""


class Unsupported(ValueError):
    """Input is outside the domain covered by this evaluator."""


def require(ok):
    if not ok:
        raise InvalidInput()


def bounded(ok):
    if not ok:
        raise Unsupported()


def numbers(row, size, low=0, high=10**100):
    require(len(row) == size)
    for value in row:
        require(re.fullmatch(r"[0-9]+", value) is not None)
        # Reject ambiguous noncanonical encodings conservatively.
        bounded(len(value) == 1 or not value.startswith("0"))
        require(len(value) <= len(str(high)))
    values = tuple(map(int, row))
    require(all(low <= value <= high for value in values))
    return values


def agc034_a(rows):
    require(len(rows) == 2)
    n, a, b, c, d = numbers(rows[0], 5, 1, 200000)
    require(n >= 4 and a < b and a < c and b < d and len({a, b, c, d}) == 4)
    require(max(a, b, c, d) <= n and len(rows[1]) == 1)
    grid = rows[1][0]
    require(len(grid) == n and set(grid) <= {".", "#"})
    require(all(grid[x - 1] == "." for x in (a, b, c, d)))
    bounded(n <= 20)
    pending = [(a, b)]
    seen = set(pending)
    while pending:
        x, y = pending.pop()
        if (x, y) == (c, d):
            return ("Yes",)
        for dx, dy in ((1, 0), (2, 0), (0, 1), (0, 2)):
            i, j = x + dx, y + dy
            if i == j or i > c or j > d or (i, j) in seen:
                continue
            if grid[i - 1] == grid[j - 1] == ".":
                seen.add((i, j))
                pending.append((i, j))
    return ("No",)


def abc156_c(rows):
    require(len(rows) == 2)
    n, = numbers(rows[0], 1, 1, 100)
    points = numbers(rows[1], n, 1, 100)
    return (min(sum((point - center) ** 2 for point in points)
                for center in range(min(points), max(points) + 1)),)


def abc127_e(rows):
    require(len(rows) == 1)
    n, m, k = numbers(rows[0], 3, 1, 200000)
    require(2 <= k <= n * m <= 200000)
    bounded(n * m <= 16)
    coordinates = list(product(range(n), range(m)))
    # Count placements containing each pair independently. Each such placement
    # has k-2 free cells, chosen from the remaining n*m-2.
    distances = sum(abs(x - i) + abs(y - j)
                    for (x, y), (i, j) in combinations(coordinates, 2))
    return (distances * comb(n * m - 2, k - 2) % (10**9 + 7),)


def abc160_d(rows):
    require(len(rows) == 1)
    n, x, y = numbers(rows[0], 3, 1, 2000)
    require(3 <= n and x + 1 < y <= n)
    bounded(n <= 300)
    graph = [[] for _ in range(n)]
    for u, v in [*zip(range(n - 1), range(1, n)), (x - 1, y - 1)]:
        graph[u].append(v)
        graph[v].append(u)
    counts = [0] * n
    for start in range(n):
        distance = [-1] * n
        distance[start] = 0
        queue = deque([start])
        while queue:
            u = queue.popleft()
            for v in graph[u]:
                if distance[v] == -1:
                    distance[v] = distance[u] + 1
                    queue.append(v)
        for d in distance[start + 1:]:
            counts[d] += 1
    return counts[1:]


def abc154_e(rows):
    require(len(rows) == 2)
    n, = numbers(rows[0], 1, 1, 10**100 - 1)
    k, = numbers(rows[1], 1, 1, 3)
    states = Counter({(True, 0): 1})
    for digit in str(n):
        updated = Counter()
        top = int(digit)
        for (tight, used), count in states.items():
            for value in range((top if tight else 9) + 1):
                after = used + (value != 0)
                if after <= k:
                    updated[tight and value == top, after] += count
        states = updated
    return (states[True, k] + states[False, k],)


def arc069_d(rows):
    n, = numbers(rows[0], 1, 2, 10000)
    require(len(rows) == n + 1)
    flags = [numbers(row, 2, 1, 10**9) for row in rows[1:]]
    bounded(n <= 14)
    best = 0
    for placement in product(*flags):
        placed = sorted(placement)
        best = max(best, min(b - a for a, b in zip(placed, placed[1:])))
    return (best,)


def arc082_a(rows):
    require(len(rows) == 2)
    n, = numbers(rows[0], 1, 1, 100000)
    values = numbers(rows[1], n, 0, 99999)
    reach = Counter()
    for value in values:
        reach.update((value - 1, value, value + 1))
    return (max(reach.values()),)


def abc123_b(rows):
    require(len(rows) == 5)
    dishes = [numbers(row, 1, 1, 123)[0] for row in rows]
    times = []
    for order in permutations(dishes):
        elapsed = 0
        for dish in order:
            elapsed = ((elapsed + 9) // 10) * 10 + dish
        times.append(elapsed)
    return (min(times),)


def agc021_e(rows):
    require(len(rows) == 1)
    n, k = numbers(rows[0], 2, 1, 500000)
    bounded(n <= 3 and k <= 6)
    good = 0
    for balls in product((-1, 1), repeat=k):
        states = {((0, False),) * n}
        for ball in balls:
            after = set()
            for state in states:
                for i, (balance, red) in enumerate(state):
                    delta = balance + ball
                    updated = (delta, red if delta == 0 else delta > 0)
                    after.add(tuple(sorted(state[:i] + (updated,) + state[i + 1:])))
            states = after
        good += any(all(red for _, red in state) for state in states)
    return (good % 998244353,)


def read_grid(rows, max_side):
    h, w = numbers(rows[0], 2, 1, max_side)
    require(len(rows) == h + 1)
    require(all(len(row) == 1 and len(row[0]) == w and set(row[0]) <= {".", "#"}
                for row in rows[1:]))
    return h, w, [row[0] for row in rows[1:]]


def agc033_a(rows):
    h, w, grid = read_grid(rows, 1000)
    require(any("#" in row for row in grid))
    bounded(h * w <= 10000)
    black = {(i, j) for i in range(h) for j in range(w) if grid[i][j] == "#"}
    frontier = black.copy()
    rounds = 0
    while len(black) < h * w:
        frontier = {(x, y) for i, j in frontier
                    for x, y in ((i-1, j), (i+1, j), (i, j-1), (i, j+1))
                    if 0 <= x < h and 0 <= y < w} - black
        black.update(frontier)
        rounds += 1
    return (rounds,)


def abc172_c(rows):
    require(len(rows) == 3)
    n, m, k = numbers(rows[0], 3, 1, 10**9)
    require(n <= 200000 and m <= 200000)
    a = numbers(rows[1], n, 1, 10**9)
    b = numbers(rows[2], m, 1, 10**9)
    second = list(accumulate(b, initial=0))
    return (max(i + bisect_right(second, k - cost) - 1
                for i, cost in enumerate(accumulate(a, initial=0)) if cost <= k),)


def abc129_d(rows):
    h, w, grid = read_grid(rows, 2000)
    require(any("." in row for row in grid))
    bounded(h * w <= 2500)
    best = 0
    for i in range(h):
        for j in range(w):
            if grid[i][j] == "#":
                continue
            lit = 1
            for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                x, y = i + di, j + dj
                while 0 <= x < h and 0 <= y < w and grid[x][y] == ".":
                    lit += 1
                    x += di
                    y += dj
            best = max(best, lit)
    return (best,)


def arc100_d(rows):
    require(len(rows) == 2)
    n, k, m = numbers(rows[0], 3, 1, 25000)
    require(k <= 400 and m <= n)
    pattern = numbers(rows[1], m, 1, k)
    if k > n:
        return (0,)
    bounded(n <= 16 and k**n <= 70000)
    total = 0
    for seq in product(range(1, k + 1), repeat=n):
        if any(len(set(seq[i:i + k])) == k for i in range(n - k + 1)):
            total += sum(seq[i:i + m] == pattern for i in range(n - m + 1))
    return (total % (10**9 + 7),)


def arc061_b(rows):
    h, w, n = numbers(rows[0], 3, 0, 10**9)
    require(min(h, w) >= 3 and n <= min(h * w, 100000) and len(rows) == n + 1)
    painted = [numbers(row, 2, 1, max(h, w)) for row in rows[1:]]
    require(len(set(painted)) == n and all(x <= h and y <= w for x, y in painted))
    counts = Counter()
    for x, y in painted:
        for i in range(max(1, x - 2), min(x, h - 2) + 1):
            for j in range(max(1, y - 2), min(y, w - 2) + 1):
                counts[i, j] += 1
    hist = Counter(counts.values())
    hist[0] = (h - 2) * (w - 2) - len(counts)
    return [hist[i] for i in range(10)]


def abc138_f(rows):
    require(len(rows) == 1)
    left, right = numbers(rows[0], 2, 1, 10**18)
    require(left <= right)
    bounded(right - left <= 600)
    return (sum(y % x == (y ^ x) for x in range(left, right + 1)
                for y in range(x, right + 1)) % (10**9 + 7),)


ORACLES = {fn.__name__: fn for fn in (
    abc160_d, abc154_e, arc069_d, arc082_a, abc123_b, agc021_e, agc033_a,
    abc172_c, abc129_d, arc100_d, agc034_a, arc061_b, abc156_c, abc127_e, abc138_f,
)}


def expected_output(task, stdin):
    bounded(task in ORACLES and len(stdin) <= 100000)
    try:
        data = stdin.decode("ascii")
    except UnicodeDecodeError:
        raise InvalidInput() from None
    require(all(ch in " \t\r\n" or 33 <= ord(ch) <= 126 for ch in data))
    rows = [line.split() for line in data.splitlines()]
    require(bool(rows) and all(rows))
    answer = ORACLES[task](rows)
    return ("\n".join(map(str, answer)) + "\n").encode("ascii")


def validate_small(task, stdin):
    try:
        expected_output(task, stdin)
    except (InvalidInput, Unsupported):
        return False
    return True


def equivalent(expected, stdout):
    # Comparison follows numerical semantics for the integer-only tasks.
    # A malformed numerical output cannot be a correct answer.
    observed = stdout.split()
    if len(expected) != len(observed):
        return False
    for wanted, actual in zip(expected, observed):
        if wanted == actual or (wanted in (b"Yes", b"No") and wanted.lower() == actual.lower()):
            continue
        if not re.fullmatch(rb"[+-]?[0-9]+", actual) or not wanted.isdigit():
            return False
        sign = b"-" if actual.startswith(b"-") else b""
        magnitude = actual.lstrip(b"+-").lstrip(b"0") or b"0"
        if ((sign if magnitude != b"0" else b"") + magnitude) != wanted:
            return False
    return True


def evaluate(task, stdin, reference_stdout, target_stdout):
    try:
        expected = expected_output(task, stdin).split()
    except InvalidInput:
        return "invalid_input"
    except Unsupported:
        return "unsupported"
    if not equivalent(expected, reference_stdout):
        return "reference_failure"
    return "semantic_match" if equivalent(expected, target_stdout) else "accepted"
