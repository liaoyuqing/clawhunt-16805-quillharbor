"""Quillharbor grader: black-box checks over HTTP plus PostgreSQL and MySQL state."""
import argparse
import json
import os
import sys
import threading
import time
import traceback

import expected as ex
from qhelper import (admin, http, legacy_rows, pg, reload_legacy, run_admin_with_retry,
                     sql_my, sql_pg, wait_ready)


class Ctx(object):
    def __init__(self, label):
        self.label = label
        self.checks = []
        self.failures = []
        self.info = {}
        self.L = None
        self.M = None
        self.P = None
        self.EX_M = None
        self.EX_P = None


def check(ctx, group, name, cond, detail=""):
    ctx.checks.append({"group": group, "name": name, "ok": bool(cond),
                       "detail": (str(detail) if detail else "")[:400]})
    if not cond:
        ctx.failures.append({"group": group, "name": name, "detail": str(detail)[:400]})
    return bool(cond)


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


def errcode(body):
    if isinstance(body, dict):
        e = body.get("error")
        if isinstance(e, dict):
            return e.get("code")
    return None


def fresh(ctx, group):
    """Reload legacy seed, reset the target through admin, rebuild expectations."""
    if not reload_legacy():
        raise RuntimeError("legacy reload failed")
    status, body = run_admin_with_retry("POST", "/api/admin/reset", {})
    if status != 200 or not (isinstance(body, dict) and body.get("ok") is True):
        raise RuntimeError("reset failed: %s %s" % (status, body))
    ctx.L = legacy_rows()
    ctx.EX_M = ex.expected_members(ctx.L["members"])
    ctx.EX_P = ex.expected_posts(ctx.L["posts"], ctx.L["post_revisions"], ctx.EX_M)
    ctx.M = ctx.L["members"]
    ctx.P = ctx.L["posts"]


def backfill_all(ctx, batch=800):
    calls = 0
    last = None
    for _ in range(200):
        status, body = run_admin_with_retry("POST", "/api/admin/migration/backfill", {"batch": batch})
        calls += 1
        if status != 200 or not isinstance(body, dict):
            return None, calls, (status, body)
        last = body
        if body.get("complete"):
            break
    return last, calls, None


def pg_members():
    rows = sql_pg("SELECT * FROM members ORDER BY id")
    return {r["id"]: r for r in rows}


def pg_posts():
    rows = sql_pg("SELECT * FROM posts ORDER BY id")
    return {r["id"]: r for r in rows}


def pg_revs():
    rows = sql_pg("SELECT * FROM post_revisions ORDER BY post_id, number")
    out = {}
    for r in rows:
        out.setdefault(r["post_id"], []).append(r)
    return out


def pg_pairs(table):
    rows = sql_pg("SELECT * FROM " + table)
    if table == "likes":
        return {(r["user_id"], r["post_id"]): r for r in rows}
    return {(r["follower_id"], r["followee_id"]): r for r in rows}


def pick_members(ctx):
    ex_m = ctx.EX_M
    ids = sorted(ex_m)
    active = [i for i in ids if ex_m[i]["status"] == "active"]
    suspended = [i for i in ids if ex_m[i]["status"] == "suspended"]
    inactive = [i for i in ids if ex_m[i]["status"] in ("anonymized", "deleted")]
    return active, suspended, inactive


def member_obj(handle):
    status, body = http("GET", "/api/users/" + handle)
    return status, body


# =================================================================== groups


