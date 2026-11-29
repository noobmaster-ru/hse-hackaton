"""Full-domain input validation and semantic judging of the frozen AtCoder cohort.

Called only after two successful, complete observations. The evaluator neither
executes submissions nor reads model hypotheses, archived failures or checker code.
"""
from collections import Counter, defaultdict
from itertools import accumulate
import re

from dataset_eval import equivalent
from rerun_dataset_extra import answer_extra, parse_extra
from rerun_dataset_manifest import TASKS

MOD = 10**9 + 7
EXTRA = {"abc164_b", "abc100_a"}


def require(ok):
    if not ok:
        raise ValueError("Input violates the statement")


def integers(row, count, low, high):
    require(len(row) == count)
    result = []
    for token in row:
        require(re.fullmatch(rb"\+?[0-9]+", token))
        digits = token.lstrip(b"+").lstrip(b"0") or b"0"
        require(len(digits) <= len(str(high)))
        value = int(digits)
        require(low <= value <= high)
        result.append(value)
    return tuple(result)


def parse(task, data):
    require(task in TASKS and isinstance(data, bytes))
    require(re.search(rb"[^\x20-\x7e\t\r\n]", data) is None)
    rows = [line.split() for line in data.strip(b" \t\r\n").splitlines()]
    require(rows and all(rows))
    if task in EXTRA:
        return parse_extra(task, rows)
    if task == "agc021_e":
        require(len(rows) == 1)
        return integers(rows[0], 2, 1, 500000)
    if task == "agc034_a":
        require(len(rows) == 2 and len(rows[1]) == 1)
        n, a, b, c, d = integers(rows[0], 5, 1, 200000)
        grid, = rows[1]
        require(n >= 4 and len(grid) == n and re.fullmatch(rb"[.#]+", grid))
        positions = (a, b, c, d)
        require(len(set(positions)) == 4 and max(positions) <= n and a < b and a < c and b < d)
        require(all(grid[i - 1] == 46 for i in positions))
        return grid, a, b, c, d
    if task == "abc156_c":
        require(len(rows) == 2)
        n, = integers(rows[0], 1, 1, 100)
        return integers(rows[1], n, 1, 100)
    if task == "abc127_e":
        require(len(rows) == 1)
        n, m, k = integers(rows[0], 3, 1, 200000)
        require(2 <= k <= n * m <= 200000)
        return n, m, k
    if task == "agc027_b":
        require(len(rows) == 2)
        n, x = integers(rows[0], 2, 1, 10**9)
        require(n <= 200000)
        points = integers(rows[1], n, 1, 10**9)
        require(all(a < b for a, b in zip(points, points[1:])))
        return x, points
    if task == "abc153_e":
        h, n = integers(rows[0], 2, 1, 10000)
        require(n <= 1000 and len(rows) == n + 1)
        return h, [integers(r, 2, 1, 10000) for r in rows[1:]]
    if task == "agc012_d":
        n, x, y = integers(rows[0], 3, 1, 10**9)
        require(n <= 200000 and len(rows) == n + 1)
        balls = [integers(r, 2, 1, 10**9) for r in rows[1:]]
        require(all(color <= n for color, _ in balls))
        return x, y, balls
    require(task == "agc045_b" and len(rows) == 1 and len(rows[0]) == 1)
    seq, = rows[0]
    require(1 <= len(seq) <= 10**6 and re.fullmatch(rb"[01?]+", seq))
    return seq


def admissible(task, data):
    try:
        parse(task, data)
        return True
    except ValueError:
        return False


def factorials(n, p):
    factorial = [1] * (n + 1)
    inverse = [1] * (n + 1)
    for i in range(1, n + 1):
        factorial[i] = factorial[i - 1] * i % p
    inverse[n] = pow(factorial[n], -1, p)
    for i in range(n, 0, -1):
        inverse[i - 1] = inverse[i] * i % p
    return factorial, inverse


