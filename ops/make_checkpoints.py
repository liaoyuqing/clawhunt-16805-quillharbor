"""Build plan/checkpoints.jsonl from the artifact tree (deterministic digesting)."""
import hashlib
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NODES = [
    ("M0", "frozen legacy reference and synthetic seed", [],
     ["environment/legacy/schema.sql", "environment/legacy/README.md", "environment/legacy/lib.php",
      "environment/legacy/index.php", "environment/seed/legacy.sql", "environment/seed/generate_seed.py",
      "environment/seed/edge_cases.json"], "evidence/ac1/boot.json"),
    ("M1", "target service skeleton, schema and dual-write legacy mirror", ["M0"],
     ["solution/reference-src/quill/schema.py", "solution/reference-src/quill/legacy.py",
      "solution/reference-src/quill/writes.py", "environment/compose.yaml",
      "environment/api/Dockerfile", "environment/api/requirements.txt"], "evidence/ac2/grade-ref.json"),
    ("M2", "canonical model library (text, time, PHP meta, graph, tags, mentions)", ["M0"],
     ["solution/reference-src/quill/canon.py", "solution/reference-src/quill/model.py",
      "solution/reference-src/quill/store.py", "solution/reference-src/quill/errors.py"],
     "evidence/ac2/grade-ref.json"),
    ("M3", "backfill runner with checkpointed progress and full-scan verdict", ["M0", "M1", "M2"],
     ["solution/reference-src/quill/backfill.py", "solution/reference-src/quill/reconcile.py"],
     "evidence/ac2/grade-ref.json"),
    ("M4", "HTTP API, identity and migration control", ["M1", "M2", "M3"],
     ["solution/reference-src/quill/app.py", "solution/reference-src/quill/replies.py",
      "solution/reference-src/quill/revisions.py", "solution/reference-src/quill/__main__.py",
      "solution/reference-src/quill/config.py", "solution/starter-src/quill/app.py"],
     "evidence/ac2/grade-ref.json"),
    ("M5", "black-box grader: six groups over HTTP + real PostgreSQL/MySQL", ["M0", "M4"],
     ["checks/grade.py", "checks/expected.py", "checks/qhelper.py", "checks/g1.py", "checks/g2.py"],
     "evidence/ac2/grade.json"),
    ("M6", "mutation matrix: compile, swap, grade, kill", ["M5"],
     ["checks/mutate.py", "checks/mutants.py", "mutants/manifest.json"], "evidence/ac3/summary.json"),
    ("M7", "model trial and anti-cheat audit", ["M4", "M5"],
     ["ops/trial_audit.py", "ops/finish_trial.py", "checks/redteam_probe.py"],
     "evidence/ac5/audit.json"),
    ("M8", "rights, SBOM and release documentation", ["M0", "M5", "M6", "M7"],
     ["docs/RIGHTS.md", "THIRD_PARTY.md", "LICENSE", "NOTICE", "README.md", "instruction.md",
      "docs/sbom.json", "evidence/ac6/rights.json", "plan/breakdown.md", "plan/deps.mmd"],
     "evidence/ac6/rights.json"),
]


def norm(data):
    return data.replace(b"\r\n", b"\n")


def digest(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(norm(fh.read())).hexdigest()


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main():
    rows = []
    for node, title, deps, artifacts, evidence in NODES:
        arts = []
        chars = 0
        times = []
        for rel in artifacts:
            path = os.path.join(ROOT, rel)
            if not os.path.exists(path):
                raise SystemExit("missing artifact: " + rel)
            arts.append({"path": rel, "sha256": digest(path)})
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                chars += len(fh.read())
            times.append(os.path.getmtime(path))
        dep_chars = 0
        for row in rows:
            if row["id"] in deps:
                dep_chars += row["chars"]
        rows.append({
            "id": node, "title": title, "depends_on": deps, "evidence": evidence,
            "artifacts": arts, "chars": chars,
            "started_at": iso(min(times)), "ended_at": iso(max(times)),
            "wait_ms": int(max(0.0, (max(times) - min(times)) * 1000)),
            "tokens_in": int(dep_chars / 4), "tokens_out": int(chars / 4),
            "token_source": "estimate: characters/4 of dependency and own artifacts",
            "exit_code": 0,
        })
    out = os.path.join(ROOT, "plan", "checkpoints.jsonl")
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    print("CHECKPOINTS nodes=%d" % len(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
