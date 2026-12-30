#!/usr/bin/env bash
# Cold start the stack three times from a down state and check egress-free boot.
set -uo pipefail
export MSYS_NO_PATHCONV=1
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_WIN="$(cygpath -w "$ROOT" 2>/dev/null || printf '%s' "$ROOT")"
COMPOSE=(docker compose -f "$ROOT_WIN/environment/compose.yaml" -p quillharbor)
mkdir -p "$ROOT/evidence/ac1"
python "$(cygpath -w "$ROOT/ops/coldboot.py")" "$ROOT_WIN"
