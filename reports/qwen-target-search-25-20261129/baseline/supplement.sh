#!/bin/bash
set -eu
cd "$(dirname "$0")"
umask 077
mkdir -p cpp20/image cpp20/problems/2
cp problems/2/{statement.md,2-correct.cpp,2-5.cpp} cpp20/problems/2/
sed -e 's/-std=gnu++17/-std=gnu++20/' hse-agent-v3/sandbox/worker.py > cpp20/image/worker.py
cat > cpp20/image/Dockerfile <<'DOCKER'
FROM hse-agent-v3:1
COPY worker.py /opt/worker.py
DOCKER
tag="hse-agent-v3:$(basename "$PWD" | tr '[:upper:]' '[:lower:]')-cpp20"
docker build --network none -q -t "$tag" cpp20/image
python3 - "$tag" <<'PY'
from pathlib import Path
import json,sys
cfg=json.loads(Path('config.json').read_text())
cfg['sandbox']={'image':sys.argv[1]}
Path('cpp20/config.json').write_text(json.dumps(cfg))
PY
cd cpp20
../hse-agent-v3/run-harness.sh --dataset "$PWD/problems" --tasks 2 --llm openrouter-coder-next --config "$PWD/config.json" --runs-dir "$PWD/out/2" --max-calls 20 --max-cases-per-task 120 --task-seconds 300 > task-2.log 2>&1 || echo "check result status"
ln -s ../hse-agent-v3 hse-agent-v3
PYTHONPATH=.. python3 ../independent.py 2 > independent.log 2>&1
date -u > finished
