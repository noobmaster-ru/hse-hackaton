#!/bin/sh
set -eu
umask 077
project_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
if [ ! -s /etc/codehacker/openrouter.key ]; then
    echo "OpenRouter credential file is unavailable" >&2
    exit 2
fi
OPENROUTER_API_KEY=$(cat /etc/codehacker/openrouter.key)
export OPENROUTER_API_KEY
if [ -r "$project_dir/deploy/load-tracing-env.sh" ]; then
    . "$project_dir/deploy/load-tracing-env.sh"
fi
module=v2
if [ "${1:-}" = "--collect" ]; then
    shift
    module=v2.collector
fi
PYTHONPATH="$project_dir" exec python3 -m "$module" "$@"
