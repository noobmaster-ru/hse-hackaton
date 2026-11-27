#!/bin/sh
set -eu
umask 077
project_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
if [ -r "$project_dir/deploy/load-tracing-env.sh" ]; then
    . "$project_dir/deploy/load-tracing-env.sh"
fi
PYTHONPATH="$project_dir" exec python3 -m v2 "$@"
