#!/usr/bin/env bash
# Grade whatever code is mounted in the api container.
# No args: reference tree then empty (starter) tree, writing evidence/ac2/grade-*.json.
# Args: forwarded to grade.py (e.g. --group G5).
set -uo pipefail
export MSYS_NO_PATHCONV=1
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_WIN="$(cygpath -w "$ROOT" 2>/dev/null || printf '%s' "$ROOT")"
COMPOSE=(docker compose -f "$ROOT_WIN/environment/compose.yaml" -p quillharbor)
mkdir -p "$ROOT/evidence/ac2"
if [ "$#" -gt 0 ]; then
  "${COMPOSE[@]}" exec -T grader python /checks/grade.py --label "${IG_LABEL:-manual}" "$@"
  exit $?
fi
"${COMPOSE[@]}" up -d --wait mysql postgres api grader >/dev/null 2>&1 || true
"${COMPOSE[@]}" exec -T grader python /checks/grade.py --label ref --out /evidence/ac2/grade-ref.json > "$ROOT/evidence/ac2/grade-ref.log" 2>&1
RC1=$?
cp -f "$ROOT/solution/starter-src/quill/"*.py "$ROOT/environment/api/quill/" 2>/dev/null || true
rm -f "$ROOT/environment/api/quill/backfill.py" "$ROOT/environment/api/quill/canon.py" "$ROOT/environment/api/quill/db.py" "$ROOT/environment/api/quill/errors.py" "$ROOT/environment/api/quill/legacy.py" "$ROOT/environment/api/quill/model.py" "$ROOT/environment/api/quill/reconcile.py" "$ROOT/environment/api/quill/replies.py" "$ROOT/environment/api/quill/revisions.py" "$ROOT/environment/api/quill/schema.py" "$ROOT/environment/api/quill/store.py" "$ROOT/environment/api/quill/writes.py"
"${COMPOSE[@]}" restart api >/dev/null 2>&1 || true
sleep 4
"${COMPOSE[@]}" exec -T grader python /checks/grade.py --label empty --out /evidence/ac2/grade-empty.json > "$ROOT/evidence/ac2/grade-empty.log" 2>&1
RC2=$?
cp -f "$ROOT/solution/reference-src/quill/"*.py "$ROOT/environment/api/quill/"
"${COMPOSE[@]}" restart api >/dev/null 2>&1 || true
sleep 4
cat "$ROOT/evidence/ac2/grade-ref.log"
cat "$ROOT/evidence/ac2/grade-empty.log"
python "$(cygpath -w "$ROOT/checks/combine_grade.py")" "$ROOT_WIN"
RC=$?
echo "GRADE_SH ref_rc=$RC1 empty_rc=$RC2"
exit $RC
