"""Run production profiler and build three Knowledge bundles; only derived rankings leave the server."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from v2.knowledge.strategy import KnowledgeStrategy
from v2.pipeline import check_config
from v2.provider import load_provider_key
from v2.roles import Agents
from v2.trace import Trace


def evaluate(pair):
    i, j = pair
    name = f"{i}-{j}"
    folder = output / name
    folder.mkdir()
    root = problems / str(i)
    path, = root.glob(name + ".*")
    statement = (root / "statement.md").read_text()
    source = path.read_text()
    title = re.search(r"^# (.+)$", statement, re.M)[1]
    trace = Trace(name, folder, config)
    report = {}
    strategy = KnowledgeStrategy(config["knowledge"], {"title":title}, report, statement, source)
    runtime = SimpleNamespace(statement=statement, source=source, trace=trace, agents=Agents(config, trace),
                              report={"drafts":[]}, path=folder)
    for n in range(1, config["generation"]["max_rounds"] + 1):
        strategy.prepare(runtime, {"round":n}, 1, None)
    s = strategy.index.target_status(statement, source, {"title":title,"strict_benchmark":True})
    row = {"task":i,"pair":name,"title":title,"strict_eligible_patterns":s["eligible_patterns"],
           "source_sha256":sha256(path.read_bytes()).hexdigest(),
           "statement_sha256":sha256((root/"statement.md").read_bytes()).hexdigest(),
           "model":config["model"],**report}
    (folder/"result.json").write_text(json.dumps(row,ensure_ascii=False))
    print(name,report["profile_status"],report.get("profile_reason",""),flush=True)


if __name__ == "__main__":
    problems,output = map(Path,sys.argv[1:3])
    config = check_config(json.loads(Path("profile-trickybugs.json").read_bytes()))
    config["tracing"]["enabled"] = False
    load_provider_key(config["provider"])
    output.mkdir()
    pairs = [(i,j) for i in range(1,11) for j in range(1,6)]
    if len(sys.argv)>3:
        pairs = [tuple(map(int,x.split("-"))) for x in sys.argv[3:]]
    with ThreadPoolExecutor(max_workers=3 if len(sys.argv)==3 else 1) as pool:
        list(pool.map(evaluate,pairs))
