"""Simple polygons and integer point containment with explicit boundary ambiguity."""
from .common import Ambiguous, Contract, encode, numbers, require, rows


def cross(a, b, p):
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def between(a, b, p):
    return all(min(lo, hi) <= v <= max(lo, hi) for lo, hi, v in zip(a, b, p))


def intersects(a, b, c, d):
    x, y, z, w = cross(a, b, c), cross(a, b, d), cross(c, d, a), cross(c, d, b)
    return (x * y < 0 and z * w < 0
            or x == 0 and between(a, b, c) or y == 0 and between(a, b, d)
            or z == 0 and between(c, d, a) or w == 0 and between(c, d, b))


def parse(raw):
    lines = rows(raw)
    n, x, y = numbers(lines[0], 3)
    # Bounded search subdomain: exact quadratic simplicity validation.
    require(3 <= n <= 256, "outside the supported simple polygon domain of 3..256 vertices")
    require(max(abs(x), abs(y)) <= 10000 and len(lines) == n + 1, "invalid polygon header")
    vertices = [numbers(line, 2, -10000, 10000) for line in lines[1:]]
    require(len(set(vertices)) == n, "repeated vertex")
    edges = list(zip(vertices, vertices[1:] + vertices[:1]))
    for i, (a, b) in enumerate(edges):
        c = vertices[(i + 2) % n]
        if cross(a, b, c) == 0:
            require(between(a, c, b), "overlapping adjacent edges")
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            require(not intersects(a, b, *edges[j]), "self-intersecting polygon")
    return edges, (x, y)


def oracle(case):
    edges, point = case
    inside = False
    for a, b in edges:
        sign = cross(a, b, point)
        if sign == 0 and between(a, b, point):
            raise Ambiguous("statement does not specify membership on the boundary")
        if (a[1] > point[1]) != (b[1] > point[1]):
            if (sign > 0) == (b[1] > a[1]):
                inside = not inside
    return b"YES" if inside else b"NO"


def decode(case, raw):
    answer = raw.strip()
    require(answer in (b"YES", b"NO"), "expected exactly YES or NO")
    return answer


def lattice_sliver(rng, i, scale):
    # AB=(2q+1,2q-1). The adjacent integer queries on its two sides
    # have signed determinants +1 and -1. Both lie between its endpoints.
    q = rng.randint(4, min(9980, 5 + scale * scale))
    width = rng.randint(2, 5)
    end = (2*q + 1, 2*q - 1)
    vertices = [(0, 0), end, (end[0] - width, end[1] + width), (-width, width)]
    query = ((q+1, q), (q, q-1), (end[0]-1, end[1]), (end[0]+1, end[1]))[i % 4]

    # Also vary the direction of crossing and traversal while staying within
    # the coordinate bounds. The second pair lies on an endpoint's row.
    sx, sy = rng.choice((-1, 1)), rng.choice((-1, 1))
    dx, dy = rng.randint(-10, 10), rng.randint(-10, 10)
    def transform(point):
        return (sx * (point[0]-q) + dx, sy * (point[1]-q) + dy)
    if rng.randrange(2):
        vertices.reverse()
    return encode((4, *transform(query)), *(transform(vertex) for vertex in vertices))


def build(family, rng, i, scale):
    if family == "lattice_slivers":
        return lattice_sliver(rng, i, scale)
    a, b = rng.randint(4, 6 + scale), rng.randint(4, 6 + scale)
    if family == "vertex_neighborhoods":
        # A rotated square has no horizontal sides. The five query positions
        # distinguish a vertex, a side midpoint, the interior and the exterior.
        radius = 2 * a
        vertices = [(0, -radius), (radius, 0), (0, radius), (-radius, 0)]
        x, y = ((0, -radius), (0, 1-radius), (0, -radius-1), (a, -a), (1, 0))[i % 5]
        dx, dy = rng.randint(-500, 500), rng.randint(-500, 500)
        if rng.randrange(2):
            vertices.reverse()
        return encode((4, x + dx, y + dy), *((vx + dx, vy + dy) for vx, vy in vertices))
    vertices = [(0, 0), (a, 0), (0, b)]
    if family == "concave_shapes":
        vertices = [(0, 0), (a, 0), (a, b), (a//2, b//2), (0, b)]
    if i % 2:
        vertices.reverse()
    start = rng.randrange(len(vertices))
    vertices = vertices[start:] + vertices[:start]
    px = rng.randint(-2, a + 2)
    py = rng.choice((rng.randint(-2, b + 2), rng.choice(vertices)[1]))
    dx, dy = rng.randint(-500, 500), rng.randint(-500, 500)
    return encode((len(vertices), px + dx, py + dy), *((x + dx, y + dy) for x, y in vertices))


POLYGON = Contract("Point in polygon", "YES or NO; boundary-only results are inconclusive",
    {"lattice_slivers": "Strict integer-lattice controls in groups of four: either side of a sloped edge at determinant one, then inside/outside controls on an endpoint row. Scale increases the coordinate span.",
     "translated_triangles": "Triangles, both orientations, query rows through vertices and off the boundary.",
     "vertex_neighborhoods": "Compare boundary vertices and sloped edges to strict interior/exterior controls on translated simple polygons. Boundary verdict is inconclusive.",
     "concave_shapes": "Simple concave polygons with translated coordinates and rotated or reversed traversal."},
    parse, build, decode, oracle,
    ((b"3 1 1\n0 0\n5 0\n0 5\n", b"YES\n", b"NO"),), group_sizes={"vertex_neighborhoods": 5, "lattice_slivers": 4})
