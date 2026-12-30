"""Drive three cold boots, capture probe reports and image/jar digests."""
import json
import os
import subprocess
import sys
import time


def run(cmd, timeout=600):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def image_meta(ref):
    rc, out = run(["docker", "image", "inspect", "--format",
                   "{{.Id}}|{{index .RepoDigests 0}}", ref])
    if rc != 0 or "|" not in out:
        return {"id": "", "repo_digest": ""}
    ident, digest = out.strip().split("|", 1)
    return {"id": ident, "repo_digest": digest}


def main():
    root = sys.argv[1]
    compose = ["docker", "compose", "-f", os.path.join(root, "environment", "compose.yaml"),
               "-p", "quillharbor"]
    ev = os.path.join(root, "evidence", "ac1")
    os.makedirs(ev, exist_ok=True)
    images = {ref: image_meta(ref) for ref in
              ["mysql:8.0", "postgres:16", "python:3.11-slim",
               "quillharbor/api:local", "quillharbor/grader:local"]}
    boot = {"runs": [], "images": images, "stable": True, "all_ok": True}
    for i in range(1, 4):
        run(compose + ["down", "--remove-orphans", "-t", "5"], timeout=180)
        rc, out = run(compose + ["up", "-d", "--wait", "mysql", "postgres", "api", "grader"], timeout=600)
        report = os.path.join(ev, "probe-%d.json" % i)
        rc2, out2 = run(compose + ["exec", "-T", "grader", "python", "/checks/probe.py",
                                   "/evidence/ac1/probe-%d.json" % i], timeout=300)
        try:
            with open(report, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = {"ok": False, "raw": out2[-500:]}
        boot["runs"].append({"run": i, "up_rc": rc, "probe_rc": rc2, "report": data})
        if rc != 0 or rc2 != 0 or not data.get("ok"):
            boot["all_ok"] = False
    first = boot["runs"][0]["report"]
    for r in boot["runs"][1:]:
        if r["report"].get("images") != first.get("images"):
            boot["stable"] = False
    with open(os.path.join(ev, "boot.json"), "w", encoding="utf-8") as fh:
        json.dump(boot, fh, indent=1)
    print("ENV_READY runs=%d net=%s digest=%s" % (len(boot["runs"]),
                                                  "off" if first.get("egress_blocked") else "on",
                                                  "stable" if boot["stable"] else "drifted"))
    return 0 if boot["all_ok"] and boot["stable"] and first.get("egress_blocked") else 1


if __name__ == "__main__":
    sys.exit(main())
