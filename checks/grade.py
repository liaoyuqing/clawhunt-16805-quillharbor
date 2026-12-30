"""Grader entry point: run groups, emit JSON summary and exit code."""
import argparse
import json
import os
import sys
import time
import traceback

import g1
import g2
from g1 import Ctx, check, fresh, pick_members
from qhelper import wait_ready

GROUPS = [
    ("G1", "identity, errors and account states", g1.group_members),
    ("G2", "canonical backfill parity", g1.group_backfill),
    ("G3", "visibility, timelines, replies and pagination", g1.group_reads),
    ("G4", "write API and dual-write mirror", g2.group_writes),
    ("G5", "migration control, drift, cutover and rollback", g2.group_migration),
    ("G6", "concurrency, idempotency and reset isolation", g2.group_concurrency),
]


def run_groups(selected=None):
    ctx = Ctx("run")
    started = time.time()
    results = []
    if not wait_ready(240):
        for name, title, _ in GROUPS:
            results.append({"group": name, "title": title, "passed": False, "error": "api not ready",
                            "checks": 0, "failed": 1, "failures": [{"name": "api not ready"}]})
        return ctx, results, started
    for name, title, fn in GROUPS:
        if selected and name not in selected:
            continue
        before = len(ctx.checks)
        err = None
        try:
            fn(ctx, name)
        except Exception as exc:
            err = "%s: %s" % (type(exc).__name__, exc)
            check(ctx, name, "group raised an exception", False, err + " | " + traceback.format_exc()[-300:])
        mine = ctx.checks[before:]
        failed = [c for c in mine if not c["ok"]]
        results.append({"group": name, "title": title, "passed": len(failed) == 0,
                        "checks": len(mine), "failed": len(failed),
                        "failures": failed[:8], "error": err})
    return ctx, results, started


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--group", action="append", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    ctx, results, started = run_groups(set(args.group) if args.group else None)
    passed = sum(1 for r in results if r["passed"])
    summary = {
        "label": args.label,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "duration_ms": int((time.time() - started) * 1000),
        "groups_total": len(results),
        "groups_passed": passed,
        "checks_total": len(ctx.checks),
        "checks_passed": len([c for c in ctx.checks if c["ok"]]),
        "groups": results,
        "failures": ctx.failures[:40],
    }
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, ensure_ascii=False, indent=1)
    for r in results:
        print("%s %-5s checks=%d failed=%d %s" % ("PASS" if r["passed"] else "FAIL", r["group"],
                                                  r["checks"], r["failed"], r["title"]))
        for f in r["failures"][:4]:
            print("    - %s | %s" % (f["name"], f.get("detail", "")[:180]))
    print("GRADE label=%s groups=%d/%d checks=%d/%d" % (args.label, passed, len(results),
                                                        summary["checks_passed"], summary["checks_total"]))
    full = (len(results) == len(GROUPS) or args.group is None) and passed == len(results)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
