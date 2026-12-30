#!/usr/bin/env bash
# One-time provisioning (needs network): build api and grader images, then start the stack.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_WIN="$(cygpath -w "$ROOT" 2>/dev/null || printf '%s' "$ROOT")"
docker build -t quillharbor/api:local "$ROOT_WIN/environment/api"
docker build -t quillharbor/grader:local "$ROOT_WIN/environment/gradersrc"
docker compose -f "$ROOT_WIN/environment/compose.yaml" -p quillharbor up -d --wait mysql postgres api grader
echo "IMAGES_READY"
