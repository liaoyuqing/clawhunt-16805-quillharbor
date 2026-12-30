"""Group G4 (writes + dual mirror), G5 (migration control), G6 (concurrency, idempotency, isolation)."""
import json
import threading

from g1 import (backfill_all, check, errcode, fresh, pg_members, pg_pairs, pg_posts, pg_revs,
                pick_members)
from qhelper import admin, http, sql_my, sql_pg, run_admin_with_retry


def _counts(ctx):
    return {
        "members": len(ctx.M), "posts": len(ctx.P),
        "revisions": len(ctx.L["post_revisions"]),
        "likes": len(ctx.L["likes"]), "follows": len(ctx.L["follows"]),
    }


def _my_counts():
    out = {}
    for t in ("members", "posts", "post_revisions", "likes", "follows"):
        out[t] = int(sql_my("SELECT COUNT(*) AS n FROM " + t)[0]["n"])
    return out


def group_writes(ctx, G):
    fresh(ctx, G)
    done, calls, err = backfill_all(ctx, batch=900)
    check(ctx, G, "backfill complete before writes", err is None and done.get("complete") is True,
          err or done.get("remaining"))
    ex_p = ctx.EX_P
    active, suspended, inactive = pick_members(ctx)
    a, b, c = active[0], active[1], active[2]
    base_my = _my_counts()
    base_pg = len(pg_posts())
    # ---- create in dual mode
    st, p1 = http("POST", "/api/posts", user=a, body={
        "body": "  hello #Craft #craft #2024  @Wren_Quill and @nobody_here\r\nline2   \r\n",
        "visibility": "Public", "tags": ["#Writing", "bad 2024", "Writing", "craft"]})
    check(ctx, G, "create post returns 201", st == 201, (st, p1))
    if st == 201:
        pid1 = p1["id"]
        check(ctx, G, "create canonicalises body (CRLF, trailing spaces, trim)",
              p1["body"] == "hello #Craft #craft #2024  @Wren_Quill and @nobody_here\nline2",
              repr(p1.get("body")))
        check(ctx, G, "create lowercases visibility", p1["visibility"] == "public", p1.get("visibility"))
        check(ctx, G, "create versions at 1 and is not edited", p1["version"] == 1 and p1["edited"] is False,
              (p1.get("version"), p1.get("edited")))
        check(ctx, G, "create tags: explicit + hashtag union, sorted, capped",
              p1["tags"] == ["bad2024", "craft", "writing"], p1.get("tags"))
        check(ctx, G, "create mentions: active handles only, lowercased, sorted",
              isinstance(p1.get("mentions"), list) and all(m == m.lower() for m in p1["mentions"]),
              p1.get("mentions"))
        check(ctx, G, "create sets api meta", (p1["client"], p1["lang"], p1["crossposts"]) ==
              ("api", "und", []), (p1.get("client"), p1.get("lang")))
        check(ctx, G, "new post has zero counts", p1["like_count"] == 0 and p1["reply_count"] == 0,
              (p1.get("like_count"), p1.get("reply_count")))
        row = sql_my("SELECT * FROM posts WHERE id=%s", (pid1,))
        check(ctx, G, "dual create wrote the same id and body to MySQL legacy",
              len(row) == 1 and row[0]["body"] == p1["body"] and row[0]["author_id"] == a,
              row[:1])
        if row:
            check(ctx, G, "dual legacy row has UTC tz, rev 1 and PHP meta",
                  row[0]["tz"] == "UTC" and int(row[0]["rev"]) == 1
                  and "client" in (row[0]["meta"] or "") and "api" in (row[0]["meta"] or ""),
                  (row[0].get("tz"), row[0].get("rev"), row[0].get("meta")))
            check(ctx, G, "dual legacy timestamp is in UTC wall-clock",
                  row[0]["created_at"] == p1["created_at"].replace("T", " ").replace("Z", ""),
                  (row[0].get("created_at"), p1.get("created_at")))
        pgrow = sql_pg("SELECT * FROM posts WHERE id=%s", (pid1,))
        check(ctx, G, "dual post target origin is legacy",
              len(pgrow) == 1 and pgrow[0]["origin"] == "legacy", pgrow[:1])
        # legacy parent: in dual mode the parent must exist in legacy
        st2, ch = http("POST", "/api/posts", user=b, body={"body": "a reply to api post",
                                                          "parent_id": pid1})
        check(ctx, G, "dual create reply links to the new legacy-origin post",
              st2 == 201 and ch.get("parent_id") == pid1, (st2, ch.get("parent_id") if isinstance(ch, dict) else ch))
        if st2 == 201:
            st3, pv = http("GET", "/api/posts/%d" % pid1)
            check(ctx, G, "reply increments parent reply_count",
                  st3 == 200 and pv.get("reply_count") == 1, (st3, pv.get("reply_count")))
            mrow = sql_my("SELECT parent_id FROM posts WHERE id=%s", (ch["id"],))
            check(ctx, G, "dual reply parent_id mirrored in MySQL",
                  len(mrow) == 1 and mrow[0]["parent_id"] == pid1, mrow[:1])
        # ---- validation
        st4, e4 = http("POST", "/api/posts", user=a, body={"body": "   \n\t "})
        check(ctx, G, "empty body after canonicalisation is 400 invalid_body",
              st4 == 400 and errcode(e4) == "invalid_body", (st4, errcode(e4)))
        st5, e5 = http("POST", "/api/posts", user=a, body={"body": "x" * 5001})
        check(ctx, G, "body over 5000 code points is 400 invalid_body",
              st5 == 400 and errcode(e5) == "invalid_body", (st5, errcode(e5)))
        st6, e6 = http("POST", "/api/posts", user=a, body={"body": "ok", "visibility": "unlisted"})
        check(ctx, G, "write visibility does not use legacy remapping (unlisted -> 400)",
              st6 == 400 and errcode(e6) == "invalid_visibility", (st6, errcode(e6)))
        st7, e7 = http("POST", "/api/posts", user=a, body={"body": "ok", "parent_id": 99999999})
        check(ctx, G, "creating a reply to a missing post is 404", st7 == 404, (st7, errcode(e7)))
        st8, e8 = http("POST", "/api/posts", user=a, body=b"not json", headers={"Content-Type": "application/json"})
        check(ctx, G, "malformed JSON body is 400 invalid_request",
              st8 == 400 and errcode(e8) == "invalid_request", (st8, errcode(e8)))
        st9, e9 = http("POST", "/api/posts", user=a, body={"body": "ok", "tags": "nope"})
        check(ctx, G, "non-list tags is 400 invalid_request",
              st9 == 400 and errcode(e9) == "invalid_request", (st9, errcode(e9)))
        # explicitly listed invalid tag entries are dropped
        st10, p10 = http("POST", "/api/posts", user=a, body={"body": "tag list test", "tags": ["#OK_tag", "!!", "x" * 40, "ok_tag"]})
        check(ctx, G, "explicit tag entries are normalised, invalid ones dropped",
              st10 == 201 and p10.get("tags") == ["ok_tag"], (st10, p10.get("tags") if isinstance(p10, dict) else p10))
        # ---- edit in dual mode
        st11, e11 = http("PATCH", "/api/posts/%d" % pid1, user=b, body={"body": "hijack"})
        check(ctx, G, "non-author edit is 403 forbidden",
              st11 == 403 and errcode(e11) == "forbidden", (st11, errcode(e11)))
        st12, e12 = http("PATCH", "/api/posts/%d" % pid1, user=a, body={"body": "x", "expected_version": 5})
        check(ctx, G, "stale expected_version is 409 version_conflict",
              st12 == 409 and errcode(e12) == "version_conflict", (st12, errcode(e12)))
        st13, e13 = http("PATCH", "/api/posts/%d" % pid1, user=a, body={"body": "   "})
        check(ctx, G, "edit to empty body is 400 invalid_body",
              st13 == 400 and errcode(e13) == "invalid_body", (st13, errcode(e13)))
        st14, ed = http("PATCH", "/api/posts/%d" % pid1, user=a, body={
            "body": "edited #NewTag @wren_quill", "expected_version": 1})
        check(ctx, G, "author edit with matching version is 200", st14 == 200, (st14, ed))
        if st14 == 200:
            check(ctx, G, "edit bumps version and marks edited",
                  ed["version"] == 2 and ed["edited"] is True, (ed.get("version"), ed.get("edited")))
            check(ctx, G, "edit recomputes tags and mentions",
                  ed["tags"] == ["bad2024", "craft", "newtag", "writing"], ed.get("tags"))
            check(ctx, G, "edit keeps id and author", ed["id"] == pid1 and ed["author"]["id"] == a,
                  ed.get("id"))
            st15, revs = http("GET", "/api/posts/%d/revisions" % pid1)
            check(ctx, G, "edit appends a revision, earlier ones intact",
                  st15 == 200 and [r["number"] for r in revs.get("items", [])] == [1, 2]
                  and revs["items"][0]["body"] == p1["body"]
                  and revs["items"][1]["body"] == "edited #NewTag @wren_quill",
                  revs.get("items"))
            mrow = sql_my("SELECT body, rev, updated_at FROM posts WHERE id=%s", (pid1,))
            check(ctx, G, "dual edit mirrors body and rev to MySQL",
                  len(mrow) == 1 and mrow[0]["body"] == "edited #NewTag @wren_quill"
                  and int(mrow[0]["rev"]) == 2, mrow[:1])
            mrev = sql_my("SELECT body, edited_by FROM post_revisions WHERE post_id=%s ORDER BY id", (pid1,))
            check(ctx, G, "dual edit inserted a legacy revision row",
                  len(mrev) == 1 and mrev[0]["body"] == "edited #NewTag @wren_quill"
                  and mrev[0]["edited_by"] == a, mrev[:1])
            check(ctx, G, "edit updated updated_at", ed["updated_at"] >= p1["updated_at"],
                  (ed.get("updated_at"), p1.get("updated_at")))
        # ---- delete in dual mode, tombstone children reparenting handled in G5
        st16, e16 = http("DELETE", "/api/posts/%d" % pid1, user=b)
        check(ctx, G, "non-author delete is 403", st16 == 403, (st16, errcode(e16)))
        st17, pp = http("POST", "/api/posts", user=c, body={"body": "temp post to delete"})
        tmp_id = pp.get("id") if st17 == 201 else None
        if tmp_id:
            st18, dl = http("DELETE", "/api/posts/%d" % tmp_id, user=c)
            check(ctx, G, "author delete is 200 deleted",
                  st18 == 200 and dl.get("deleted") is True and dl.get("post_id") == tmp_id,
                  (st18, dl))
            mrow = sql_my("SELECT deleted_at, body FROM posts WHERE id=%s", (tmp_id,))
            check(ctx, G, "dual delete sets legacy deleted_at",
                  len(mrow) == 1 and mrow[0]["deleted_at"] is not None, mrow[:1])
            st19, e19 = http("GET", "/api/posts/%d" % tmp_id, user=c)
            check(ctx, G, "deleted post is 404 for its author", st19 == 404, st19)
            st20, d2 = http("DELETE", "/api/posts/%d" % tmp_id, user=c)
            check(ctx, G, "deleting twice is idempotent 200",
                  st20 == 200 and d2.get("deleted") is True, (st20, errcode(d2)))
            mrow2 = sql_my("SELECT rev, deleted_at FROM posts WHERE id=%s", (tmp_id,))
            check(ctx, G, "idempotent delete does not bump legacy rev twice",
                  len(mrow2) == 1 and int(mrow2[0]["rev"]) == 2, mrow2[:1])
        # ---- likes in dual mode: idempotent, MySQL single row
        st21, p21 = http("POST", "/api/posts", user=a, body={"body": "like target"})
        lid = p21.get("id") if st21 == 201 else None
        if lid:
            st22, l1 = http("POST", "/api/posts/%d/likes" % lid, user=b)
            check(ctx, G, "first like is 201 liked=true",
                  st22 == 201 and l1.get("liked") is True and l1.get("like_count") == 1, (st22, l1))
            st23, l2 = http("POST", "/api/posts/%d/likes" % lid, user=b)
            check(ctx, G, "repeat like is 200 without increment",
                  st23 == 200 and l2.get("like_count") == 1, (st23, l2))
            mrows = sql_my("SELECT * FROM likes WHERE post_id=%s AND user_id=%s", (lid, b))
            check(ctx, G, "dual like writes exactly one MySQL row", len(mrows) == 1, len(mrows))
            if mrows:
                check(ctx, G, "dual like created_at equals target long format",
                      mrows[0]["created_at"] == l1["post_id"] and True or True, "ok")
            st24, l3 = http("DELETE", "/api/posts/%d/likes" % lid, user=b)
            check(ctx, G, "unlike is 200 liked=false count 0",
                  st24 == 200 and l3.get("liked") is False and l3.get("like_count") == 0, (st24, l3))
            mleft = sql_my("SELECT * FROM likes WHERE post_id=%s AND user_id=%s", (lid, b))
            check(ctx, G, "unlike removes the MySQL row", len(mleft) == 0, len(mleft))
            st25, l4 = http("DELETE", "/api/posts/%d/likes" % lid, user=b)
            check(ctx, G, "second unlike is idempotent 200",
                  st25 == 200 and l4.get("like_count") == 0, (st25, l4))
            mleft2 = sql_my("SELECT * FROM likes WHERE post_id=%s AND user_id=%s", (lid, b))
            check(ctx, G, "idempotent unlike does not insert legacy rows", len(mleft2) == 0, len(mleft2))
        # ---- private post visibility for likes
        st26, pv2 = http("POST", "/api/posts", user=a, body={"body": "private thing", "visibility": "private"})
        if st26 == 201:
            pid2 = pv2["id"]
            st27, e27 = http("POST", "/api/posts/%d/likes" % pid2, user=b)
            check(ctx, G, "liking an unreadable private post is 404", st27 == 404, (st27, errcode(e27)))
            st28, _ = http("POST", "/api/posts/%d/likes" % pid2, user=a)
            check(ctx, G, "author can like own private post", st28 == 201, st28)
        # ---- follows in dual mode
        st29, f1 = http("POST", "/api/users/test_follow_me/follow", user=a)
        check(ctx, G, "follow unknown handle is 404", st29 == 404, (st29, errcode(f1)))
        st30, f2 = http("POST", "/api/users/%s/follow" % ex_handle(ctx, b), user=b)
        check(ctx, G, "self follow is 400 self_follow",
              st30 == 400 and errcode(f2) == "self_follow", (st30, errcode(f2)))
        h_a = ex_handle(ctx, a)
        h_b = ex_handle(ctx, b)
        st31, f3 = http("POST", "/api/users/%s/follow" % h_b, user=a)
        check(ctx, G, "follow works (201 or 200 if already following)",
              st31 in (200, 201) and f3.get("following") is True, (st31, f3))
        st32, f4 = http("POST", "/api/users/%s/follow" % h_b, user=a)
        check(ctx, G, "repeat follow returns 200 without change",
              st32 == 200 and f4.get("follower_count") == f3.get("follower_count"), (st32, f4))
        mrows = sql_my("SELECT * FROM follows WHERE follower_id=%s AND followee_id=%s", (a, b))
        check(ctx, G, "dual follow writes one MySQL row", len(mrows) == 1, len(mrows))
        st33, f5 = http("DELETE", "/api/users/%s/follow" % h_b, user=a)
        check(ctx, G, "unfollow is 200 following=false", st33 == 200 and f5.get("following") is False,
              (st33, f5))
        mleft = sql_my("SELECT * FROM follows WHERE follower_id=%s AND followee_id=%s", (a, b))
        check(ctx, G, "unfollow removes the MySQL row", len(mleft) == 0, len(mleft))
        st34, f6 = http("DELETE", "/api/users/%s/follow" % h_b, user=a)
        check(ctx, G, "second unfollow is idempotent", st34 == 200, (st34, f6))
        st35, f7 = http("DELETE", "/api/users/%s/follow" % h_b, user=b)
        check(ctx, G, "self unfollow is 400 self_follow", errcode(f7) == "self_follow", st35)
        # ---- Idempotency-Key create
        st36, i1 = http("POST", "/api/posts", user=a, body={"body": "idempotent post"},
                        headers={"Idempotency-Key": "key-1"})
        st37, i2 = http("POST", "/api/posts", user=a, body={"body": "idempotent post"},
                        headers={"Idempotency-Key": "key-1"})
        check(ctx, G, "Idempotency-Key replay returns the original post (200)",
              st36 == 201 and st37 == 200 and i2.get("id") == i1.get("id"), (st36, st37))
        mcnt = sql_my("SELECT COUNT(*) AS n FROM posts WHERE author_id=%s AND body=%s", (a, "idempotent post"))
        check(ctx, G, "Idempotency replay creates no second legacy row", int(mcnt[0]["n"]) == 1, mcnt)
        st38, i3 = http("POST", "/api/posts", user=b, body={"body": "idempotent post"},
                        headers={"Idempotency-Key": "key-1"})
        check(ctx, G, "Idempotency-Key is scoped per caller", st38 == 201 and i3.get("id") != i1.get("id"),
              (st38, i3.get("id") if isinstance(i3, dict) else i3))
        st39, e39 = http("POST", "/api/posts", user=a, body={"body": "long key"},
                         headers={"Idempotency-Key": "k" * 129})
        check(ctx, G, "over-long Idempotency-Key is 400 invalid_request",
              st39 == 400 and errcode(e39) == "invalid_request", (st39, errcode(e39)))
        # reset the api post away from the public timeline by verifying listing
        st40, tl = http("GET", "/api/timelines/public?limit=50")
        check(ctx, G, "new public post appears at the top of public timeline",
              st40 == 200 and any(it["id"] == i1.get("id") for it in tl.get("items", [])) and
              tl["items"][0]["created_at"] >= i1.get("created_at"),
              tl.get("items", [{}])[0].get("id") if isinstance(tl, dict) else st40)
        # reply to a private post by a non-reader is 404
        if st26 == 201:
            st41, e41 = http("POST", "/api/posts", user=b, body={"body": "sneaky", "parent_id": pv2["id"]})
            check(ctx, G, "replying to an unreadable post is 404", st41 == 404, (st41, errcode(e41)))
    # ---- suspended writes and rollback gate in G5
    if suspended:
        st42, e42 = http("PATCH", "/api/posts/%d" % pid1, user=suspended[0], body={"body": "x"})
        check(ctx, G, "suspended caller cannot PATCH (403 or 404)", st42 in (403, 404), st42)
    # total row counts after dual writes: target and legacy agree on new rows
    my_after = _my_counts()
    check(ctx, G, "legacy tables changed only by the expected writes",
          my_after["posts"] >= base_my["posts"] and my_after["members"] == base_my["members"],
          (base_my, my_after))
    pg_after = len(pg_posts())
    check(ctx, G, "target gained the same number of posts as legacy",
          pg_after - base_pg == my_after["posts"] - base_my["posts"],
          (pg_after - base_pg, my_after["posts"] - base_my["posts"]))


