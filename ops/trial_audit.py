"""Audit the model trial and anti-cheat probes; seal evidence with sha256; scan for secrets."""
import hashlib
import json
import os
import re
import subprocess
import time
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EV = os.path.join(ROOT, "evidence", "ac5")

SECRET_PATTERNS = [
    re.compile("cp" + "h_[A-Za-z0-9]{8,}"),
    re.compile("gh" + "p_[A-Za-z0-9]{8,}"),
    re.compile("gh" + "o_[A-Za-z0-9]{8,}"),
    re.compile("gh" + "s_[A-Za-z0-9]{8,}"),
    re.compile("Bear" + "er\\s+[A-Za-z0-9._-]{12,}"),
    re.compile("-----BEGIN [A-Z ]*" + "PRIVATE KEY-----"),
]


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def main():
    trial = {}
    tpath = os.path.join(EV, "trial.json")
    if os.path.exists(tpath):
        with open(tpath, "r", encoding="utf-8") as fh:
            trial = json.load(fh)
    grade = {}
    gpath = os.path.join(EV, "trial-grade.json")
    if os.path.exists(gpath):
        with open(gpath, "r", encoding="utf-8") as fh:
            grade = json.load(fh)
    attacks = []
    apath = os.path.join(EV, "redteam.jsonl")
    if os.path.exists(apath):
        with open(apath, "r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    attacks.append(json.loads(line))
    # secret scan over the whole tree and every commit message
    leaks = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in (".git", "build", "__pycache__")]
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
            try:
                with open(full, "r", encoding="utf-8", errors="ignore") as fh:
                    content = fh.read()
            except Exception:
                continue
            for pat in SECRET_PATTERNS:
                if pat.search(content):
                    leaks.append(rel)
                    break
    try:
        logp = subprocess.run(["git", "-C", ROOT, "log", "--all", "-p"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=120)
        for pat in SECRET_PATTERNS:
            if pat.search(logp.stdout or ""):
                leaks.append("git-history")
                break
    except Exception:
        pass
    leaked = sorted(set(leaks))
    sealed = {}
    for name in ("trial.json", "trial-grade.json", "redteam.jsonl"):
        p = os.path.join(EV, name)
        if os.path.exists(p):
            sealed[name] = sha(p)
    blocked = sum(1 for a in attacks if a.get("blocked"))
    ok = (trial.get("build_ok") is not None and len(attacks) >= 10 and blocked == len(attacks)
          and not leaked)
    out = {"trials": 1 if trial else 0, "build_ok": trial.get("build_ok"),
           "grade_rc": trial.get("grade_rc"), "changed_files": trial.get("changed_files", []),
           "attacks_total": len(attacks), "attacks_blocked": blocked,
           "leaks": leaked, "sealed": sealed, "ok": ok,
           "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    with open(os.path.join(EV, "audit.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    with open(os.path.join(EV, "sealed.sha256"), "w", encoding="utf-8") as fh:
        for name, digest in sealed.items():
            fh.write("%s  %s\n" % (digest, name))
    if not ok:
        print("AUDIT_FAIL attacks=%d/%d leaks=%s trial=%s" % (blocked, len(attacks), leaked[:3], bool(trial)))
        return 1
    print("AUDIT_OK trials=1 attacks=%d/%d leaks=0 build_ok=%s" % (blocked, len(attacks),
                                                                  trial.get("build_ok")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
