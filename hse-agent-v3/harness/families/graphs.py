"""Multigraphs with explicit edge multiplicity and independent BFS distances."""
from collections import Counter, deque
from itertools import combinations, permutations, product

from .common import Contract, encode, integers, numbers, require, rows


def distances(adjacency, start):
    result = [-1] * len(adjacency)
    pending = deque([start])
    result[start] = 0
    while pending:
        node = pending.popleft()
        for neighbor in adjacency[node]:
            if result[neighbor] == -1:
                result[neighbor] = result[node] + 1
                pending.append(neighbor)
    return result


def parse(raw):
    lines = rows(raw)
    n, m = numbers(lines[0], 2)
    require(2 <= n <= 100000 and n - 1 <= m <= 100000, "invalid graph dimensions")
    require(len(lines) == m + 2, "wrong edge count")
    adj = [[] for _ in range(n)]
    edges = []
    for line in lines[1:-1]:
        a, b = numbers(line, 2, 1, n)
        require(a != b, "self-loop outside domain")
        a, b = a - 1, b - 1
        adj[a].append(b)
        adj[b].append(a)
        edges.append((a, b))
    s, t = numbers(lines[-1], 2, 1, n)
    require(s != t, "equal endpoints")
    ds = distances(adj, s - 1)
    require(-1 not in ds, "disconnected graph")
    return edges, ds, distances(adj, t - 1), ds[t - 1]


def oracle(case):
    edges, ds, dt, length = case
    return (sum(ds[a] + 1 + dt[b] != length and ds[b] + 1 + dt[a] != length for a, b in edges),)


def graph_metrics(case):
    edges, ds, _, distance = case
    counts = Counter((min(a, b), max(a, b)) for a, b in edges)
    return {"vertices": len(ds), "edges": len(edges), "distinct_edge_pairs": len(counts),
            "max_edge_multiplicity": max(counts.values()), "terminal_distance": distance}


# On three labelled vertices the graph is connected exactly when at least
# two of its three possible undirected pairs occur.
TRIANGLE_PAIRS = tuple(combinations((1, 2, 3), 2))
CONNECTED_TRIPLES = tuple(
    counts for counts in product(range(3), repeat=3) if counts.count(0) <= 1
)
TERMINALS = tuple(permutations((1, 2, 3), 2))
TINY_PERIOD = len(CONNECTED_TRIPLES) * len(TERMINALS)


def tiny_graph(rng, i):
    # The same group seed supplies the offset for the whole block. 37 is
    # coprime to 120, so every topology and ordered terminal pair occurs once.
    position = (rng.randrange(TINY_PERIOD) + 37 * i) % TINY_PERIOD
    graph, terminals = divmod(position, len(TERMINALS))
    edges = [pair for pair, count in zip(TRIANGLE_PAIRS, CONNECTED_TRIPLES[graph])
             for _ in range(count)]
    return encode((3, len(edges)), *edges, TERMINALS[terminals])


def competing_routes(rng, i, scale):
    # Two equal routes and a third one edge longer between the junctions.
    # Moving T onto the third route makes that route uniquely shortest.
    length = 3 + (scale - 1) // 20
    labels = list(range(1, 3 * length + 1))
    rng.shuffle(labels)
    start, end = labels[:2]
    interiors = iter(labels[2:])
    edges = []
    for size in (length, length, length + 1):
        path = [start, *(next(interiors) for _ in range(size - 1)), end]
        edges.extend(zip(path, path[1:]))
    endpoints = (start, end if i % 2 == 0 else path[-2])
    rng.shuffle(edges)
    return encode((len(labels), len(edges)), *edges, endpoints)


def make(family, rng, i, scale):
    if family == "tiny_multigraphs":
        return tiny_graph(rng, i)
    if family == "competing_routes":
        return competing_routes(rng, i, scale)
    if family == "edge_copy_controls":
        # A connected tree, followed by two controls with the same extra copies:
        # one on the S--T path and the other on a branch.
        n = 4 + scale
        labels = list(range(1, n + 1))
        rng.shuffle(labels)
        edges = [(labels[0], labels[1]), (labels[1], labels[2])]
        edges.extend((labels[rng.randrange(j)], labels[j]) for j in range(3, n))
        copies = rng.randint(1, 5)
        on_path, off_path = rng.choice(edges[:2]), rng.choice(edges[2:])
        if i % 3:
            edges.extend([on_path if i % 3 == 1 else off_path] * copies)
        rng.shuffle(edges)
        return encode((n, len(edges)), *edges, (labels[0], labels[2]))
    if family == "cycles_and_spokes":
        # A ring gives two directions; the hub adds alternate two-edge routes.
        # Parallel edges and an off-route leaf vary the answer independently.
        ring = 2 * rng.randint(2, 3 + scale)
        labels = list(range(1, ring + 3))
        rng.shuffle(labels)
        cycle, hub, leaf = labels[:ring], labels[-2], labels[-1]
        edges = [(v, cycle[(j + 1) % ring]) for j, v in enumerate(cycle)]
        if i % 3:
            edges.extend((hub, v) for v in cycle[::2])
        else:
            edges.append((hub, cycle[0]))
        edges.append((hub, leaf))
        edges.extend(rng.sample(edges, min(4, 1 + i % 4)))
        start = rng.randrange(ring)
        endpoints = (cycle[start], cycle[(start + ring // 2) % ring])
        if i % 4 == 3:
            endpoints = (leaf, cycle[start])
        rng.shuffle(edges)
        return encode((ring + 2, len(edges)), *edges, endpoints)
    n = rng.randint(2, 6 + 2 * scale)
    labels = list(range(1, n + 1))
    rng.shuffle(labels)
    edges = []
    for j in range(1, n):
        parent = rng.randrange(j) if family == "trees_and_branches" else j - 1
        edges.append((labels[parent], labels[j]))
    if family == "parallel_paths":
        for j in range(max(1, n // 2)):
            if j % 2:
                edges.append(tuple(rng.sample(labels, 2)))
            else:
                edges.append(rng.choice(edges))
    rng.shuffle(edges)
    return encode((n, len(edges)), *edges, rng.sample(labels, 2))


GRAPH = Contract("Unused edges", "one integer count; parallel edges counted individually",
    {"tiny_multigraphs": "Exhaustive in a block of 120: all 20 connected 3-vertex labelled multigraphs with multiplicities 0..2 and all six ordered distinct terminal pairs. Select count=120 for the whole domain; a shorter prefix is a sample.",
     "parallel_paths": "Extend a connected chain with parallel edges and shortcuts, permuting labels and edge order.",
     "cycles_and_spokes": "Ring with optional hub shortcuts, alternate shortest paths, parallel edges and a leaf. Terminals may be opposite or off the cycle.",
     "trees_and_branches": "Random trees with independently selected endpoints and off-path branches.",
     "competing_routes": "Pairs on the same three internally disjoint routes: tied shortest routes, then move T by one edge so the previous detour becomes uniquely shortest. Use count_per_family=2 or more; scales 1..20, 21..40, 41..60, 61..80 and 81..100 give junction distances 3, 4, 5, 6 and 7 respectively.",
     "edge_copy_controls": "Groups of three: one tree, then equal numbers of extra copies of one edge on or off the terminal path. Scale 1..100 gives 5..104 vertices."},
    parse, make, integers(), oracle,
    ((b"3 3\n1 2\n1 2\n2 3\n1 3\n", b"0", b"1"),),
    group_sizes={"tiny_multigraphs": TINY_PERIOD, "edge_copy_controls": 3, "competing_routes": 2}, measure=graph_metrics)