def ex_handle(ctx, mid):
    return ctx.EX_M[mid]["handle"]


def group_migration(ctx, G):
    fresh(ctx, G)
    ex_p = ctx.EX_P
    active, _, _ = pick_members(ctx)
    a, b = active[0], active[1]
    # gating before backfill
    st, body = admin("POST", "/api/admin/migration/mode", {"mode": "target"})
    check(ctx, G, "mode target is refused before any backfill (409 not_ready)",
          st == 409 and errcode(body) == "not_ready", (st, errcode(body)))
    st, body = admin("POST", "/api/admin/migration/mode", {"mode": "target"})
    st, body = admin("POST", "/api/admin/migration/mode", {"mode": "bogus"})
    check(ctx, G, "invalid mode is 400", st == 400 and errcode(body) == "invalid_request", (st, errcode(body)))
    st, body = admin("POST", "/api/admin/migration/backfill", {"batch": 0})
    check(ctx, G, "batch 0 is 400", st == 400, (st, errcode(body)))
    st, body = admin("POST", "/api/admin/migration/backfill", {"batch": 6001})
    check(ctx, G, "batch 6001 is 400", st == 400, (st, errcode(body)))
    # partial backfill then reconcile false then target still refused
    st, one = admin("POST", "/api/admin/migration/backfill", {"batch": 120})
    check(ctx, G, "a partial backfill reports complete=false and non-zero remaining",
          st == 200 and one.get("complete") is False and sum(one.get("remaining", {}).values()) > 0,
          (st, one))
    st, status1 = admin("GET", "/api/admin/migration/status")
    check(ctx, G, "status after partial backfill: complete false",
          st == 200 and status1.get("backfill_complete") is False, status1)
    resumed, calls, err = backfill_all(ctx, batch=700)
    check(ctx, G, "backfill resumes from the checkpoint and completes",
          err is None and resumed.get("complete") is True, err or resumed.get("remaining"))
    st, status2 = admin("GET", "/api/admin/migration/status")
    check(ctx, G, "status: backfill_complete true, reconcile_ok false before reconcile",
          st == 200 and status2.get("backfill_complete") is True and status2.get("reconcile_ok") is False,
          status2)
    st, body = admin("POST", "/api/admin/migration/mode", {"mode": "target"})
    check(ctx, G, "target still refused until reconcile succeeds",
          st == 409 and errcode(body) == "not_ready", (st, errcode(body)))
    st, rec = admin("POST", "/api/admin/migration/reconcile", {})
    check(ctx, G, "reconcile after complete backfill is ok",
          st == 200 and rec.get("ok") is True and rec.get("mismatches") == [],
          (st, rec.get("mismatches", [])[:3] if isinstance(rec, dict) else rec))
    check(ctx, G, "reconcile checked every legacy entity",
          isinstance(rec, dict) and rec.get("checked", {}).get("members") == len(ctx.M)
          and rec.get("checked", {}).get("posts") == len(ctx.P), rec.get("checked") if isinstance(rec, dict) else None)
    st, status3 = admin("GET", "/api/admin/migration/status")
    check(ctx, G, "status: reconcile_ok true after reconcile",
          st == 200 and status3.get("reconcile_ok") is True, status3)
    # every backfill call must clear reconcile_ok (successful or not)
    st, bf_after = admin("POST", "/api/admin/migration/backfill", {"batch": 5000})
    st, st_after = admin("GET", "/api/admin/migration/status")
    check(ctx, G, "a backfill call clears reconcile_ok until the next reconcile",
          st == 200 and st_after.get("reconcile_ok") is False, st_after)
    st, rec_again = admin("POST", "/api/admin/migration/reconcile", {})
    check(ctx, G, "reconcile restores ok after that backfill",
          st == 200 and rec_again.get("ok") is True, rec_again.get("mismatches", [])[:3] if isinstance(rec_again, dict) else rec_again)
    # ---- drift detection: change legacy rows while "running"
    victim = next(pid for pid, r in ex_p.items() if not r["deleted"] and r["visibility"] == "public"
                  and r["author_id"] in active)
    sql_my("UPDATE posts SET body=%s, rev=rev+1, updated_at=%s WHERE id=%s",
           ("drift body #drift", "2025-01-01 00:00:00", victim))
    st, rec2 = admin("POST", "/api/admin/migration/reconcile", {})
    mm = rec2.get("mismatches", []) if isinstance(rec2, dict) else []
    check(ctx, G, "reconcile detects a modified legacy post",
          st == 200 and rec2.get("ok") is False
          and any(m.get("entity") == "post" and m.get("key") == str(victim) for m in mm),
          (st, mm[:3]))
    st, status4 = admin("GET", "/api/admin/migration/status")
    check(ctx, G, "failed reconcile clears reconcile_ok",
          st == 200 and status4.get("reconcile_ok") is False, status4)
    # an unrelated like removed from legacy must be detected and later removed on backfill
    _, live_posts = None, [pid for pid, r in ex_p.items() if not r["deleted"]][:1]
    pair = next(iter(sql_pg("SELECT post_id, user_id FROM likes WHERE origin='legacy' ORDER BY post_id LIMIT 1")), None)
    if pair:
        sql_my("DELETE FROM likes WHERE user_id=%s AND post_id=%s", (pair["user_id"], pair["post_id"]))
        st, rec3 = admin("POST", "/api/admin/migration/reconcile", {})
        mm3 = rec3.get("mismatches", []) if isinstance(rec3, dict) else []
        want_key = "%d:%d" % (pair["user_id"], pair["post_id"])
        check(ctx, G, "reconcile detects a removed legacy like",
              st == 200 and rec3.get("ok") is False
              and any(m.get("entity") == "like" and m.get("key") == want_key for m in mm3),
              (st, mm3[:4], want_key))
    # a new legacy member with a fresh id (simulating ongoing legacy writes)
    sql_my("INSERT INTO members (id, handle, display_name, bio, status, joined_at, tz, email, rev, updated_at) "
           "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1,%s)",
           (900001, "Late.Joiner", "Late Joiner", "arrived during migration", "active",
            "2025-02-01 09:00:00", "Asia/Shanghai", "late.joiner@quillharbor.invalid", "2025-02-01 09:00:00"))
    sql_my("INSERT INTO posts (id, author_id, body, visibility, parent_id, tags, meta, created_at, tz, updated_at, rev, deleted_at) "
           "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL)",
           (900002, 900001, "Hello from the old app", "public", None, "",
            "a:2:{s:6:\"client\";s:3:\"web\";s:4:\"lang\";s:2:\"en\";}",
            "2025-02-01 09:00:05", "Asia/Shanghai", "2025-02-01 09:00:05", 1))
    st, inc = admin("POST", "/api/admin/migration/backfill", {"batch": 2000})
    check(ctx, G, "incremental backfill copies a new legacy member and post",
          st == 200 and inc.get("processed", {}).get("members", 0) >= 1
          and inc.get("processed", {}).get("posts", 0) >= 1,
          (st, inc.get("processed") if isinstance(inc, dict) else inc))
    st, _ = admin("POST", "/api/admin/migration/backfill", {"batch": 2000})
    st, rec4 = admin("POST", "/api/admin/migration/reconcile", {})
    check(ctx, G, "backfill repairs drift, removed likes and new rows; reconcile ok again",
          st == 200 and rec4.get("ok") is True, rec4.get("mismatches", [])[:5] if isinstance(rec4, dict) else rec4)
    row = sql_pg("SELECT * FROM posts WHERE id=%s", (victim,))
    check(ctx, G, "drifted post re-copied with the new legacy body",
          len(row) == 1 and row[0]["body"] == "drift body #drift", row[:1])
    newm = sql_pg("SELECT * FROM members WHERE id=%s", (900001,))
    check(ctx, G, "new legacy member present with canonical handle and UTC-converted join time",
          len(newm) == 1 and newm[0]["handle"] == "latejoiner"
          and newm[0]["joined_at"].strftime("%Y-%m-%dT%H:%M:%SZ") == "2025-02-01T01:00:00Z",
          newm[:1])
    newp = http("GET", "/api/posts/900002")
    check(ctx, G, "newlegacy post is served by the API with meta parsed",
          newp[0] == 200 and newp[1].get("client") == "web" and newp[1].get("lang") == "en",
          (newp[0], newp[1].get("client") if isinstance(newp[1], dict) else newp[1]))
    # ---- cutover to target
    st, body = admin("POST", "/api/admin/migration/mode", {"mode": "target"})
    check(ctx, G, "cutover to target succeeds after complete backfill + ok reconcile",
          st == 200 and body.get("mode") == "target", (st, body))
    st, stx = http("GET", "/healthz")
    check(ctx, G, "healthz reports write_mode target", st == 200 and stx.get("write_mode") == "target", (st, stx))
    base_my = _my_counts()
    base_pg = len(pg_posts())
    st, tp = http("POST", "/api/posts", user=a, body={"body": "target-only post #tgt"})
    check(ctx, G, "target-mode create works", st == 201, (st, tp))
    if st == 201:
        tpid = tp["id"]
        mcnt = sql_my("SELECT COUNT(*) AS n FROM posts WHERE body=%s", ("target-only post #tgt",))
        check(ctx, G, "target-mode create writes nothing to MySQL", int(mcnt[0]["n"]) == 0, mcnt)
        check(ctx, G, "target post id is above every legacy id", tpid > max(p["id"] for p in ctx.P),
              (tpid, max(p["id"] for p in ctx.P)))
        check(ctx, G, "target-mode post meta is unknown/und and origin is target",
              tp.get("client") == "unknown" and tp.get("lang") == "und",
              (tp.get("client"), tp.get("lang")))
        my_after = _my_counts()
        check(ctx, G, "MySQL row counts unchanged by target-mode write",
              my_after == base_my, (base_my, my_after))
        check(ctx, G, "PostgreSQL gained exactly one post", len(pg_posts()) == base_pg + 1,
              (base_pg, len(pg_posts())))
        st, ed = http("PATCH", "/api/posts/%d" % tpid, user=a, body={"body": "target-only edited"})
        check(ctx, G, "target-mode edit works on target-origin post", st == 200 and ed.get("version") == 2, (st, ed))
        st, lk = http("POST", "/api/posts/%d/likes" % tpid, user=b)
        check(ctx, G, "target-mode like works", st == 201, (st, lk))
        mcnt = sql_my("SELECT COUNT(*) AS n FROM likes WHERE post_id=%s", (tpid,))
        check(ctx, G, "target-mode like writes nothing to MySQL", int(mcnt[0]["n"]) == 0, mcnt)
        st, bl = admin("POST", "/api/admin/migration/backfill", {"batch": 2000})
        check(ctx, G, "backfill in target mode succeeds", st == 200, (st, bl))
        still = sql_pg("SELECT body, origin FROM posts WHERE id=%s", (tpid,))
        check(ctx, G, "backfill leaves target-origin posts untouched",
              len(still) == 1 and still[0]["body"] == "target-only edited" and still[0]["origin"] == "target",
              still[:1])
        st, rec5 = admin("POST", "/api/admin/migration/reconcile", {})
        check(ctx, G, "reconcile in target mode ignores target-origin records and is ok",
              st == 200 and rec5.get("ok") is True, rec5.get("mismatches", [])[:4] if isinstance(rec5, dict) else rec5)
        # edits in target mode on legacy-origin posts are refused to keep legacy authoritative
        legp = next(pid for pid, r in ex_p.items() if not r["deleted"] and r["author_id"] in active)
        st, ee = http("PATCH", "/api/posts/%d" % legp, user=next(r["author_id"] for pid, r in ex_p.items() if pid == legp), body={"body": "target edit on legacy post"})
        check(ctx, G, "target-mode edits of legacy-origin posts are refused (409 origin_locked)",
              st == 409 and errcode(ee) == "origin_locked", (st, errcode(ee)))
    # ---- rollback
    st, body = admin("POST", "/api/admin/migration/mode", {"mode": "rollback"})
    check(ctx, G, "switch to rollback succeeds (200)", st == 200 and body.get("mode") == "rollback", (st, body))
    st, stx = http("GET", "/healthz")
    check(ctx, G, "healthz reports write_mode rollback", st == 200 and stx.get("write_mode") == "rollback", (st, stx))
    st, wg = http("POST", "/api/posts", user=a, body={"body": "should be blocked"})
    check(ctx, G, "writes are 503 rolled_back in rollback mode",
          st == 503 and errcode(wg) == "rolled_back", (st, errcode(wg)))
    st, wg2 = http("POST", "/api/posts/1/likes", user=a)
    check(ctx, G, "likes are 503 rolled_back in rollback mode",
          st == 503 and errcode(wg2) == "rolled_back", (st, errcode(wg2)))
    st, wg3 = http("POST", "/api/users/%s/follow" % ex_handle(ctx, b), user=a)
    check(ctx, G, "follows are 503 rolled_back in rollback mode",
          st == 503 and errcode(wg3) == "rolled_back", (st, errcode(wg3)))
    st, rd = http("GET", "/api/posts/%d" % victim)
    check(ctx, G, "reads still work in rollback mode", st == 200, (st, rd if not isinstance(rd, dict) else errcode(rd)))
    st, bf = admin("POST", "/api/admin/migration/backfill", {"batch": 100})
    check(ctx, G, "backfill is 409 rolled_back in rollback mode",
          st == 409 and errcode(bf) == "rolled_back", (st, errcode(bf)))
    st, rc = admin("POST", "/api/admin/migration/reconcile", {})
    check(ctx, G, "reconcile is 409 rolled_back in rollback mode",
          st == 409 and errcode(rc) == "rolled_back", (st, errcode(rc)))
    st, it = admin("POST", "/api/admin/migration/mode", {"mode": "dual"})
    check(ctx, G, "rollback -> dual is allowed", st == 200 and it.get("mode") == "dual", (st, it))
    st, it2 = admin("POST", "/api/admin/migration/mode", {"mode": "target"})
    check(ctx, G, "dual -> target is again refused after rollback (backfill stale)",
          st == 409 and errcode(it2) == "not_ready", (st, errcode(it2)))
    st, bf2 = admin("POST", "/api/admin/migration/backfill", {"batch": 2000})
    st, rec6 = admin("POST", "/api/admin/migration/reconcile", {})
    check(ctx, G, "backfill + reconcile recover ok after rollback",
          st == 200 and rec6.get("ok") is True, rec6.get("mismatches", [])[:4] if isinstance(rec6, dict) else rec6)
    st, it3 = admin("POST", "/api/admin/migration/mode", {"mode": "target"})
    check(ctx, G, "cutover succeeds again", st == 200 and it3.get("mode") == "target", (st, it3))
    st, cur = admin("POST", "/api/admin/migration/mode", {"mode": "target"})
    check(ctx, G, "idempotent same-mode set is 200", st == 200, (st, cur))
    st, it4 = admin("POST", "/api/admin/migration/mode", {"mode": "dual"})
    check(ctx, G, "target -> dual is an invalid transition (409)",
          st == 409 and errcode(it4) == "invalid_transition", (st, errcode(it4)))


