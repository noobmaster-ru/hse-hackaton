"""Constructive tasks: replay a navigation trace or validate a tournament table."""
from bisect import bisect_left
from collections import Counter
from heapq import heappop, heappush
import re
from .common import Contract, encode, numbers, require, rows


def manager_input(raw):
    lines = rows(raw)
    n, = numbers(lines[0], 1, 1, 1000)
    require(len(lines) == n + 3, "expected names, target count and target row")
    names = [line.rstrip(b'\r') for line in lines[1:n+1]]
    require(all(1 <= len(s) <= 2000 and re.fullmatch(rb"[a-z]+", s) for s in names), "invalid filename")
    require(len(set(names)) == n, "filenames must be distinct")
    k, = numbers(lines[-2], 1, 1, 10)
    targets = tuple(n - 1 for n in numbers(lines[-1], k, 1, n))
    return names, targets


def manager_metrics(case):
    names, _ = case
    metrics = {"files": len(names), "max_name_length": max(map(len, names)),
               "file_pairs": len(names) * (len(names) - 1) // 2}
    for length in (1, 8, 64, 512):
        groups = Counter(name[:length] for name in names if len(name) >= length)
        metrics[f"pairs_lcp_at_least_{length}"] = sum(n * (n - 1) // 2 for n in groups.values())
    return metrics


def replay(case, raw):
    names, targets = case
    n = len(names)
    lines = rows(raw)
    pos = 0
    cursor = 0
    costs = []
    for target in targets:
        require(cursor < len(lines), "missing movement block")
        length, = numbers(lines[cursor], 1)
        require(0 <= length <= n // 2, "length exceeds the circular-arrow upper bound")
        cursor += 1
        end = cursor + length
        require(end <= len(lines), "incomplete command block")
        costs.append(length)
        while cursor < end:
            key = lines[cursor].strip()
            cursor += 1
            if key == b"up":
                pos = (pos - 1) % n
            elif key == b"down":
                pos = (pos + 1) % n
            elif key == b"Alt":
                start = cursor
                while cursor < end and re.fullmatch(rb"[a-z]", lines[cursor].strip()):
                    cursor += 1
                require(cursor > start, "Alt requires a prefix")
                prefix = b"".join(line.strip() for line in lines[start:cursor])
                for step in range(n):
                    other = (pos + step) % n
                    if names[other].startswith(prefix):
                        pos = other
                        break
            else:
                raise ValueError("unexpected key")
        require(pos == target, f"ended at file {pos + 1}, expected {target + 1}")
    require(cursor == len(lines), "extra output after last target")
    return tuple(costs)


def optimal_routes(case):
    names, targets = case
    n = len(names)
    # Large inputs use the costs of the independently replayed reference.
    if n > 64:
        return None
    prefix_indices = {}
    for j, name in enumerate(names):
        for k in range(1, min(n // 2 - 1, len(name)) + 1):
            prefix_indices.setdefault(name[:k], []).append(j)
    edges = []
    for i in range(n):
        moves = {(i + 1) % n: 1, (i - 1) % n: 1}
        for prefix, members in prefix_indices.items():
            dest = members[bisect_left(members, i) % len(members)]
            moves[dest] = min(moves.get(dest, n), 1 + len(prefix))
        edges.append(moves)
    costs = []
    start = 0
    for target in targets:
        dist = [n + 1] * n
        dist[start] = 0
        queue = [(0, start)]
        while queue:
            cost, node = heappop(queue)
            if node == target:
                break
            if cost == dist[node]:
                for other, delta in edges[node].items():
                    if cost + delta < dist[other]:
                        dist[other] = cost + delta
                        heappush(queue, (dist[other], other))
        costs.append(dist[target])
        start = target
    return tuple(costs)


PAIR_SWEEP_FILES = 12
PAIRS_PER_ROUTE = 4
# A group holds one base order and one metamorphic control per route.
PAIR_SWEEP_CASES = 2 * PAIR_SWEEP_FILES**2 // PAIRS_PER_ROUTE


def rotated_pair_sweep(rng, index, scale):
    """Enumerate directed legs, then replay them in an isomorphic circular list."""
    letters = rng.sample("abcdefghijklmnopqrstuvwxyz", 6)
    names = []
    # A complete filename can block a shorter prefix or require a longer one.
    stem = letters[3] * min(4, 1 + scale // 30)
    for root in letters[:3]:
        branch = root + stem
        names.extend((root, branch, branch + letters[4], branch + letters[5]))
    rng.shuffle(names)
    size = len(names)
    block = index % PAIR_SWEEP_CASES // 2
    targets = []
    for pair in range(block * PAIRS_PER_ROUTE, (block + 1) * PAIRS_PER_ROUTE):
        start = pair % size
        # Interleave offsets so even short runs include near and distant legs.
        offset = (pair // size + 5 * start) % size
        targets.extend((start, (start + offset) % size))
    if index % 2:
        cut = rng.randrange(1, size)
        names = names[cut:] + names[:cut]
        targets = [(t - cut) % size for t in targets]
        # A bijection preserves every prefix relation.
        shift = rng.randrange(1, 26)
        alphabet = "abcdefghijklmnopqrstuvwxyz"
        translation = str.maketrans(alphabet, alphabet[shift:] + alphabet[:shift])
        names = [name.translate(translation) for name in names]
    return encode((size,), *((name,) for name in names), (len(targets),), (t + 1 for t in targets))


def prefix_cost_crossover(rng, index, scale):
    """Hold the circular catalog fixed while the price of a useful Alt crosses arrow distance."""
    n = min(64, 12 + 2 * scale)
    distance = n // 2
    alphabet = rng.sample("abcdefghijklmnopqrstuvwxyz", 26)
    suffixes = [base + extension for base in alphabet[:-1]
                for extension in ("", "a", "ab")][:n - 1]
    rng.shuffle(suffixes)
    # This destination has its own first suffix letter, also after inserting
    # it between other names. Its direct Alt shortcut is always available.
    suffixes.insert(distance, alphabet[-1])
    shared_length = distance - 3 + index % 3
    stem = alphabet[0] * shared_length
    names = [stem + suffix for suffix in suffixes]
    targets = (distance + 1, distance + 1, 1)
    return encode((n,), *((name,) for name in names), (len(targets),), targets)


def manager_family(family, rng, i, scale):
    if family == "prefix_cost_crossover":
        return prefix_cost_crossover(rng, i, scale)
    if family == "rotated_pair_sweep":
        return rotated_pair_sweep(rng, i, scale)
    if family == "prefix_catalogs":
        # Use unique base-26 codes for distinct browsing groups. A group's
        # short name can also be the whole prefix of other files in the group.
        n = min(1000, 12 + scale * scale // 10)
        letters = list("abcdefghijklmnopqrstuvwxyz")
        rng.shuffle(letters)
        names = []
        for j in range((n + 3) // 4):
            prefix = letters[j // 26] + letters[j % 26]
            names.extend(prefix + suffix for suffix in ("", "x", "xy", "xyz"))
        names = names[:n]
        if i % 2:
            rng.shuffle(names)
        else:
            start = rng.randrange(n)
            names = names[start:] + names[:start]
        first = rng.randint(1, n)
        targets = [first, first, (first - 2) % n + 1, (first + n // 2 - 1) % n + 1, 1, n]
        return encode((n,), *((name,) for name in names), (len(targets),), targets)
    n = rng.randint(2, min(64, 11 + scale))
    alphabet = "abcde"
    names = []
    while len(names) < n:
        word = "".join(rng.choices(alphabet, k=rng.randint(1, 5)))
        if family == "shared_prefixes":
            word = "a" * (i % 7) + rng.choice(("ab", "ba", "")) + word
        if word not in names:
            names.append(word)
    k = rng.randint(1, 10)
    targets = [rng.randint(1, n) for _ in range(k)]
    if i % 3 == 0:
        targets[0] = 1
    return encode((n,), *((name,) for name in names), (k,), targets)


FILE_CONTROL = b"4\na\nb\nc\nd\n1\n3\n"
MANAGER = Contract("File manager", "replay each block; match minimal cost for each target",
    {"short_names": "Circular navigation between independent short names, including repeated targets.",
     "prefix_catalogs": "Browse grouped or shuffled catalogs of nested filenames; scale 1..100 grows from 12 to 1000 files, with wraparound and repeated visits.",
     "prefix_cost_crossover": "Three controls with the same ordered nested catalog and itinerary. Lengthen their shared stem by one letter per control so the direct Alt cost moves below, equal to and above arrow distance. Scale varies file count from 14 to 64.",
     "rotated_pair_sweep": "Test directed moves in a 12-file catalog with nested prefixes. "
                           "72 inputs cover all 144 ordered pairs and corresponding rotated and renamed controls. "
                           "Scale varies shared stem length; keep scale and seed fixed for a complete sweep.",
     "shared_prefixes": "Groups with overlapping nonempty prefixes, varying name lengths and cursor wraparound."},
    manager_input, manager_family, replay, optimal_routes,
    ((FILE_CONTROL, b"2\nup\nup\n", b"2\nup\ndown\n"),
     (FILE_CONTROL, b"2\nAlt\nc\n", b"1\ndown\n")),
    group_sizes={"rotated_pair_sweep": PAIR_SWEEP_CASES, "prefix_cost_crossover": 3},
    measure=manager_metrics)


def scores_input(raw):
    lines = rows(raw)
    require(len(lines) == 2, "expected team count and scores")
    n, = numbers(lines[0], 1, 1, 100)
    scores = numbers(lines[1], n, 0, 2 * (n - 1))
    require(tuple(sorted(scores, reverse=True)) == scores, "scores are not descending")
    # An internal pair distributes two points to its endpoints. The minimal
    # subset sum for k teams is the sum of the smallest k scores. These are
    # the feasibility cut inequalities for integral assignment of points.
    total = 0
    for k, score in enumerate(reversed(scores), 1):
        total += score
        require(total >= k * (k - 1), "scores cannot come from a tournament")
    require(total == n * (n - 1), "wrong total score")
    return scores


def table(scores, raw):
    n = len(scores)
    lines = rows(raw)
    require(len(lines) == n, "wrong number of table rows")
    matrix = [numbers(line, n, 0, 2) for line in lines]
    for i, row in enumerate(matrix):
        require(row[i] == 0, "nonzero diagonal")
        require(sum(row) == scores[i], f"incorrect total for team {i + 1}")
        for j in range(i):
            require(row[j] + matrix[j][i] == 2, "match does not distribute two points")
    return True


def score_family(family, rng, i, scale):
    n = rng.randint(1, min(100, 4 + scale))
    totals = [0] * n
    for a in range(n):
        for b in range(a + 1, n):
            if family == "ranked_play":
                score = 2 if rng.randrange(5) else rng.randrange(3)
            else:
                score = 1 if i % 4 == 0 else rng.randrange(3)
            totals[a] += score
            totals[b] += 2 - score
    return encode((n,), sorted(totals, reverse=True))


SCORE_CONTROL = b"3\n2 2 2\n"
TOURNEY = Contract("Tournament", "any complete table with legal outcomes, paired scores and row sums",
    {"mixed_results": "Generate the full results, then derive and sort scores; includes draws and tied totals.",
     "ranked_play": "Generate predominantly ordered wins with a minority of ties and upsets."},
    scores_input, score_family, table, lambda case: True,
    ((SCORE_CONTROL, b"0 1 1\n1 0 1\n1 1 0\n", b"0 0 0\n0 0 0\n0 0 0\n"),
     (SCORE_CONTROL, b"0 2 0\n0 0 2\n2 0 0\n", b"0 2 0\n2 0 0\n2 0 0\n")))
