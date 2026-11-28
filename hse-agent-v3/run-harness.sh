#!/bin/sh
set -eu
project=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 -I "$project/harness_cli.py" "$@"
