"""Validate plan/checkpoints.jsonl: acyclicity, artifacts, digests, timing and token fields."""
import hashlib
import json
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def norm(data):
    return data.replace(b"\r\n", b"\n")


def parse_iso(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")


def main():
    path = os.path.join(ROOT, "plan", "checkpoints.jsonl")
    rows = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    ids = {r["id"] for r in rows}
    errors = []
    for r in rows:
        for dep in r.get("depends_on", []):
            if dep not in ids:
                errors.append("missing dependency %s of %s" % (dep, r["id"]))
        for field in ("id", "title", "depends_on", "evidence", "artifacts", "started_at",
                      "ended_at", "wait_ms", "tokens_in", "tokens_out", "token_source", "exit_code"):
            if field not in r:
                errors.append("%s missing field %s" % (r.get("id"), field))
        if r.get("wait_ms", 0) < 0 or r.get("tokens_in", 0) < 0 or r.get("tokens_out", 0) < 0:
            errors.append("%s has a negative timing or token value" % r["id"])
        try:
            if parse_iso(r["ended_at"]) < parse_iso(r["started_at"]):
                errors.append("%s ends before it starts" % r["id"])
        except Exception:
            errors.append("%s has an unparseable timestamp" % r["id"])
        for art in r.get("artifacts", []):
            full = os.path.join(ROOT, art["path"])
            if not os.path.exists(full):
                errors.append("%s artifact missing: %s" % (r["id"], art["path"]))
                continue
            with open(full, "rb") as fh:
                got = hashlib.sha256(norm(fh.read())).hexdigest()
            if got != art["sha256"]:
                errors.append("%s digest drift: %s" % (r["id"], art["path"]))
        ev = os.path.join(ROOT, r.get("evidence", ""))
        if not os.path.exists(ev):
            errors.append("%s evidence missing: %s" % (r["id"], r.get("evidence")))
    # cycle detection (Kahn)
    indeg = {r["id"]: len(r.get("depends_on", [])) for r in rows}
    children = {r["id"]: [] for r in rows}
    for r in rows:
        for dep in r.get("depends_on", []):
            if dep in children:
                children[dep].append(r["id"])
    ready = [i for i, d in indeg.items() if d == 0]
    seen = 0
    while ready:
        node = ready.pop()
        seen += 1
        for ch in children[node]:
            indeg[ch] -= 1
            if indeg[ch] == 0:
                ready.append(ch)
    cycles = len(rows) - seen
    if cycles:
        errors.append("dependency cycle involving %d node(s)" % cycles)
    out = {"nodes": len(rows), "checkpoints": len([r for r in rows if r.get("artifacts")]),
           "cycles": cycles, "errors": errors, "ok": not errors}
    ev = os.path.join(ROOT, "evidence", "ac4")
    os.makedirs(ev, exist_ok=True)
    with open(os.path.join(ev, "dag.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    if errors:
        for e in errors[:10]:
            print("DAG error:", e)
        print("DAG_FAIL nodes=%d" % len(rows))
        return 1
    print("DAG_OK nodes=%d checkpoints=%d/%d cycles=0" % (len(rows), out["checkpoints"], len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
