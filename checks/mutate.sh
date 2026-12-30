#!/usr/bin/env bash
# Validate and run the mutant matrix against the live stack.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_WIN="$(cygpath -w "$ROOT" 2>/dev/null || printf '%s' "$ROOT")"
python "$ROOT_WIN/checks/mutate.py" "$@"