def chameleons(n, k):
    # Official AGC021 E editorial, sections R=B and R>B. Count admissible
    # lattice paths by reflecting the first excursion beyond the barrier.
    p = 998244353
    if n > k:
        return 0
    f, inv = factorials(k, p)

    def choose(total, blue):
        if not 0 <= blue <= total:
            return 0
        return f[total] * inv[blue] * inv[total - blue] % p

    count = 0
    for red in range(max(n, (k + 1) // 2), k + 1):
        blue = k - red
        # In a tie the final ball must be blue. Count its prefix.
        last_blue = int(red == blue)
        steps = k - last_blue
        prefix_blue = blue - last_blue
        threshold = red - n + 1
        count += choose(steps, prefix_blue) - choose(steps, prefix_blue - threshold)
    return count % p


def garbage(x, points):
    n = len(points)
    prefix = list(accumulate(reversed(points), initial=0))
    best = 2 * n * x + 5 * prefix[n]
    # For each trip, pick up items while returning towards zero. Its marginal
    # position coefficients in decreasing distance order are 5,5,7,9,...
    # Rearrangement assigns the greatest distances to the cheapest available slots.
    for trips in range(1, n + 1):
        cost = (n + trips) * x + 5 * prefix[min(2 * trips, n)]
        for start in range(2 * trips, n, trips):
            coefficient = 2 * (start // trips) + 3
            cost += coefficient * (prefix[min(n, start + trips)] - prefix[start])
            if cost >= best:
                break
        best = min(best, cost)
    return best


def spells(h, options):
    # Remove spells dominated by a cheaper spell causing at least as much damage.
    efficient = []
    cheapest = float("inf")
    for attack, price in sorted(set(options), key=lambda s: (-s[0], s[1])):
        if price < cheapest:
            efficient.append((attack, price))
            cheapest = price
    cost = [0] * (h + 1)
    for health in range(1, h + 1):
        cost[health] = min(price + cost[max(0, health - power)] for power, price in efficient)
    return cost[h]


def colorings(x, y, balls):
    # Transpositions from one connected component generate all its permutations.
    parent = list(range(len(balls)))
    size = [1] * len(balls)

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(i, j):
        i, j = root(i), root(j)
        if i == j:
            return
        if size[i] < size[j]:
            i, j = j, i
        parent[j] = i
        size[i] += size[j]

    lightest = {}
    for i, (color, weight) in enumerate(balls):
        if color not in lightest or weight < balls[lightest[color]][1]:
            lightest[color] = i
    first_two = sorted(lightest.values(), key=lambda i: balls[i][1])[:2]
    for i, (color, weight) in enumerate(balls):
        j = lightest[color]
        if weight + balls[j][1] <= x:
            join(i, j)
        for j in first_two:
            if balls[j][0] != color:
                if weight + balls[j][1] <= y:
                    join(i, j)
                break
    components = defaultdict(Counter)
    for i, (color, _) in enumerate(balls):
        components[root(i)][color] += 1
    f, inv = factorials(len(balls), MOD)
    ways = 1
    for counts in components.values():
        ways = ways * f[sum(counts.values())] % MOD
        for m in counts.values():
            ways = ways * inv[m] % MOD
    return ways


def range_possible(seq, width):
    # Starting height can be chosen freely within [0,width]. A parity class
    # remains an interval with stride two after each step and boundary clip.
    intervals = [(0, width - width % 2), (1, width - (width - 1) % 2)]
    for i, char in enumerate(seq):
        delta_lo = 1 if char == 49 else -1
        delta_hi = -1 if char == 48 else 1
        next_intervals = []
        for parity, (low, high) in enumerate(intervals):
            if low > high:
                next_intervals.append((1, 0))
                continue
            after = (i + parity + 1) % 2
            low = max(after, low + delta_lo)
            high = min(width - (width - after) % 2, high + delta_hi)
            next_intervals.append((low, high))
        intervals = next_intervals
        if all(a > b for a, b in intervals):
            return False
    return True


def unbalanced(seq):
    if b"?" not in seq:
        heights = list(accumulate((1 if c == 49 else -1 for c in seq), initial=0))
        return max(heights) - min(heights)
    if set(seq) == {63}:
        return 1
    low, high = 1, len(seq)
    while low < high:
        mid = (low + high) // 2
        if range_possible(seq, mid):
            high = mid
        else:
            low = mid + 1
    return low


def answer(task, values):
    if task in EXTRA:
        return answer_extra(task, values)
    if task == "agc021_e":
        return (chameleons(*values),)
    if task == "agc034_a":
        grid, a, b, c, d = values
        clear = b"##" not in grid[a - 1:c] and b"##" not in grid[b - 1:d]
        crossing = c < d or b"..." in grid[b - 2:d + 1]
        return ("Yes" if clear and crossing else "No",)
    if task == "abc156_c":
        return (min(sum((x - p) ** 2 for x in values) for p in range(1, 101)),)
    if task == "abc127_e":
        n, m, k = values
        # Sum all distances along one axis and choose the remaining k-2 pieces.
        distances = (m * m * n * (n*n - 1) + n * n * m * (m*m - 1)) // 6
        f, inv = factorials(n*m - 2, MOD)
        return (distances * f[n*m - 2] * inv[k - 2] * inv[n*m - k] % MOD,)
    if task == "agc027_b":
        return (garbage(*values),)
    if task == "abc153_e":
        return (spells(*values),)
    if task == "agc012_d":
        return (colorings(*values),)
    if task == "agc045_b":
        return (unbalanced(values),)
    raise ValueError("Unknown task")


def verdict(task, data, ref_stdout, sub_stdout):
    if task not in TASKS:
        return "unsupported"
    try:
        values = parse(task, data)
    except ValueError:
        return "invalid_input"
    expected = [str(x).encode("ascii") for x in answer(task, values)]
    if not equivalent(expected, ref_stdout):
        return "reference_failure"
    return "semantic_match" if equivalent(expected, sub_stdout) else "accepted"
