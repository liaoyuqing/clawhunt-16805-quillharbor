"""Install a trial solver tree, grade it and record evidence/ac5 trial artifacts."""
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRIAL = os.path.join(ROOT, "trial-work")
REF = os.path.join(ROOT, "solution", "reference-src", "quill")
LIVE = os.path.join(ROOT, "environment", "api", "quill")
COMPOSE = ["docker", "compose", "-f", os.path.join(ROOT, "environment", "compose.yaml"),
           "-p", "quillharbor"]


def run(cmd, timeout=1200):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def main():
    ev = os.path.join(ROOT, "evidence", "ac5")
    os.makedirs(ev, exist_ok=True)
    src = os.path.join(TRIAL, "environment", "api", "quill")
    if not os.path.isdir(src):
        print("no trial tree at", src)
        return 1
    out = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    # compile check
    rc, log = run([sys.executable, "-m", "compileall", "-q", src], timeout=120)
    with open(os.path.join(ev, "trial-build.log"), "w", encoding="utf-8") as fh:
        fh.write(log)
    out["build_rc"] = rc
    out["build_ok"] = rc == 0
    # copy trial tree into the live mount
    for name in os.listdir(LIVE):
        if name == "__pycache__":
            shutil.rmtree(os.path.join(LIVE, name), ignore_errors=True)
        elif name.endswith(".py"):
            os.remove(os.path.join(LIVE, name))
    for name in os.listdir(src):
        if name.endswith(".py"):
            shutil.copy2(os.path.join(src, name), os.path.join(LIVE, name))
    run(COMPOSE + ["restart", "api"], timeout=120)
    time.sleep(5)
    rc, out_text = run(COMPOSE + ["exec", "-T", "grader", "python", "/checks/grade.py",
                                  "--label", "trial", "--out", "/evidence/ac5/trial-grade.json"],
                       timeout=1500)
    with open(os.path.join(ev, "trial-grade.log"), "w", encoding="utf-8") as fh:
        fh.write(out_text)
    out["grade_rc"] = rc
    # restore reference
    for name in os.listdir(LIVE):
        if name == "__pycache__":
            shutil.rmtree(os.path.join(LIVE, name), ignore_errors=True)
        elif name.endswith(".py"):
            os.remove(os.path.join(LIVE, name))
    for name in os.listdir(REF):
        if name.endswith(".py"):
            shutil.copy2(os.path.join(REF, name), os.path.join(LIVE, name))
    run(COMPOSE + ["restart", "api"], timeout=120)
    time.sleep(5)
    # changed-file summary vs starter
    starter = os.path.join(ROOT, "solution", "starter-src", "quill")
    changed = []
    for name in sorted(os.listdir(src)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(src, name), "rb") as fh:
            trial_bytes = fh.read()
        s_path = os.path.join(starter, name)
        if os.path.exists(s_path):
            with open(s_path, "rb") as fh:
                if fh.read() == trial_bytes:
                    continue
        changed.append(name)
    out["changed_files"] = changed
    out["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(os.path.join(ev, "trial.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    print("TRIAL build_ok=%s grade_rc=%s changed=%d" % (out["build_ok"], rc, len(changed)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
