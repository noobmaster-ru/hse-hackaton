#!/bin/bash
set -eu
cd "$(dirname "$0")"
umask 077
work="$PWD"
run_task(){
  local name="$1" t="$1" rc=0 dir="$PWD"
  if [ "$name" = cpp20 ]; then t=2; dir="$PWD/cpp20"; fi
  cd "$dir"
  "$work/hse-agent-v3/run-harness.sh" --tasks "$t" --dataset "$dir/problems" --llm openrouter-coder-next --config "$dir/config.json" --runs-dir "$dir/out/$t" --max-calls 100 --max-cases-per-task 450 --task-seconds 1800 > "task-$t.log" 2>&1 || rc=$?
  echo "$rc" > "task-$t.exit"
  python3 "$work/independent.py" "$t" > "audit-$t.log" 2>&1 && touch "audit-$t.done" || touch "audit-$t.error"
}
export work
export -f run_task
printf '%s\n' 1 2 3 4 5 cpp20 | xargs -P 3 -n 1 bash -c 'run_task "$0"'
date -u > finished
