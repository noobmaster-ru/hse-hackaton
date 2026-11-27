#!/bin/sh
set -eu
umask 077
project_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
. "$project_dir/deploy/load-tracing-env.sh"
PYTHONPATH="$project_dir" exec python3 -m v2.baseline "$@"
