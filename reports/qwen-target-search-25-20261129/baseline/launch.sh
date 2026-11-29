#!/bin/bash
set -eu
cd "$(dirname "$0")"
umask 077
run_task() {
  local t="$1" rc=0
  ./hse-agent-v3/run-harness.sh --tasks "$t" --dataset "$PWD/problems" --llm openrouter-coder-next --config "$PWD/config.json" --runs-dir "$PWD/out/$t" --max-calls 20 --max-cases-per-task 120 --task-seconds 420 > "task-$t.log" 2>&1 || rc=$?
  echo "$rc" > "task-$t.exit"
}
export -f run_task
printf '%s\n' 1 2 3 4 5 | xargs -P 3 -n 1 bash -c 'run_task "$0"'
date -u > finished