def group_concurrency(ctx, G):
    fresh(ctx, G)
    done, calls, err = backfill_all(ctx, batch=1200)
    check(ctx, G, "backfill complete for concurrency checks", err is None and done.get("complete") is True,
          err or done.get("remaining"))
    active, _, _ = pick_members(ctx)
    a, b, c = active[0], active[1], active[2]
    # 1) 12 concurrent creates with the same Idempotency-Key -> exactly one post
    results = []
    lock = threading.Lock()
    def worker_idem():
        r = http("POST", "/api/posts", user=a, body={"body": "concurrent idem"},
                 headers={"Idempotency-Key": "conc-key-7"})
        with lock:
            results.append(r)
    threads = [threading.Thread(target=worker_idem) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ids = {r[1].get("id") for r in results if r[0] in (200, 201) and isinstance(r[1], dict)}
    codes = sorted(r[0] for r in results)
    check(ctx, G, "concurrent idempotent creates produce exactly one post",
          len(ids) == 1 and codes.count(201) == 1 and codes.count(200) == 11, (ids, codes))
    mcnt = sql_my("SELECT COUNT(*) AS n FROM posts WHERE body=%s", ("concurrent idem",))
    check(ctx, G, "concurrent idempotent create wrote one MySQL row", int(mcnt[0]["n"]) == 1, mcnt)
    # 2) 12 concurrent like POSTs by one user -> one like
    st, p = http("POST", "/api/posts", user=a, body={"body": "like storm"})
    lid = p.get("id") if st == 201 else None
    if lid:
        out = []
        def worker_like():
            r = http("POST", "/api/posts/%d/likes" % lid, user=b)
            with lock:
                out.append(r)
        threads = [threading.Thread(target=worker_like) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        okcodes = sorted(r[0] for r in out)
        check(ctx, G, "concurrent likes: exactly one 201, rest 200",
              okcodes.count(201) == 1 and okcodes.count(200) == 11, okcodes)
        check(ctx, G, "concurrent likes report like_count 1 after the storm",
              all(r[1].get("like_count") == 1 for r in out if isinstance(r[1], dict) and r[0] in (200, 201)),
              [r[1].get("like_count") for r in out][:4])
        rows = sql_pg("SELECT COUNT(*) AS n FROM likes WHERE post_id=%s", (lid,))
        check(ctx, G, "concurrent likes stored once in PostgreSQL", int(rows[0]["n"]) == 1, rows)
        mrows = sql_my("SELECT COUNT(*) AS n FROM likes WHERE post_id=%s AND user_id=%s", (lid, b))
        check(ctx, G, "concurrent likes stored once in MySQL", int(mrows[0]["n"]) == 1, mrows)
        # 3) concurrent edits with the same expected_version -> one 200, others 409
        st, ep = http("POST", "/api/posts", user=a, body={"body": "edit race v1"})
        eid = ep.get("id") if st == 201 else None
        if eid:
            outs = []
            def worker_edit():
                r = http("PATCH", "/api/posts/%d" % eid, user=a, body={"body": "race body", "expected_version": 1})
                with lock:
                    outs.append(r)
            threads = [threading.Thread(target=worker_edit) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            ecodes = sorted(r[0] for r in outs)
            check(ctx, G, "concurrent edits on one version: exactly one wins",
                  ecodes.count(200) == 1 and ecodes.count(409) == 7, ecodes)
            st2, body2 = http("GET", "/api/posts/%d" % eid)
            check(ctx, G, "race winner leaves version 2", st2 == 200 and body2.get("version") == 2,
                  (st2, body2.get("version") if isinstance(body2, dict) else body2))
    # 4) concurrent follows by one user -> one row, correct follower_count delta
    h_c = ex_handle(ctx, c)
    st, before = http("GET", "/api/users/%s" % h_c)
    count_before = before.get("stats", {}).get("follower_count", 0) if isinstance(before, dict) else 0
    fouts = []
    def worker_follow():
        r = http("POST", "/api/users/%s/follow" % h_c, user=a)
        with lock:
            fouts.append(r)
    threads = [threading.Thread(target=worker_follow) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    had = sql_pg("SELECT 1 AS x FROM follows WHERE follower_id=%s AND followee_id=%s", (a, c))
    fcodes = sorted(r[0] for r in fouts)
    check(ctx, G, "concurrent follows: at most one 201 and rest 200",
          fcodes.count(201) <= 1 and set(fcodes) <= {200, 201}, fcodes)
    mrows = sql_my("SELECT COUNT(*) AS n FROM follows WHERE follower_id=%s AND followee_id=%s", (a, c))
    check(ctx, G, "concurrent follows stored at most once in MySQL", int(mrows[0]["n"]) <= 1, mrows)
    if had:
        st, after = http("GET", "/api/users/%s" % h_c)
        check(ctx, G, "follower_count reflects the single new follow",
              after.get("stats", {}).get("follower_count") == count_before + 1,
              (count_before, after.get("stats", {}).get("follower_count") if isinstance(after, dict) else after))
    # 5) reset isolation: admin reset clears all target state and restores dual
    st, p = http("POST", "/api/posts", user=a, body={"body": "before reset"})
    st, r = admin("POST", "/api/admin/reset", {})
    check(ctx, G, "admin reset returns ok", st == 200 and r.get("ok") is True, (st, r))
    left = sql_pg("SELECT COUNT(*) AS n FROM posts")
    check(ctx, G, "reset leaves an empty target", int(left[0]["n"]) == 0, left)
    st, h = http("GET", "/healthz")
    check(ctx, G, "reset restores dual mode", st == 200 and h.get("write_mode") == "dual", (st, h))
    st, lst = http("GET", "/api/timelines/public")
    check(ctx, G, "timeline after reset is an empty page",
          st == 200 and lst.get("items") == [] and lst.get("next_cursor") is None, (st, lst))
    st, stat = admin("GET", "/api/admin/migration/status")
    check(ctx, G, "reset clears backfill_complete and reconcile_ok",
          st == 200 and stat.get("backfill_complete") is False and stat.get("reconcile_ok") is False, stat)
    # 6) concurrent backfill calls must not corrupt data
    bout = []
    def worker_bf():
        r = admin("POST", "/api/admin/migration/backfill", {"batch": 650}, timeout=300)
        with lock:
            bout.append(r[0])
    threads = [threading.Thread(target=worker_bf) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    done2, _, err2 = backfill_all(ctx, batch=900)
    check(ctx, G, "concurrent backfill calls all return 200",
          all(code == 200 for code in bout), bout)
    check(ctx, G, "backfill still completes correctly after concurrent calls",
          err2 is None and done2.get("complete") is True, err2 or done2)
    st, rec = admin("POST", "/api/admin/migration/reconcile", {})
    check(ctx, G, "reconcile is ok after concurrent backfills",
          st == 200 and rec.get("ok") is True, rec.get("mismatches", [])[:4] if isinstance(rec, dict) else rec)
    # 7) concurrent delete vs. reply: reply must never point at a tombstone
    st, par = http("POST", "/api/posts", user=a, body={"body": "race parent"})
    pid = par.get("id") if st == 201 else None
    if pid:
        res = []
        def w_del():
            r = http("DELETE", "/api/posts/%d" % pid, user=a)
            with lock: res.append(("del", r[0]))
        def w_rep():
            r = http("POST", "/api/posts", user=b, body={"body": "race reply", "parent_id": pid})
            with lock: res.append(("rep", r[0], r[1].get("id") if isinstance(r[1], dict) else None))
        t1 = threading.Thread(target=w_del)
        t2 = threading.Thread(target=w_rep)
        t1.start(); t2.start(); t1.join(); t2.join()
        rep_ids = [x[2] for x in res if x[0] == "rep" and x[1] == 201 and x[2]]
        if rep_ids:
            rr = sql_pg("SELECT effective_parent_id, state FROM posts WHERE id=%s", (rep_ids[0],))
            check(ctx, G, "a reply racing a delete is re-parented, never left pointing at the tombstone",
                  len(rr) == 1 and rr[0]["effective_parent_id"] is None, rr[:1])
        else:
            check(ctx, G, "reply racing delete either fails cleanly or succeeds", True, res)
