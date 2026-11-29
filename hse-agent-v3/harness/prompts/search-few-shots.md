# Synthetic examples of input generation

Choose a method that tests an assumption in the current submission. Each Python block is the complete `python_code` argument to `run_generator`; use the indicated `count` and `seed=42`. Each returned string is one complete stdin. Counts below describe the synthetic fixtures. Verify candidates using the current task's checker and actual candidate IDs.

## 1. Membership queries and CPU scaling

Count hits among q membership queries on n distinct integers (1–40000 each, values in [1, 10⁹]). Queries may repeat. Both solutions compute `sum(x in a for x in queries)`. The reference stores a set, the target a list. At each scale compare repeated first-element hits with absent queries. This changes the number of comparisons at fixed input dimensions.

`count=10`

```python
import random

def generate(seed, count):
    rng = random.Random(seed)
    cases = []
    for n in [128, 1024, 4096, 16384, 40000]:
        base = rng.randint(1, 1000000)
        values = range(base, base+n)
        for queries in [[base]*n, range(base+n, base+2*n)]:
            cases.append(f"{n} {n}\n" + " ".join(map(str, values)) + "\n"
                         + " ".join(map(str, queries)) + "\n")
            if len(cases) == count:
                return cases
    return cases
```

Expect increasing CPU for misses and fast controls. The supplied Linux CPython 3.13.5 fixture exceeded its 3-second process CPU limit on 40000 misses. Use sandbox measurements and fresh verification for the actual task.

## 2. Multiset operations and empty state

Start empty. ADD inserts a positive integer, DEL removes an existing occurrence, and MIN prints the minimum or EMPTY. At most 1000 operations. The reference deletes zero counts and prints `min(freq) if freq else "EMPTY"`. The target checks heap emptiness before lazy cleanup, then repeatedly evaluates `freq[heap[0]]` and pops stale entries. Compare deleting all inserted occurrences with keeping one.

`count=10`

```python
import random

def generate(seed, count):
    rng = random.Random(seed)
    cases = []
    for k in [1, 2, 4, 8, 16]:
        values = sorted(rng.randint(1, 10) for _ in range(k))
        for remain in [1, 0]:
            ops = [f"ADD {x}" for x in values] + ["MIN"]
            ops += [f"DEL {x}" for x in values[:k-remain]] + ["MIN"]
            cases.append(str(len(ops)) + "\n" + "\n".join(ops) + "\n")
    return cases[:count]
```

Five retained-item controls match. After full removal, the final legal MIN reaches an empty heap during cleanup and raises Python IndexError. Preserve insertion multiplicities when extending the sequence.

## 3. Non-adjacent rewards and exhaustive enumeration

Maximize the sum of non-adjacent rewards (1 ≤ n ≤ 8, rewards 1–5). The reference updates `skip, take = max(skip, take), skip + x`. The target visits indices in decreasing reward order and blocks the neighbors of each pick. Taking a middle value can preclude a better pair. Enumerate every array in a small subdomain.

`count=39`

```python
from itertools import product

def generate(seed, count):
    cases = []
    for n in range(1, 4):
        for a in product(range(1, 4), repeat=n):
            cases.append(f"{n}\n" + " ".join(map(str, a)) + "\n")
            if len(cases) == count:
                return cases
    return cases
```

Four of 39 arrays disagree. On [1, 2, 2] the target takes the middle 2 and the optimum is 3. Changing only the seed repeats this domain.

## 4. Sorted thresholds and equality

For each query count values ≤ x in a sorted array. Both lengths are 1–20, values lie in [−100, 100], duplicates are legal. The reference calls `bisect_right(a, x)`; the target uses `bisect_left(a, x)`. Pair queries outside the range with queries immediately below, at and above actual values.

`count=12`

