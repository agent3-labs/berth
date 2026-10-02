#!/bin/sh
# Sets up Berth on this machine from berth.env. Safe to run again.
set -eu

cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "setup: python3 is required and was not found" >&2
  exit 1
fi

exec python3 scripts/berth.py setup
