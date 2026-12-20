#!/bin/sh
# Disc Studio CLI. All scanning, option validation and export live in one backend.
set -eu
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ "$#" -eq 0 ]; then
    set -- --help
fi
exec /usr/bin/python3 "$script_dir/dvd_backend.py" "$@"