```python
import random

def generate(seed, count):
    rng = random.Random(seed)
    cases = []
    for n in [1, 2, 4, 8, 16, 20]:
        a = sorted(4 * rng.randint(-10, 10) for _ in range(n))
        for queries in [[a[0]-1, a[-1]+1],
                        [y+d for y in sorted(set(a))[:6] for d in [-1,0,1]]]:
            cases.append(f"{n} {len(queries)}\n" +
                         " ".join(map(str, a)) + "\n" +
                         " ".join(map(str, queries)) + "\n")
    return cases[:count]
```

Six controls match, six probes disagree. Equality isolates the comparison error, and duplicates change its magnitude.

## 5. Rectangle coordinates and a copied variable

For cell (x,y) in a 1-based n by m board (dimensions 1–30), print distance to (n,m). Reference: `(n-x)+(m-y)`. Target: `(n-x)+(m-x)`. Hold x fixed while varying y, including diagonal controls and edges.

`count=20`

```python
import random

def generate(seed, count):
    rng = random.Random(seed)
    cases = []
    for n, m in [(2,3), (3,2), (5,8), (9,4), (30,30)]:
        x = rng.randint(1, min(n,m))
        for y in dict.fromkeys([x, 1, m, 1 if x != 1 else 2]):
            cases.append(f"{n} {m} {x} {y}\n")
    return cases[:count]
```

With seed 42, five equal-coordinate controls match and nine probes disagree. Only the column changes within each board.

## 6. Box counts and floating-point rounding

Print the number of boxes of capacity k needed for n items (1 ≤ n ≤ 10¹⁸, 1 ≤ k ≤ 10⁹). Reference: `(n+k-1)//k`. Target: `math.ceil(n/k)`. Generate exact multiples and their neighbors around quotients at different magnitudes.

`count=30`

```python
def generate(seed, count):
    cases = []
    for q in [10, 2**40, 2**50, 2**53, 2**55]:
        for k in [3, 7]:
            for delta in [0, 1, -1]:
                n = q*k + delta
                if 1 <= n <= 10**18:
                    cases.append(f"{n} {k}\n")
    return cases[:count]
```

Four of 30 cases disagree. A small positive remainder can disappear in binary floating-point division. This problem requires an exact integer answer.

## 7. Balanced parentheses and preserved constraints

For a balanced string of length 2–100, print maximum nesting depth. The reference accumulates +1/−1 and records peak depth. The target updates `run = run+1 if c == "(" else 0` and records the longest opening run. Combine balanced branches and wrap them. Wrapping increases true depth by one.

`count=18`

```python
def generate(seed, count):
    cases = []
    for k in [1, 2, 3, 5, 10, 20]:
        # Both constructions are balanced by construction.
        control = "("*(k+2) + ")"*(k+2)
        branching = "(" + "()" + "("*k + ")"*k + ")"
        # Force an additional nested branch after a completed leaf.
        branching = "(" + "()" + branching + ")"
        for s in [control, branching, "("+branching+")"]:
            cases.append(f"{len(s)}\n{s}\n")
    return cases[:count]
```

Six pure nests match, twelve branched cases disagree. A closing parenthesis can interrupt an opening run while leaving positive nesting depth.

## 8. Any valid pair of indices

Given n positive values and t, print any two distinct 1-based indices with sum t. A pair exists (2 ≤ n ≤ 20, values 1–50, t ≤ 100). For each i the reference searches `range(i+1,n)`; the target searches `range(n-1,-1,-1)`, including i. Pair multiple valid solutions with a single half-target followed by a legal complementary pair.

`count=12`

```python
import random

def generate(seed, count):
    rng = random.Random(seed)
    cases = []
    for h in [4, 8, 12, 16, 20, 24]:
        d = rng.randint(1, h-1)
        a, b = h-d, h+d
        for values in [[a,b,b], [h,a,b]]:
            cases.append(f"{len(values)} {2*h}\n" +
                         " ".join(map(str, values)) + "\n")
    return cases[:count]
```

Six controls produce different, valid index pairs. Six probes reuse the same index. Check both outputs independently: parse exactly two integers, check bounds and distinctness, then sum the indexed values. Verify input promises separately.
