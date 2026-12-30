"""Mutation runner (host side): apply each mutant, compile, swap, grade its target group."""
import json
import os
import py_compile
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "checks"))
from mutants import MUTANTS  # noqa: E402

REF = os.path.join(ROOT, "solution", "reference-src", "quill")
LIVE = os.path.join(ROOT, "environment", "api", "quill")
WORK = os.path.join(ROOT, "build", "mutants")
COMPOSE = ["docker", "compose", "-f", os.path.join(ROOT, "environment", "compose.yaml"),
           "-p", "quillharbor"]


def run(cmd, timeout=900):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def install(src_dir):
    for name in os.listdir(LIVE):
        if name == "__pycache__":
            shutil.rmtree(os.path.join(LIVE, name), ignore_errors=True)
            continue
        if name.endswith(".py"):
            os.remove(os.path.join(LIVE, name))
    for name in os.listdir(src_dir):
        if name.endswith(".py"):
            shutil.copy2(os.path.join(src_dir, name), os.path.join(LIVE, name))
    rc, out = run(COMPOSE + ["restart", "api"], timeout=120)
    time.sleep(3)
    return rc == 0


def main():
    os.makedirs(WORK, exist_ok=True)
    only = sys.argv[1:] or None
    results = []
    for m in MUTANTS:
        if only and m["id"] not in only:
            continue
        mid = m["id"]
        target_dir = os.path.join(WORK, mid)
        if os.path.exists(target_dir):
            shutil.rmtree(target_dir)
        shutil.copytree(REF, target_dir, ignore=shutil.ignore_patterns("__pycache__"))
        path = os.path.join(target_dir, m["file"])
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        count = text.count(m["old"])
        valid = True
        error = ""
        if count != 1:
            valid = False
            error = "anchor matched %d times" % count
        else:
            text = text.replace(m["old"], m["new"])
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            try:
                py_compile.compile(path, doraise=True)
            except Exception as exc:
                valid = False
                error = "compile error: %s" % exc
        killed = False
        timed_out = False
        grade_rc = None
        if valid:
            install(target_dir)
            try:
                t0 = time.time()
                grade_rc, out = run(COMPOSE + ["exec", "-T", "grader", "python", "/checks/grade.py",
                                               "--label", "mutant-" + mid, "--group", m["group"]],
                                    timeout=300)
                elapsed = int((time.time() - t0) * 1000)
                killed = grade_rc != 0
            except subprocess.TimeoutExpired:
                timed_out = True
                elapsed = 300000
                run(COMPOSE + ["restart", "grader"], timeout=120)
                time.sleep(3)
        else:
            elapsed = 0
        row = {"id": mid, "file": m["file"], "group": m["group"], "desc": m["desc"],
               "valid": valid, "killed": killed, "timeout": timed_out, "error": error,
               "grade_rc": grade_rc, "elapsed_ms": elapsed}
        results.append(row)
        print("%s valid=%s killed=%s group=%s %s" % (mid, valid, killed, m["group"], m["desc"]))
        # store the patch for the record
        patch_dir = os.path.join(ROOT, "mutants", "patches")
        os.makedirs(patch_dir, exist_ok=True)
        with open(os.path.join(patch_dir, mid + ".patch"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("--- a/quill/%s\n+++ b/quill/%s\n" % (m["file"], m["file"]))
            for line in m["old"].split("\n"):
                fh.write("-" + line + "\n")
            for line in m["new"].split("\n"):
                fh.write("+" + line + "\n")
    install(REF)
    ev = os.path.join(ROOT, "evidence", "ac3")
    os.makedirs(ev, exist_ok=True)
    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total": len(results),
        "valid": sum(1 for r in results if r["valid"]),
        "killed": sum(1 for r in results if r["killed"]),
        "survived": sum(1 for r in results if r["valid"] and not r["killed"] and not r["timeout"]),
        "timeout": sum(1 for r in results if r["timeout"]),
        "invalid": sum(1 for r in results if not r["valid"]),
        "results": results,
    }
    with open(os.path.join(ev, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    with open(os.path.join(ev, "kill-matrix.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
        for r in results:
            fh.write(json.dumps(r) + "\n")
    print("MUTANTS valid=%d killed=%d survived=%d timeout=%d invalid=%d" % (
        summary["valid"], summary["killed"], summary["survived"], summary["timeout"],
        summary["invalid"]))
    ok = summary["valid"] == summary["total"] and summary["killed"] == summary["total"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
