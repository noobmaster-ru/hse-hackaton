#!/bin/sh
set -eu
umask 077
project_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
if [ -s /etc/codehacker/openrouter.key ]; then
    OPENROUTER_API_KEY=$(cat /etc/codehacker/openrouter.key)
    export OPENROUTER_API_KEY
fi
if [ -r "$project_dir/deploy/load-tracing-env.sh" ]; then
    . "$project_dir/deploy/load-tracing-env.sh"
fi
module=v2
if [ "${1:-}" = "--collect" ]; then
    shift
    module=v2.collector
fi
PYTHONPATH="$project_dir" exec python3 -m "$module" "$@"
