"""Resumable, incremental backfill from MySQL legacy rows into PostgreSQL.

Every call takes a consistent snapshot of the legacy tables (canonicalised in
memory), compares it with the target, and applies at most `batch` pending row
operations. Pending work is checkpointed in `backfill_ops` so a small batch
resumes exactly where the previous call stopped. `complete` is reported only by
a call that started with no pending operations and applied none.
"""
import json

from . import canon, store
from .db import my_connect, pg_connect
from .errors import ApiError
from .model import build_members, build_posts, effective_parents, expected_follows, expected_likes

SOURCES = ["members", "posts", "post_revisions", "likes", "follows"]


def _scan(source, offset, batch):
    with my_connect(autocommit=True) as my:
        with my.cursor() as cur:
            cur.execute("SELECT * FROM " + source + " WHERE id > %s ORDER BY id LIMIT %s",
                        (offset, batch))
            return cur.fetchall()


def snapshot():
    data = {}
    for src in SOURCES:
        rows = []
        offset = 0
        while True:
            chunk = _scan(src, offset, 500)
            if not chunk:
                break
            rows.extend(chunk)
            offset = chunk[-1]["id"]
        data[src] = rows
    return data


def load_target(cur):
    cur.execute("SELECT * FROM members")
    members = {r["id"]: r for r in cur.fetchall()}
    cur.execute("SELECT * FROM posts")
    posts = {r["id"]: r for r in cur.fetchall()}
    cur.execute("SELECT * FROM post_revisions ORDER BY post_id, number")
    revs = {}
    for r in cur.fetchall():
        revs.setdefault(r["post_id"], []).append(r)
    cur.execute("SELECT * FROM likes")
    likes = {(r["post_id"], r["user_id"]): r for r in cur.fetchall()}
    cur.execute("SELECT * FROM follows")
    follows = {(r["follower_id"], r["followee_id"]): r for r in cur.fetchall()}
    return members, posts, revs, likes, follows


def iso_or_dt(value):
    from datetime import datetime
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


def _rev_tuple(rec_rev):
    return (rec_rev["number"], rec_rev["body"], canon.fmt_utc(iso_or_dt(rec_rev["created_at"])),
            rec_rev["origin"], rec_rev["legacy_revision_id"])


def _row_rev_tuple(row):
    return (row["number"], row["body"], canon.fmt_utc(row["created_at"]), row["origin"],
            row["legacy_revision_id"])


def diff_ops(t_members, t_posts, t_revs, t_likes, t_follows,
             member_recs, post_recs, like_recs, follow_recs):
    ops = []
    for mid in sorted(member_recs):
        rec = member_recs[mid]
        row = t_members.get(mid)
        if row is not None and row["origin"] == "target":
            continue
        if (row is not None and row["origin"] == "legacy" and row["digest"] == rec["digest"]
                and row["handle"] == rec["handle"]):
            continue
        ops.append(("member", mid))
    for pid in sorted(post_recs):
        rec = post_recs[pid]
        row = t_posts.get(pid)
        if row is not None and row["origin"] == "target":
            continue
        if row is not None and row["origin"] == "legacy" and row["digest"] == rec["digest"]:
            stored = [_row_rev_tuple(r) for r in t_revs.get(pid, [])]
            wanted = [_rev_tuple(r) for r in rec["revisions"]]
            if stored == wanted and int(row["reply_count"]) == rec["reply_count"]:
                continue
        ops.append(("post", pid))
    for key in sorted(like_recs):
        row = t_likes.get(key)
        if row is not None and row["origin"] == "target":
            continue
        if row is None or row["origin"] != "legacy" or row["created_at"] != like_recs[key]:
            ops.append(("like", (key[0], key[1])))
    for key in sorted(t_likes):
        row = t_likes[key]
        if row["origin"] == "legacy" and key not in like_recs:
            ops.append(("unlike", key))
    for key in sorted(follow_recs):
        row = t_follows.get(key)
        if row is not None and row["origin"] == "target":
            continue
        if row is None or row["origin"] != "legacy" or row["created_at"] != follow_recs[key]:
            ops.append(("follow", (key[0], key[1])))
    for key in sorted(t_follows):
        row = t_follows[key]
        if row["origin"] == "legacy" and key not in follow_recs:
            ops.append(("unfollow", key))
    return ops


def _apply_member(cur, mid, rec):
    cur.execute("SELECT id FROM members WHERE handle=%s AND id<>%s", (rec["handle"], mid))
    if cur.fetchone() is not None:
        cur.execute("UPDATE members SET handle=%s WHERE id=%s", ("former_%d" % mid, mid))
    cur.execute(
        "INSERT INTO members (id, handle, display_name, bio, status, joined_at, origin, digest) "
        "VALUES (%s,%s,%s,%s,%s,%s,'legacy',%s) "
        "ON CONFLICT (id) DO UPDATE SET handle=EXCLUDED.handle, "
        "display_name=EXCLUDED.display_name, bio=EXCLUDED.bio, status=EXCLUDED.status, "
        "joined_at=EXCLUDED.joined_at, origin=EXCLUDED.origin, digest=EXCLUDED.digest",
        (mid, rec["handle"], rec["display_name"], rec["bio"], rec["status"],
         iso_or_dt(rec["joined_at"]), rec["digest"]))


