"""Cold-boot probe (runs inside the grader container). Writes a JSON report."""
import json
import os
import socket
import sys
import time

from qhelper import admin, http, mysql_ping, pg_ping, wait_ready


def egress_blocked():
    try:
        sock = socket.create_connection(("1.1.1.1", 443), timeout=3)
        sock.close()
        return False
    except Exception:
        return True


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "/evidence/ac1/probe.json"
    ok = wait_ready(180)
    report = {"ok": ok, "egress_blocked": egress_blocked(),
              "mysql_ok": mysql_ping(), "pg_ok": pg_ping(),
              "api": http("GET", "/healthz")[1] if ok else None,
              "images": os.environ.get("QH_IMAGES", ""),
              "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1)
    print(json.dumps(report))
    return 0 if ok and report["egress_blocked"] and report["mysql_ok"] and report["pg_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
