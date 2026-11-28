"""Run production hybrid retrieval with an empty profile, entirely on the dataset host."""
import hashlib
import json
from pathlib import Path
import re
import sys

from v2.knowledge import KnowledgeIndex
from v2.pipeline import check_config


def run(problems, cfg):
    index = KnowledgeIndex(cfg["knowledge"])
    rows = []
    for task in range(1, 11):
        root = problems / str(task)
        statement = (root / "statement.md").read_text()
        title = re.search(r"^# (.+)$", statement, re.M)[1]
        for variant in range(1, 6):
            name = f"{task}-{variant}"
            path, = root.glob(name + ".*")
            source = path.read_text()
            target = {"title": title}
            ranking = index.retrieve({}, statement, source, target)
            shown = set()
            bundles = []
            for n in range(1, cfg["generation"]["max_rounds"] + 1):
                bundle = index.bundle(ranking, shown, n)
                shown.update(bundle["pattern_ids"])
                bundles.append({k:bundle[k] for k in ("pattern_ids","case_ids","recipe_ids","bytes","truncated")})
            strict = index.target_status(statement, source, {**target,"strict_benchmark":True})
            rows.append({"pair":name, "task":task, "title":title, "language":path.suffix[1:],
                         "source_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
                         "statement_sha256":hashlib.sha256((root/"statement.md").read_bytes()).hexdigest(),
                         "profile_status":"raw_fallback", "ranking":[{k:r[k] for k in ("pattern_id","score","components")} for r in ranking["ranking"]],
                         "rounds":bundles, "excluded_counts":ranking["excluded_counts"],
                         "strict_eligible_patterns":strict["eligible_patterns"], "warnings":ranking["warnings"]})
    return {"snapshot":index.metadata,"settings":cfg["knowledge"],"rows":rows}


if __name__ == "__main__":
    config = check_config(json.loads(Path("profile-trickybugs.json").read_bytes()))
    print(json.dumps(run(Path(sys.argv[1]), config), ensure_ascii=False, indent=2))
