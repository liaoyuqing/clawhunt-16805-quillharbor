#!/usr/bin/env bash
# docker compose wrapper. Usage: bash ops/stack.sh <compose args...>
set -uo pipefail
export MSYS_NO_PATHCONV=1
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_WIN="$(cygpath -w "$ROOT" 2>/dev/null || printf '%s' "$ROOT")"
exec docker compose -f "$ROOT_WIN/environment/compose.yaml" -p quillharbor "$@"