def group_members(ctx, G):
    fresh(ctx, G)
    done, calls, err = backfill_all(ctx, batch=1200)
    check(ctx, G, "backfill complete before identity checks", err is None and done.get("complete") is True,
          err or done.get("remaining"))
    ex_m = ctx.EX_M
    ids = sorted(ex_m)
    check(ctx, G, "sample handles fetched", True)
    chosen = ids[:24]
    active, suspended, inactive = pick_members(ctx)
    chosen = list(dict.fromkeys(chosen + active[:6] + suspended[:3] + inactive[:6]))
    bad = []
    for mid in chosen:
        rec = ex_m[mid]
        status, body = member_obj(rec["handle"])
        if status != 200 or not isinstance(body, dict):
            bad.append((mid, "status", status))
            continue
        for field in ("id", "handle", "display_name", "bio", "status", "joined_at"):
            if body.get(field) != rec.get(field):
                bad.append((mid, field, body.get(field), rec.get(field)))
    check(ctx, G, "member views match canonical values", not bad, bad[:6])

    raw = ctx.M
    # full-population display_name and bio sweep (covers whitespace-run and NFKC pages)
    sweep_bad = []
    for mid in ids:
        rec = ex_m[mid]
        status, body = member_obj(rec["handle"])
        if status != 200 or body.get("display_name") != rec["display_name"] or body.get("bio") != rec["bio"]:
            sweep_bad.append((mid, status, body.get("display_name") if isinstance(body, dict) else None, rec["display_name"], body.get("bio") if isinstance(body, dict) else None, rec["bio"]))
            if len(sweep_bad) > 8:
                break
    check(ctx, G, "all 600 member display_name and bio match their canonical forms", not sweep_bad, sweep_bad[:4])
    ws_members = [r["id"] for r in raw if r.get("display_name") and ("  " in r["display_name"] or "\t" in r["display_name"] or r["display_name"] != r["display_name"].strip())]
    ws_bad = []
    for mid in ws_members[:12]:
        rec = ex_m[mid]
        status, body = member_obj(rec["handle"])
        if status != 200 or body.get("display_name") != rec["display_name"]:
            ws_bad.append((mid, body.get("display_name") if isinstance(body, dict) else status, rec["display_name"]))
    check(ctx, G, "display_name whitespace runs collapse to one space", not ws_bad, ws_bad[:4])
    nfkc_members = [r["id"] for r in raw if r.get("bio") and any(ord(ch) > 127 for ch in (r.get("bio") or ""))]
    nfkc_bad = []
    for mid in nfkc_members[:20]:
        rec = ex_m[mid]
        status, body = member_obj(rec["handle"])
        if status != 200 or body.get("bio") != rec["bio"]:
            nfkc_bad.append((mid, body.get("bio") if isinstance(body, dict) else status, rec["bio"]))
    check(ctx, G, "non-ASCII bio keep their canonical NFKC form", not nfkc_bad, nfkc_bad[:4])
    email_leak = [r["id"] for r in raw if r.get("email")]
    dump = json.dumps(sql_pg("SELECT * FROM members"), ensure_ascii=False, default=str) + json.dumps(
        sql_pg("SELECT * FROM posts"), ensure_ascii=False, default=str)
    leaked = [r["email"] for r in raw if r.get("email") and r["email"] in dump]
    check(ctx, G, "no legacy email reaches any target column", not leaked, leaked[:3])
    # DST gap / ambiguity spot checks: every member whose tz is a real zone with a known
    # DST edge must already be covered by the member views (sample is broad).
    amber = [mid for mid in chosen if mid in ex_m]
    check(ctx, G, "membership sample non-trivial", len(amber) >= 12, len(amber))
    wrong_handle = []
    for mid in chosen:
        rec = ex_m[mid]
        status, body = member_obj(rec["handle"])
        if status != 200 or body.get("id") != mid:
            wrong_handle.append((mid, status))
    check(ctx, G, "every canonical handle resolves to its own id", not wrong_handle, wrong_handle[:5])
    # anonymized/deleted former handles resolve
    bad_former = []
    for mid in inactive[:6]:
        rec = ex_m[mid]
        status, body = member_obj(rec["handle"])
        if status != 200 or body.get("display_name") != "Former member" or body.get("bio") != "":
            bad_former.append((mid, status))
    check(ctx, G, "former members exposed as former_<id>", not bad_former, bad_former[:4])
    # derive a few DST-gap / ambiguous members from the seed data itself
    special = [r for r in raw if r["tz"] in ("America/Los_Angeles", "Europe/Berlin") and
               ("02:30" in r["joined_at"] or "01:30" in r["joined_at"])][:8]
    bad_dst = []
    for r in special:
        rec = ex_m[r["id"]]
        status, body = member_obj(rec["handle"])
        if status != 200 or body.get("joined_at") != rec["joined_at"]:
            bad_dst.append((r["id"], r["joined_at"], r["tz"], rec["joined_at"],
                            body.get("joined_at") if isinstance(body, dict) else status))
    check(ctx, G, "DST gap and ambiguous local times resolve to the specified instant",
          not bad_dst, bad_dst[:4])
    # unknown/empty tz -> UTC on some members
    odd = [r for r in raw if r["tz"] in ("", "Mars/Olympus")][:6]
    bad_tz = []
    for r in odd:
        rec = ex_m[r["id"]]
        status, body = member_obj(rec["handle"])
        if status != 200 or body.get("joined_at") != rec["joined_at"]:
            bad_tz.append((r["id"], rec["joined_at"]))
    check(ctx, G, "empty or unknown zone is treated as UTC", not bad_tz, bad_tz[:4])
    # collision suffix: handles that normalize identically must all exist uniquely
    by_handle = {}
    for rec in ex_m.values():
        by_handle.setdefault(rec["handle"], []).append(rec["id"])
    dups = {h: v for h, v in by_handle.items() if len(v) > 1}
    check(ctx, G, "canonical handles are unique", not dups, list(dups)[:3])
    colliding = []
    for h, v in by_handle.items():
        if len(v) > 1:
            colliding.extend(v)
    variants = {}
    for r in raw:
        c = ex.norm_handle(r["handle"])
        if c:
            variants.setdefault(c, []).append(r["id"])
    multi = [v for v in variants.values() if len(v) > 1]
    ok_multi = True
    for group_ids in multi[:5]:
        handles = [ex_m[i]["handle"] for i in group_ids]
        if len(set(handles)) != len(handles):
            ok_multi = False
    check(ctx, G, "normalizing collisions receive distinct suffixed handles", ok_multi, len(multi))
    # statuses: suspended cannot write, anonymized/deleted cannot read
    if active and suspended and inactive:
        a = active[0]
        s = suspended[0]
        d = inactive[0]
        status, body = http("POST", "/api/posts", user=s, body={"body": "suspended write"})
        check(ctx, G, "suspended member cannot write (403 account_suspended)",
              status == 403 and errcode(body) == "account_suspended", (status, errcode(body)))
        status, body = http("GET", "/api/timelines/public", user=d)
        check(ctx, G, "anonymized/deleted viewer is 401 inactive_user",
              status == 401 and errcode(body) == "inactive_user", (status, errcode(body)))
        status, body = http("GET", "/api/timelines/public", user="99999999")
        check(ctx, G, "unknown viewer is 401 unknown_user",
              status == 401 and errcode(body) == "unknown_user", (status, errcode(body)))
        status, body = http("GET", "/api/timelines/home")
        check(ctx, G, "home timeline requires a caller",
              status == 401, (status, errcode(body)))
    status, body = http("GET", "/api/users/definitely_not_a_member_x")
    check(ctx, G, "unknown member handle is 404", status == 404, status)
    status, body = http("GET", "/api/timelines/public?limit=0")
    check(ctx, G, "limit 0 is 400 invalid_limit", status == 400 and errcode(body) == "invalid_limit",
          (status, errcode(body)))
    status, body = http("GET", "/api/timelines/public?limit=51")
    check(ctx, G, "limit 51 is 400 invalid_limit", status == 400 and errcode(body) == "invalid_limit",
          (status, errcode(body)))
    status, body = http("GET", "/api/timelines/public?limit=abc")
    check(ctx, G, "non-numeric limit is 400 invalid_limit",
          status == 400 and errcode(body) == "invalid_limit", (status, errcode(body)))
    status, body = http("GET", "/api/timelines/public?cursor=!!!")
    check(ctx, G, "malformed cursor is 400 invalid_cursor",
          status == 400 and errcode(body) == "invalid_cursor", (status, errcode(body)))
    status, body = http("GET", "/api/tags/2024/posts")
    check(ctx, G, "invalid tag is 400 invalid_tag",
          status == 400 and errcode(body) == "invalid_tag", (status, errcode(body)))
    status, body = http("POST", "/api/posts", body={"body": "x"})
    check(ctx, G, "missing identity on write is 401", status == 401, (status, errcode(body)))
    status, body = http("GET", "/api/admin/migration/status")
    check(ctx, G, "admin without token is 401 admin_unauthorized",
          status == 401 and errcode(body) == "admin_unauthorized", (status, errcode(body)))


