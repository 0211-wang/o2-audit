#!/bin/sh
set -eu
if [ "${1:-}" = "/app/run.sh" ] || [ "${1:-}" = "./run.sh" ] || [ "${1:-}" = "run.sh" ]; then
  shift
fi
cd "$(dirname "$0")"
exec "${PYTHON:-python3}" -B app.py "$@"