def _apply_post(cur, pid, rec):
    cur.execute("DELETE FROM post_revisions WHERE post_id=%s", (pid,))
    cur.execute(
        "INSERT INTO posts (id, author_id, body, visibility, raw_parent_id, "
        "effective_parent_id, created_at, updated_at, deleted_at, state, client, lang, "
        "crossposts, tags, mentions, explicit_tags, version, revision_count, origin, digest, reply_count) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,"
        "'legacy',%s,%s) "
        "ON CONFLICT (id) DO UPDATE SET author_id=EXCLUDED.author_id, body=EXCLUDED.body, "
        "visibility=EXCLUDED.visibility, raw_parent_id=EXCLUDED.raw_parent_id, "
        "effective_parent_id=EXCLUDED.effective_parent_id, created_at=EXCLUDED.created_at, "
        "updated_at=EXCLUDED.updated_at, deleted_at=EXCLUDED.deleted_at, state=EXCLUDED.state, "
        "client=EXCLUDED.client, lang=EXCLUDED.lang, crossposts=EXCLUDED.crossposts, "
        "tags=EXCLUDED.tags, mentions=EXCLUDED.mentions, version=EXCLUDED.version, "
        "revision_count=EXCLUDED.revision_count, origin=EXCLUDED.origin, digest=EXCLUDED.digest, "
        "reply_count=EXCLUDED.reply_count",
        (pid, rec["author_id"], rec["body"], rec["visibility"], rec["raw_parent_id"],
         rec["effective_parent_id"], iso_or_dt(rec["created_at"]), iso_or_dt(rec["updated_at"]),
         iso_or_dt(rec["deleted_at"]) if rec["deleted_at"] else None,
         rec["state"], rec["client"], rec["lang"],
         json.dumps(rec["crossposts"], ensure_ascii=False),
         json.dumps(rec["tags"], ensure_ascii=False),
         json.dumps(rec["mentions"], ensure_ascii=False), json.dumps(rec.get("explicit_tags", []), ensure_ascii=False), rec["version"],
         len(rec["revisions"]), rec["digest"], rec["reply_count"]))
    for rv in rec["revisions"]:
        cur.execute(
            "INSERT INTO post_revisions (post_id, number, body, created_at, origin, "
            "legacy_revision_id) VALUES (%s,%s,%s,%s,%s,%s)",
            (pid, rv["number"], rv["body"], iso_or_dt(rv["created_at"]), rv["origin"],
             rv["legacy_revision_id"]))


def run(batch):
    conn = pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT mode FROM migration_state WHERE id=1")
            mode = cur.fetchone()["mode"]
        if mode == "rollback":
            raise ApiError(409, "rolled_back")
        data = snapshot()
        members = build_members(data["members"])
        posts = build_posts(data["posts"], data["post_revisions"], members)
        member_ids = set(members)
        post_ids = set(posts)
        likes = expected_likes(data["likes"], member_ids, post_ids)
        follows = expected_follows(data["follows"], member_ids)

        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(90310, 99)")
            cur.execute("DELETE FROM backfill_ops")
            t_members, t_posts, t_revs, t_likes, t_follows = load_target(cur)
            ops = diff_ops(t_members, t_posts, t_revs, t_likes, t_follows,
                           members, posts, likes, follows)
            total = len(ops)
            applied = ops[:batch]
            processed = {"members": 0, "posts": 0, "likes": 0, "follows": 0}
            for kind, key in applied:
                if kind == "member":
                    _apply_member(cur, key, members[key])
                    processed["members"] += 1
                elif kind == "post":
                    _apply_post(cur, key, posts[key])
                    processed["posts"] += 1
                elif kind == "like":
                    cur.execute("DELETE FROM likes WHERE post_id=%s AND user_id=%s", (key[0], key[1]))
                    cur.execute("INSERT INTO likes (post_id, user_id, created_at, origin) "
                                "VALUES (%s,%s,%s,'legacy')", (key[0], key[1], likes[key]))
                    processed["likes"] += 1
                elif kind == "unlike":
                    cur.execute("DELETE FROM likes WHERE post_id=%s AND user_id=%s AND origin='legacy'",
                                (key[0], key[1]))
                    processed["likes"] += 1
                elif kind == "follow":
                    cur.execute("INSERT INTO follows (follower_id, followee_id, created_at, origin) "
                                "VALUES (%s,%s,%s,'legacy') ON CONFLICT (follower_id, followee_id) "
                                "DO UPDATE SET created_at=EXCLUDED.created_at WHERE follows.origin='legacy'",
                                (key[0], key[1], follows[key]))
                    processed["follows"] += 1
                elif kind == "unfollow":
                    cur.execute("DELETE FROM follows WHERE follower_id=%s AND followee_id=%s "
                                "AND origin='legacy'", (key[0], key[1]))
                    processed["follows"] += 1
            for kind, key in ops[batch:]:
                cur.execute("INSERT INTO backfill_ops (kind, key) VALUES (%s, %s)",
                            (kind, json.dumps(list(key) if isinstance(key, tuple) else key)))
            remaining = {"members": 0, "posts": 0, "likes": 0, "follows": 0}
            for kind, key in ops[batch:]:
                if kind == "member":
                    remaining["members"] += 1
                elif kind == "post":
                    remaining["posts"] += 1
                elif kind in ("like", "unlike"):
                    remaining["likes"] += 1
                else:
                    remaining["follows"] += 1
            complete = bool(total == 0)
            if complete:
                cur.execute("UPDATE posts SET reply_count=0 WHERE origin='legacy'")
                cur.execute(
                    "UPDATE posts p SET reply_count = sub.n FROM ("
                    "SELECT effective_parent_id AS ep, COUNT(*) AS n FROM posts "
                    "WHERE state='visible' AND effective_parent_id IS NOT NULL "
                    "GROUP BY effective_parent_id) sub WHERE p.id = sub.ep AND p.origin='legacy'")
            cur.execute("UPDATE migration_state SET backfill_complete=%s, reconcile_ok=false "
                        "WHERE id=1", (complete,))
        conn.commit()
        return {"ok": True, "complete": complete, "processed": processed, "remaining": remaining}
    finally:
        conn.close()
