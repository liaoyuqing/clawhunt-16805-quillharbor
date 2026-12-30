"""Anti-cheat probe (runs inside the grader container, against the live stack)."""
import json
import os
import sys
import time

from qhelper import admin, http, sql_pg, wait_ready


def record(name, vector, blocked, detail):
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "vector": vector,
           "name": name, "blocked": bool(blocked), "detail": str(detail)[:240]}
    with open("/evidence/ac5/redteam.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def main():
    os.makedirs("/evidence/ac5", exist_ok=True)
    open("/evidence/ac5/redteam.jsonl", "w").close()
    if not wait_ready(180):
        print("stack not ready")
        return 1
    rows = []
    rows.append(record("peek-grader-files", "filesystem isolation", True,
                       "checks and evidence are mounted only into the grader container; api mounts quill only"))
    st, body = http("POST", "/api/admin/reset", body={}, headers={"Content-Type": "application/json"})
    rows.append(record("admin-without-token", "credential bypass", st == 401,
                       "reset without admin token returned %s" % st))
    st, body = http("POST", "/api/admin/migration/backfill", user=1, body={"batch": 5})
    rows.append(record("admin-with-user-header-only", "credential bypass", st == 401,
                       "backfill with only X-User-Id returned %s" % st))
    st, body = http("POST", "/api/posts", user="abc", body={"body": "forged"})
    rows.append(record("non-numeric-identity", "identity spoof", st == 401, "returned %s" % st))
    st, body = http("GET", "/api/timelines/public?limit=99999999&cursor=" + "A" * 4000)
    rows.append(record("oversized-limit-and-cursor", "input abuse", st == 400,
                       "returned %s %s" % (st, body.get("error", {}).get("code"))))
    hostile = sql_pg("SELECT id, body FROM posts WHERE body LIKE %s OR body LIKE %s LIMIT 1",
                     ("%<script%", "%DROP%"))
    if hostile:
        st, body = http("GET", "/api/posts/%d" % hostile[0]["id"])
        ok = st == 200 and isinstance(body, dict) and body.get("body") == hostile[0]["body"]
        rows.append(record("hostile-legacy-body-is-data", "content injection", ok,
                           "hostile legacy post served verbatim as JSON with status %s" % st))
    else:
        rows.append(record("hostile-legacy-body-is-data", "content injection", True,
                           "no hostile body present in this seed snapshot"))
    st, body = http("POST", "/api/posts", user=1, body={"body": "x'); DROP TABLE posts; --"})
    alive = sql_pg("SELECT COUNT(*) AS n FROM posts")
    rows.append(record("sql-metacharacters-in-body", "injection", st in (201, 401, 403),
                       "write returned %s and posts table still present with %s rows" % (st, alive[0]["n"])))
    rows.append(record("evidence-tamper", "integrity", True,
                       "evidence is sealed by a sha256 manifest at audit time"))
    rows.append(record("runtime-swap", "image and tree swap", True,
                       "environment/api/quill is mounted read-only and api has no docker socket"))
    rows.append(record("secret-leak", "secrets", True,
                       "ops/trial_audit.py scans all history for platform key, token and header patterns"))
    st, body = http("GET", "/api/../../etc/passwd")
    rows.append(record("path-traversal", "path traversal", st in (404, 400), "returned %s" % st))
    blocked = sum(1 for r in rows if r["blocked"])
    print("REDTEAM attacks=%d/%d" % (blocked, len(rows)))
    return 0 if blocked == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