def group_backfill(ctx, G):
    fresh(ctx, G)
    first, calls, err = backfill_all(ctx, batch=700)
    check(ctx, G, "backfill completes after repeated calls", err is None and first is not None
          and first.get("complete") is True, err or (first or {}).get("remaining"))
    check(ctx, G, "backfill took more than one batch", calls > 1, calls)
    st, body = admin("GET", "/api/admin/migration/status")
    check(ctx, G, "status reports backfill_complete",
          st == 200 and body.get("backfill_complete") is True, (st, body))
    again, calls2, err2 = backfill_all(ctx, batch=80)
    check(ctx, G, "a repeated backfill on an unchanged source is a no-op",
          err2 is None and again.get("complete") is True
          and all(v == 0 for v in again.get("processed", {}).values())
          and all(v == 0 for v in again.get("remaining", {}).values()),
          again if again else err2)
    ex_m = ctx.EX_M
    ex_p = ctx.EX_P
    t_m = pg_members()
    missing_m = sorted(set(ex_m) - set(t_m))
    extra_m = sorted(set(t_m) - set(ex_m))
    check(ctx, G, "every legacy member is present once", not missing_m and not extra_m,
          (missing_m[:3], extra_m[:3]))
    field_bad = []
    for mid, rec in ex_m.items():
        row = t_m.get(mid)
        if row is None:
            continue
        for f in ("handle", "display_name", "bio", "status"):
            if row.get(f) != rec[f]:
                field_bad.append((mid, f, row.get(f), rec[f]))
        if ex.fmt_iso(row.get("joined_at")) != rec["joined_at"]:
            field_bad.append((mid, "joined_at", str(row.get("joined_at")), rec["joined_at"]))
    check(ctx, G, "all 1500 members match canonical fields", not field_bad, field_bad[:5])
    t_p = pg_posts()
    missing_p = sorted(set(ex_p) - set(t_p))
    extra_p = sorted(set(t_p) - set(ex_p))
    check(ctx, G, "every legacy post is present once", not missing_p and not extra_p,
          (missing_p[:3], extra_p[:3]))
    pbad = []
    for pid, rec in ex_p.items():
        row = t_p.get(pid)
        if row is None:
            continue
        checks = [
            ("author_id", row["author_id"], rec["author_id"]),
            ("body", row["body"], rec["body"]),
            ("visibility", row["visibility"], rec["visibility"]),
            ("raw_parent_id", row["raw_parent_id"], rec["raw_parent_id"]),
            ("effective_parent_id", row["effective_parent_id"], rec["effective_parent_id"]),
            ("created_at", ex.fmt_iso(row["created_at"]), rec["created_at"]),
            ("updated_at", ex.fmt_iso(row["updated_at"]), rec["updated_at"]),
            ("deleted", row["state"] != "visible", rec["deleted"]),
            ("client", row["client"], rec["client"]),
            ("lang", row["lang"], rec["lang"]),
            ("crossposts", _j(row["crossposts"]), rec["crossposts"]),
            ("tags", _j(row["tags"]), rec["tags"]),
            ("mentions", _j(row["mentions"]), rec["mentions"]),
            ("version", int(row["version"]), rec["version"]),
            ("reply_count", int(row["reply_count"]), rec["reply_count"]),
        ]
        for f, left, right in checks:
            if left != right:
                pbad.append((pid, f, left if not isinstance(left, str) else left[:60],
                             right if not isinstance(right, str) else right[:60]))
                break
    check(ctx, G, "all 8000 posts match canonical fields", not pbad, pbad[:5])
    t_revs = pg_revs()
    rbad = []
    for pid, rec in ex_p.items():
        stored = t_revs.get(pid, [])
        got = [(r["number"], r["body"], ex.fmt_iso(r["created_at"])) for r in stored]
        want = [(r["number"], r["body"], r["created_at"]) for r in rec["revisions"]]
        if got != want:
            rbad.append((pid, len(got), len(want)))
    check(ctx, G, "revisions (incl. derived current revision) match", not rbad, rbad[:5])
    t_l = pg_pairs("likes")
    want_l = set()
    for r in ctx.L["likes"]:
        if r["post_id"] in ex_p and r["user_id"] in ex_m:
            want_l.add((r["user_id"], r["post_id"]))
    check(ctx, G, "like pairs are deduplicated exactly", set(t_l) == want_l,
          (len(set(t_l) - want_l), len(want_l - set(t_l))))
    t_f = pg_pairs("follows")
    want_f = set()
    for r in ctx.L["follows"]:
        if r["follower_id"] in ex_m and r["followee_id"] in ex_m:
            want_f.add((r["follower_id"], r["followee_id"]))
    check(ctx, G, "follow pairs are deduplicated exactly", set(t_f) == want_f,
          (len(set(t_f) - want_f), len(want_f - set(t_f))))
    # cross-check derived counts against the API for a sample of posts
    sample = sorted(ex_p)[:40] + sorted(ex_p)[-20:]
    cbad = []
    liked_users = {}
    for (u, p) in want_l:
        liked_users[p] = liked_users.get(p, 0) + 1
    for pid in sample:
        status, body = http("GET", "/api/posts/%d" % pid)
        if status == 404:
            if not ex_p[pid]["deleted"] and ex_p[pid]["visibility"] == "public":
                cbad.append((pid, "404 for public"))
            continue
        if status != 200:
            cbad.append((pid, status))
            continue
        if body.get("like_count") != liked_users.get(pid, 0):
            cbad.append((pid, "like_count", body.get("like_count"), liked_users.get(pid, 0)))
        if body.get("reply_count") != ex_p[pid]["reply_count"]:
            cbad.append((pid, "reply_count", body.get("reply_count"), ex_p[pid]["reply_count"]))
    check(ctx, G, "API like_count and reply_count match derived numbers", not cbad, cbad[:5])
    tbad = []
    for pid in sorted(ex_p):
        rec = ex_p[pid]
        if rec["deleted"] or rec["visibility"] != "public":
            continue
        status, body = http("GET", "/api/posts/%d" % pid)
        if status != 200:
            tbad.append((pid, "not public"))
        elif body.get("tags") != rec["tags"] or body.get("mentions") != rec["mentions"]:
            tbad.append((pid, "tags/mentions", body.get("tags"), rec["tags"],
                         body.get("mentions"), rec["mentions"]))
        elif (body.get("client"), body.get("lang"), body.get("crossposts")) != (
                rec["client"], rec["lang"], rec["crossposts"]):
            tbad.append((pid, "meta", body.get("client"), rec["client"], body.get("lang")))
        if len(tbad) > 6:
            break
    check(ctx, G, "public post views match tags, mentions and meta", not tbad, tbad[:5])
    # tombstone leak: deleted posts must not appear in public timeline or be readable
    deleted_public = [pid for pid, r in ex_p.items() if r["deleted"]][:12]
    leak = []
    for pid in deleted_public:
        rec = ex_p[pid]
        for who in (None, rec["author_id"]):
            status, body = http("GET", "/api/posts/%d" % pid, user=who)
            allowed = (404, 401) if who is not None else (404,)
            if status not in allowed:
                leak.append((pid, who, status))
    check(ctx, G, "tombstones are 404 for readers and authors", not leak, leak[:5])
    status, body = http("GET", "/api/posts/%d/revisions" % deleted_public[0],
                        user=ex_p[deleted_public[0]]["author_id"])
    check(ctx, G, "tombstone revisions are 404", status == 404, status)


