"""Multigraphs with explicit edge multiplicity and independent BFS distances."""
from collections import deque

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


def make(family, rng, i, scale):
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
    {"parallel_paths": "Extend a connected chain with parallel edges and shortcuts, permuting labels and edge order.",
     "trees_and_branches": "Random trees with independently selected endpoints and off-path branches."},
    parse, make, integers(), oracle,
    ((b"3 3\n1 2\n1 2\n2 3\n1 3\n", b"0", b"1"),))
