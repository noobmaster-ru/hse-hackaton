"""Replay four reviewed, deterministic C++ tasks on their first linked archive input."""

import argparse
import hashlib
import itertools
import json
import re
import tempfile
from collections import Counter
from pathlib import Path

from tricky_import import dump, lines


def oracle(problem, data):
    """Return a uniquely specified answer after checking the complete input grammar."""
    rows = data.decode("ascii").splitlines()
    tokens = [token for row in rows for token in row.split()]
    if problem == "atcoder:abc044_b":
        if len(rows) != 1 or len(tokens) != 1 or not 1 <= len(tokens[0]) <= 100 or not all("a" <= c <= "z" for c in tokens[0]):
            raise ValueError("invalid lowercase word")
        return "Yes" if all(n % 2 == 0 for n in Counter(tokens[0]).values()) else "No"
    if any(re.fullmatch(r"[+-]?[0-9]+", token) is None for token in tokens):
        raise ValueError("invalid integer")
    nums = [int(t) for t in tokens]
    if problem == "atcoder:abc042_a":
        if len(rows) != 1 or len(nums) != 3 or not all(1 <= n <= 10 for n in nums):
            raise ValueError("invalid syllable counts")
        return "YES" if sorted(nums) == [5,5,7] else "NO"
    if problem == "atcoder:abc097_b":
        if len(rows) != 1 or len(nums) != 1 or not 1 <= nums[0] <= 1000:
            raise ValueError("invalid perfect-power bound")
        x = nums[0]
        return str(max([1, *[b ** e for b in range(2, x+1) for e in range(2, 11) if b ** e <= x]]))
    if problem != "atcoder:abc100_d" or len(nums) < 2:
        raise ValueError("unsupported task or missing header")
    n,m,*values = nums
    if (not 1 <= n <= 1000 or not 0 <= m <= n or len(rows) != n+1
            or len(rows[0].split()) != 2 or any(len(row.split()) != 3 for row in rows[1:])
            or not all(abs(v)<=10**10 for v in values)):
        raise ValueError("invalid selection instance")
    vectors = list(zip(values[::3],values[1::3],values[2::3]))
    # L1(v) = max over all sign triples of their dot product with v.
    best = max(sum(sorted((sum(a*b for a,b in zip(sign,v)) for v in vectors),reverse=True)[:m])
               for sign in itertools.product((-1,1),repeat=3))
    return str(best)


def replay(source, out, project):
    import sys
    sys.path.insert(0, str(project))
    from v2.sandbox import Sandbox
    cfg = json.loads((project/"profile.json").read_bytes())
    sandbox = Sandbox(cfg)
    cfg["sandbox"]["image"] = sandbox.validator_runtime_id()
    sandbox = Sandbox(cfg)
    ids = {"C-trickybugs-p03326-sol_41-cpp", "C-trickybugs-p03352-sol_149-cpp",
           "C-trickybugs-p04012-sol_137-cpp","C-trickybugs-p04043-sol_113-cpp"}
    results, report = {}, []
    for line in (out/"cases.jsonl").read_bytes().splitlines():
        case = json.loads(line)
        if case["id"] not in ids:
            continue
        cex = case["counterexamples"][0]
        data = (source/cex["stdin_locator"]).read_bytes()
        expected = oracle(case["problem"]["canonical_id"], data)
        archived = (source/cex["expected_stdout_locator"]).read_bytes()
        assert archived.decode().split() == [expected], "independent oracle disagrees"
        actual = {}
        obs = {"case_id":case["id"],"stdin_sha256":hashlib.sha256(data).hexdigest(),"image":sandbox.image}
        for role in ("submission","reference"):
            path = source / case[role]["source_locator"]
            with tempfile.TemporaryDirectory() as tmp:
                r = sandbox.submit(path.read_text(), data, {}, tmp)
                obs[role] = {"status":r["status"],"source_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
                             "execution_count":r["execution_count"],"execute":r.get("execute")}
                if r["status"] == "normal":
                    raw = (Path(tmp)/"program.output").read_bytes()
                    actual[role] = raw.decode("ascii")
                    obs[role]["stdout"] = actual[role]
        report.append(obs)
        if set(actual) == {"submission","reference"} and actual["reference"].split() == [expected] and actual["submission"].split() != [expected]:
            results[case["id"]] = {"stdin_sha256":obs["stdin_sha256"],"actual_stdout":actual["submission"],
                    "expected_stdout":archived.decode("ascii"),"failure_mode":"WA","input_validity_status":"validated",
                    "comparison_method":"single_token_checked_by_task_specific_oracle","expected_output_status":"independent_oracle",
                    "verification_status":"locally_reproduced",
                    "runtime_config":{"image":sandbox.image,"language":"GNU C++17","limits":cfg["sandbox"]}}
    if len(report) != len(ids):
        raise RuntimeError("Expected four split-approved replay candidates")
    dump(out/"replays.json",results)
    lines(out/"replay_audit.jsonl",report)
    print("TrickyBugs replayed",len(report),"confirmed mismatches",len(results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for param in ("source","output","project"):
        parser.add_argument(param,type=Path)
    a = parser.parse_args()
    replay(a.source,a.output,a.project)