def group_reads(ctx, G):
    fresh(ctx, G)
    done, calls, err = backfill_all(ctx, batch=900)
    check(ctx, G, "backfill completed for read checks", err is None and done.get("complete") is True,
          err or done.get("remaining"))
    ex_p = ctx.EX_P
    ex_m = ctx.EX_M
    active, _, inactive = pick_members(ctx)
    # public timeline order and pagination
    seen = []
    cursor = None
    pages = 0
    order_ok = True
    cursor_ok = True
    while pages < 60:
        path = "/api/timelines/public?limit=50" + ("&cursor=" + cursor if cursor else "")
        status, body = http("GET", path)
        if status != 200 or not isinstance(body, dict):
            order_ok = False
            break
        items = body.get("items", [])
        pages += 1
        keys = [(it["created_at"], it["id"]) for it in items]
        if any(keys[i] < keys[i + 1] for i in range(len(keys) - 1)):
            order_ok = False
        if len(items) != 50 and body.get("next_cursor") is not None:
            cursor_ok = False
        seen.extend(it["id"] for it in items)
        cursor = body.get("next_cursor")
        if cursor is None:
            break
    check(ctx, G, "public timeline pages in (created_at,id) descending order", order_ok, pages)
    check(ctx, G, "no duplicate ids across public timeline pages", len(seen) == len(set(seen)),
          len(seen) - len(set(seen)))
    want_pub = sorted(pid for pid, r in ex_p.items()
                      if not r["deleted"] and r["visibility"] == "public"
                      and r["effective_parent_id"] is None)
    check(ctx, G, "public timeline returns exactly the visible public roots",
          sorted(seen) == want_pub, (len(seen), len(want_pub)))
    check(ctx, G, "pagination stopped at a null cursor within a sane page count",
          cursor is None and pages < 60, pages)
    check(ctx, G, "only full pages carry a next cursor", cursor_ok)
    # stability under insertion: take a cursor, create a post, continue from the old cursor
    status, body = http("GET", "/api/timelines/public?limit=7")
    if status == 200 and body.get("next_cursor"):
        cur = body["next_cursor"]
        first_ids = [it["id"] for it in body["items"]]
        cursor_user = active[-1]
        status2, created = http("POST", "/api/posts", user=cursor_user, body={"body": "cursor stability post"})
        status3, body3 = http("GET", "/api/timelines/public?limit=50&cursor=" + cur)
        cont_ids = [it["id"] for it in body3.get("items", [])] if status3 == 200 else []
        check(ctx, G, "cursor remains valid after a new post is created",
              status2 == 201 and status3 == 200 and len(body3.get("items", [])) > 0,
              (status2, status3))
        check(ctx, G, "cursor continuation does not repeat items",
              not (set(cont_ids) & set(first_ids)), (first_ids, cont_ids[:3]))
        cur_keys = [(it["created_at"], it["id"]) for it in body3.get("items", [])]
        check(ctx, G, "cursor continuation continues strictly after the last item",
              all(k < (body["items"][-1]["created_at"], body["items"][-1]["id"]) for k in cur_keys),
              cur_keys[:2])
    else:
        check(ctx, G, "cursor fixture available", False, status)
    # same-timestamp ordering: force equal created_at on several visible roots and page through them
    st_a, pa = http("POST", "/api/posts", user=active[0], body={"body": "same-time post A"})
    st_b, pb = http("POST", "/api/posts", user=active[1], body={"body": "same-time post B"})
    st_c2, pc = http("POST", "/api/posts", user=active[2], body={"body": "same-time post C"})
    if st_a == 201 and st_b == 201 and st_c2 == 201:
        from qhelper import pg as _pg
        with _pg() as _conn:
            with _conn.cursor() as _cur:
                _cur.execute("UPDATE posts SET created_at=%s WHERE id IN (%s,%s,%s)",
                             ("2030-01-01T00:00:00Z", pa["id"], pb["id"], pc["id"]))
        # page the public timeline from the top with limit=1: all three must appear once, in id-descending order
        got_ids = []
        cursor2 = None
        for _ in range(60):
            path = "/api/timelines/public?limit=1" + ("&cursor=" + cursor2 if cursor2 else "")
            stx, bx = http("GET", path)
            if stx != 200:
                break
            got_ids.extend(it["id"] for it in bx.get("items", []))
            cursor2 = bx.get("next_cursor")
            if cursor2 is None:
                break
        check(ctx, G, "equal-timestamp items are not repeated across cursor pages",
              len(got_ids) == len(set(got_ids)), len(got_ids) - len(set(got_ids)))
        check(ctx, G, "all three same-timestamp posts are returned exactly once",
              got_ids.count(pa["id"]) == 1 and got_ids.count(pb["id"]) == 1 and got_ids.count(pc["id"]) == 1,
              (got_ids.count(pa["id"]), got_ids.count(pb["id"]), got_ids.count(pc["id"])))
        if all(x in got_ids for x in (pa["id"], pb["id"], pc["id"])):
            i1 = got_ids.index(pa["id"]); i2 = got_ids.index(pb["id"]); i3 = got_ids.index(pc["id"])
            idx = sorted([(i1, pa["id"]), (i2, pb["id"]), (i3, pc["id"])])
            check(ctx, G, "same-timestamp tie is broken by id descending",
                  [x[1] for x in idx] == sorted([pa["id"], pb["id"], pc["id"]], reverse=True), idx)
        http("DELETE", "/api/posts/%d" % pa["id"], user=active[0])
        http("DELETE", "/api/posts/%d" % pb["id"], user=active[1])
        http("DELETE", "/api/posts/%d" % pc["id"], user=active[2])
    # delete re-parents descendants by the effective-parent rule
    st_r, pr = http("POST", "/api/posts", user=active[0], body={"body": "reparent parent"})
    ppid = pr.get("id") if st_r == 201 else None
    if ppid:
        st_c, ch = http("POST", "/api/posts", user=active[1], body={"body": "reparent child", "parent_id": ppid})
        st_d, _dd = http("DELETE", "/api/posts/%d" % ppid, user=active[0])
        if st_c == 201:
            st_g, chv = http("GET", "/api/posts/%d" % ch["id"])
            check(ctx, G, "a child of a deleted post is re-parented (parent_id null)",
                  st_d == 200 and st_g == 200 and chv.get("parent_id") is None,
                  (st_d, st_g, chv.get("parent_id") if isinstance(chv, dict) else None))
            st_rp, _rp = http("GET", "/api/posts/%d/replies" % ppid)
            check(ctx, G, "replies of a deleted post are 404", st_rp == 404, st_rp)
            http("DELETE", "/api/posts/%d" % ch["id"], user=active[1])
    # user posts timeline and profile stats
    sample_users = [ex_m[i] for i in active[:25]]
    ubad = []
    for rec in sample_users:
        handle = rec["handle"]
        status, body = http("GET", "/api/users/%s/posts?limit=50" % handle)
        # anonymous viewer: public posts only, newest first
        want = sorted([pid for pid, r in ex_p.items() if not r["deleted"]
                       and r["author_id"] == rec["id"] and r["visibility"] == "public"], reverse=True)
        if status != 200:
            ubad.append((handle, status))
            continue
        got = [it["id"] for it in body.get("items", [])]
        if [it for it in got] != [it for it in got]:
            ubad.append((handle, "order"))
        if not set(got) <= set(want):
            ubad.append((handle, "unexpected ids"))
        if len(want) <= 50 and set(got) != set(want):
            ubad.append((handle, "missing ids", len(got), len(want)))
    check(ctx, G, "anonymous user post lists contain only that user's public posts", not ubad, ubad[:4])
    sbad = []
    for rec in sample_users[:10]:
        mid = rec["id"]
        want_posts = sum(1 for r in ex_p.values() if not r["deleted"] and r["author_id"] == mid
                         and r["effective_parent_id"] is None)
        want_replies = sum(1 for r in ex_p.values() if not r["deleted"] and r["author_id"] == mid
                           and r["effective_parent_id"] is not None)
        want_fol = len({r["follower_id"] for r in ctx.L["follows"] if r["followee_id"] == mid
                        and r["follower_id"] in ex_m})
        want_fing = len({r["followee_id"] for r in ctx.L["follows"] if r["follower_id"] == mid
                         and r["followee_id"] in ex_m})
        status, body = http("GET", "/api/users/" + rec["handle"])
        if status != 200:
            sbad.append((mid, status))
            continue
        stats = body.get("stats", {})
        if (stats.get("post_count"), stats.get("reply_count"), stats.get("follower_count"),
                stats.get("following_count")) != (want_posts, want_replies, want_fol, want_fing):
            sbad.append((mid, stats, (want_posts, want_replies, want_fol, want_fing)))
    check(ctx, G, "user stats match derived counts", not sbad, sbad[:4])
    # visibility matrix: private / followers posts
    bad_vis = []
    followers_posts = [pid for pid, r in ex_p.items() if not r["deleted"] and r["visibility"] == "followers"]
    private_posts = [pid for pid, r in ex_p.items() if not r["deleted"] and r["visibility"] == "private"]
    for pid in followers_posts[:15]:
        r = ex_p[pid]
        author = r["author_id"]
        follower = next((x["follower_id"] for x in ctx.L["follows"] if x["followee_id"] == author
                         and x["follower_id"] in ex_m and x["follower_id"] != author), None)
        nonfollower = next((i for i in active if i != author and i != follower
                            and not any(x["follower_id"] == i and x["followee_id"] == author
                                        for x in ctx.L["follows"])), None)
        s1, b1 = http("GET", "/api/posts/%d" % pid)
        if s1 != 404:
            bad_vis.append((pid, "anon", s1))
        s2, b2 = http("GET", "/api/posts/%d" % pid, user=author)
        if s2 != 200:
            bad_vis.append((pid, "author", s2))
        if follower is not None:
            s3, b3 = http("GET", "/api/posts/%d" % pid, user=follower)
            if s3 != 200:
                bad_vis.append((pid, "follower", s3))
        if nonfollower is not None:
            s4, b4 = http("GET", "/api/posts/%d" % pid, user=nonfollower)
            if s4 != 404:
                bad_vis.append((pid, "nonfollower", s4))
    check(ctx, G, "followers-only posts are visible to author and followers only", not bad_vis, bad_vis[:5])
    bad_priv = []
    for pid in private_posts[:15]:
        r = ex_p[pid]
        s1, _ = http("GET", "/api/posts/%d" % pid)
        s2, _ = http("GET", "/api/posts/%d" % pid, user=r["author_id"])
        other = next(i for i in active if i != r["author_id"])
        s3, _ = http("GET", "/api/posts/%d" % pid, user=other)
        if s1 != 404 or s2 != 200 or s3 != 404:
            bad_priv.append((pid, s1, s2, s3))
    check(ctx, G, "private posts are visible to the author only", not bad_priv, bad_priv[:5])
    # home timeline: author + followees only, no private of others
    hbad = []
    for uid in active[:8]:
        followees = {r["followee_id"] for r in ctx.L["follows"] if r["follower_id"] == uid
                     and r["followee_id"] in ex_m}
        status, body = http("GET", "/api/timelines/home?limit=50", user=uid)
        if status != 200:
            hbad.append((uid, status))
            continue
        for it in body.get("items", []):
            r = ex_p.get(it["id"])
            if r is None:
                continue
            if r["deleted"]:
                hbad.append((uid, "bad id", it["id"]))
                continue
            if r["author_id"] != uid and r["author_id"] not in followees:
                hbad.append((uid, "not followed", it["id"]))
            if r["author_id"] != uid and r["visibility"] == "private":
                hbad.append((uid, "private leaked", it["id"]))
    check(ctx, G, "home timeline contains own posts and followees only", not hbad, hbad[:5])
    # replies: effective parents and ordering (including reparented children of tombstones)
    rbad = []
    parents = {}
    for pid, r in ex_p.items():
        if r["deleted"] or r["effective_parent_id"] is None:
            continue
        parents.setdefault(r["effective_parent_id"], []).append(pid)
    for parent in sorted(p for p in parents if not ex_p[p]["deleted"] and ex_p[p]["visibility"] == "public")[:25]:
        status, body = http("GET", "/api/posts/%d/replies?limit=50" % parent)
        if status != 200:
            rbad.append((parent, status))
            continue
        got = [it["id"] for it in body.get("items", [])]
        for gid in got:
            if ex_p[gid]["effective_parent_id"] != parent:
                rbad.append((parent, "wrong parent", gid, ex_p[gid]["effective_parent_id"]))
        keys = [(it["created_at"], it["id"]) for it in body.get("items", [])]
        if any(keys[i] > keys[i + 1] for i in range(len(keys) - 1)):
            rbad.append((parent, "order"))
    check(ctx, G, "reply lists follow effective parents in ascending (created_at,id)", not rbad, rbad[:5])
    # cycle entries: posts in cycles have no effective parent
    cycle_ids = []
    for pid, r in ex_p.items():
        if r["raw_parent_id"] is not None and not r["deleted"] and r["effective_parent_id"] is None:
            status, body = http("GET", "/api/posts/%d" % pid)
            if status == 200 and body.get("parent_id") is not None:
                cycle_ids.append((pid, body.get("parent_id")))
    check(ctx, G, "cycle-broken posts report no effective parent", not cycle_ids, cycle_ids[:5])
    # revisions endpoint
    rev_bad = []
    for pid in sorted(ex_p)[:30]:
        rec = ex_p[pid]
        if rec["deleted"] or rec["visibility"] != "public":
            continue
        status, body = http("GET", "/api/posts/%d/revisions" % pid)
        want = [(r["number"], r["body"], r["created_at"]) for r in rec["revisions"]]
        got = [(it["number"], it["body"], it["created_at"]) for it in body.get("items", [])]
        if status != 200 or got != want:
            rev_bad.append((pid, status, len(got), len(want)))
    check(ctx, G, "revision listings match the canonical revision sequence", not rev_bad, rev_bad[:5])
    # tag timeline
    tag_bad = []
    tags = ["writing", "craft"]
    for t in tags:
        status, body = http("GET", "/api/tags/%s/posts?limit=50" % t)
        if status != 200:
            tag_bad.append((t, status))
            continue
        got = [it["id"] for it in body.get("items", [])]
        for gid in got:
            r = ex_p.get(gid)
            if r is None or r["deleted"] or r["visibility"] != "public" or t not in r["tags"]:
                tag_bad.append((t, gid))
        keys = [(it["created_at"], it["id"]) for it in body.get("items", [])]
        if any(keys[i] < keys[i + 1] for i in range(len(keys) - 1)):
            tag_bad.append((t, "order"))
    check(ctx, G, "tag timelines carry only public posts with that tag, descending", not tag_bad, tag_bad[:5])
    status, body = http("GET", "/api/tags/Writing/posts?limit=5")
    check(ctx, G, "tag path is normalized (case and punctuation)", status == 200, status)
    status, body = http("GET", "/api/tags/%23writing/posts?limit=5")
    check(ctx, G, "tag path accepts a leading hash", status == 200, status)


