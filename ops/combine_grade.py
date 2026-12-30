"""Combine grade-ref.json and grade-empty.json into evidence/ac2/grade.json."""
import json
import os
import sys


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ev = os.path.join(root, "evidence", "ac2")
    out = {}
    for label in ("ref", "empty"):
        path = os.path.join(ev, "grade-%s.json" % label)
        with open(path, "r", encoding="utf-8") as fh:
            out[label] = json.load(fh)
    ref, empty = out["ref"], out["empty"]
    ok = ref["groups_passed"] == ref["groups_total"] and ref["groups_total"] > 0 and empty["groups_passed"] == 0
    summary = {"reference": {"groups": ref["groups_passed"], "of": ref["groups_total"],
                             "checks": ref["checks_passed"], "of_checks": ref["checks_total"]},
               "empty": {"groups": empty["groups_passed"], "of": empty["groups_total"],
                         "checks": empty["checks_passed"], "of_checks": empty["checks_total"]},
               "ok": ok}
    with open(os.path.join(ev, "grade.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    print("AC2 ref=%d/%d (%d/%d checks) empty=%d/%d (%d/%d checks)" % (
        ref["groups_passed"], ref["groups_total"], ref["checks_passed"], ref["checks_total"],
        empty["groups_passed"], empty["groups_total"], empty["checks_passed"], empty["checks_total"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
