#!/usr/bin/env bash
# Build the dataset if missing, then serve. Usage: ./run.sh
set -e
cd "$(dirname "$0")"
[ -f data/typeahead.db ] || python3 scripts/load_data.py
exec python3 -m app.server
