"""PostgreSQL target storage, legacy reader, backfill and reconcile."""
import datetime as dt
import json

import psycopg
import pymysql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import canon, config

LOCK_KEY = 737001
TABLE_ORDER = ("members", "posts", "likes", "follows")

SCHEMA_SQL = [
    """CREATE TABLE IF NOT EXISTS qh_state (
        id INT PRIMARY KEY,
        mode TEXT NOT NULL DEFAULT 'dual',
        backfill_complete BOOLEAN NOT NULL DEFAULT FALSE,
        reconcile_ok BOOLEAN NOT NULL DEFAULT FALSE)""",
    """CREATE TABLE IF NOT EXISTS members (
        id BIGINT PRIMARY KEY,
        handle TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        bio TEXT NOT NULL,
        status TEXT NOT NULL,
        joined_at TIMESTAMPTZ NOT NULL,
        rev INT NOT NULL DEFAULT 1,
        origin TEXT NOT NULL DEFAULT 'legacy')""",
    """CREATE TABLE IF NOT EXISTS posts (
        id BIGINT PRIMARY KEY,
        author_id BIGINT NOT NULL,
        body TEXT NOT NULL,
        visibility TEXT NOT NULL,
        explicit_tags JSONB NOT NULL DEFAULT '[]',
        tags JSONB NOT NULL DEFAULT '[]',
        mentions JSONB NOT NULL DEFAULT '[]',
        parent_id BIGINT,
        effective_parent_id BIGINT,
        created_at TIMESTAMPTZ NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL,
        version INT NOT NULL DEFAULT 1,
        deleted_at TIMESTAMPTZ,
        tombstone BOOLEAN NOT NULL DEFAULT FALSE,
        like_count INT NOT NULL DEFAULT 0,
        reply_count INT NOT NULL DEFAULT 0,
        client TEXT NOT NULL DEFAULT 'unknown',
        lang TEXT NOT NULL DEFAULT 'und',
        crossposts JSONB NOT NULL DEFAULT '[]',
        origin TEXT NOT NULL DEFAULT 'legacy',
        target_dirty BOOLEAN NOT NULL DEFAULT FALSE)""",
    """CREATE INDEX IF NOT EXISTS posts_created_idx ON posts (created_at DESC, id DESC)""",
    """CREATE TABLE IF NOT EXISTS post_revisions (
        id BIGSERIAL PRIMARY KEY,
        post_id BIGINT NOT NULL,
        number INT NOT NULL,
        body TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        origin TEXT NOT NULL DEFAULT 'legacy',
        kind TEXT NOT NULL DEFAULT 'legacy',
        UNIQUE (post_id, number))""",
    """CREATE TABLE IF NOT EXISTS likes (
        user_id BIGINT NOT NULL,
        post_id BIGINT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        origin TEXT NOT NULL DEFAULT 'legacy',
        PRIMARY KEY (user_id, post_id))""",
    """CREATE TABLE IF NOT EXISTS follows (
        follower_id BIGINT NOT NULL,
        followee_id BIGINT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        origin TEXT NOT NULL DEFAULT 'legacy',
        PRIMARY KEY (follower_id, followee_id))""",
    """CREATE TABLE IF NOT EXISTS qh_idempotency (
        caller_id BIGINT NOT NULL,
        key TEXT NOT NULL,
        post_id BIGINT NOT NULL,
        PRIMARY KEY (caller_id, key))""",
]

DROP_SQL = ("DROP TABLE IF EXISTS post_revisions, likes, follows, posts, members, "
            "qh_idempotency, qh_state CASCADE")


# --------------------------------------------------------------------------- #
# Connections
# --------------------------------------------------------------------------- #

def pg_connect():
    conn = psycopg.connect(**config.pg_kwargs(autocommit=False))
    return conn


def pg_dict_connect():
    return psycopg.connect(row_factory=dict_row, **config.pg_kwargs(autocommit=False))


def my_connect():
    conn = pymysql.connect(cursorclass=pymysql.cursors.DictCursor, **config.my_kwargs(autocommit=True))
    return conn


def ensure_schema():
    with pg_connect() as conn:
        with conn.cursor() as cur:
            for stmt in SCHEMA_SQL:
                cur.execute(stmt)
            cur.execute("INSERT INTO qh_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        conn.commit()


def lock_tx(cur):
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))


def get_state(cur):
    cur.execute("SELECT mode, backfill_complete, reconcile_ok FROM qh_state WHERE id=1")
    row = cur.fetchone()
    if row is None:
        cur.execute("INSERT INTO qh_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        return {"mode": "dual", "backfill_complete": False, "reconcile_ok": False}
    if isinstance(row, dict):
        return row
    return {"mode": row[0], "backfill_complete": row[1], "reconcile_ok": row[2]}


# --------------------------------------------------------------------------- #
# Legacy reader (MySQL)
# --------------------------------------------------------------------------- #

def fetch_legacy():
    conn = my_connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, handle, display_name, bio, status, joined_at, tz, rev, updated_at FROM members ORDER BY id")
            members = list(cur.fetchall())
            cur.execute("SELECT id, author_id, body, visibility, parent_id, tags, meta, created_at, tz, updated_at, rev, deleted_at FROM posts ORDER BY id")
            posts = list(cur.fetchall())
            cur.execute("SELECT id, post_id, body, edited_by, created_at, tz FROM post_revisions ORDER BY post_id, id")
            revisions = list(cur.fetchall())
            cur.execute("SELECT id, user_id, post_id, created_at, tz FROM likes ORDER BY id")
            likes = list(cur.fetchall())
            cur.execute("SELECT id, follower_id, followee_id, created_at, tz FROM follows ORDER BY id")
            follows = list(cur.fetchall())
    finally:
        conn.close()
    return {"members": members, "posts": posts, "revisions": revisions,
            "likes": likes, "follows": follows}


# --------------------------------------------------------------------------- #
# Derived post graph (pure)
# --------------------------------------------------------------------------- #

def derive_posts(posts, like_counts, active_handles):
    """posts: list of dicts with id, author_id, body(canonical), explicit_tags,
    raw parent_id, deleted_at, author_status. Returns dict id -> derived fields."""
    ids = set(p["id"] for p in posts)
    base = {}
    tomb = {}
    for p in posts:
        par = p.get("parent_id")
        base[p["id"]] = par if (par is not None and par in ids) else None
        tomb[p["id"]] = bool(p.get("deleted_at") is not None or p.get("author_status") == "deleted" or p["body"] == "")
    # break cycles: remove outgoing edge of the smallest id in every cycle
    state = {}
    for start in sorted(ids):
        path = []
        cur = start
        while cur is not None and state.get(cur, 0) == 0:
            state[cur] = 1
            path.append(cur)
            cur = base.get(cur)
        if cur is not None and state.get(cur) == 1:
            cycle = path[path.index(cur):]
            base[min(cycle)] = None
        for n in path:
            state[n] = 2
    eff = {}
    for p in posts:
        if tomb[p["id"]]:
            eff[p["id"]] = None
            continue
        cur = base.get(p["id"])
        seen = set()
        found = None
        while cur is not None and cur in ids and cur not in seen:
            seen.add(cur)
            if not tomb[cur]:
                found = cur
                break
            cur = base.get(cur)
        eff[p["id"]] = found
    replies = {}
    for pid, par in eff.items():
        if par is not None and not tomb[pid]:
            replies[par] = replies.get(par, 0) + 1
    out = {}
    for p in posts:
        pid = p["id"]
        tags = sorted(canon.union_tags(p.get("explicit_tags") or [], p["body"]))
        mentions = canon.resolved_mentions(p["body"], active_handles)
        out[pid] = {
            "effective_parent_id": eff[pid],
            "tombstone": tomb[pid],
            "reply_count": 0 if tomb[pid] else replies.get(pid, 0),
            "like_count": int(like_counts.get(pid, 0)),
            "tags": tags,
            "mentions": mentions,
        }
    return out


# --------------------------------------------------------------------------- #
# Expected merged canonical image
# --------------------------------------------------------------------------- #

def _dt(value):
    return canon.iso(value)


def build_expected(legacy, target_origin):
    """Build the canonical image combining legacy rows with target-origin rows.

    Returns members (id->dict), posts (id->dict), revisions (post_id->list),
    likes (set of pairs), follows (set of pairs).
    """
    members = canon.canon_members(legacy["members"])
    member_by_id = {m["id"]: m for m in members}
    status_by_id = {m["id"]: m["status"] for m in members}
    active_handles = set(m["handle"] for m in members if m["status"] in ("active", "suspended"))

    rev_by_post = {}
    for r in legacy["revisions"]:
        rev_by_post.setdefault(int(r["post_id"]), []).append({
            "id": int(r["id"]),
            "body": r["body"],
            "created_at": canon.to_utc(r["created_at"], r["tz"]),
        })

    posts = []
    for row in legacy["posts"]:
        pid = int(row["id"])
        body = canon.canon_body(row["body"])
        meta = canon.canon_meta(row["meta"])
        explicit = []
        for part in str(row["tags"] or "").split(","):
            if part.strip() == "":
                continue
            t = canon.normalize_tag(part)
            if t and t not in explicit:
                explicit.append(t)
        explicit = explicit[:10]
        updated_at = canon.to_utc(row["updated_at"], row["tz"])
        created_at = canon.to_utc(row["created_at"], row["tz"])
        deleted_raw = row.get("deleted_at")
        deleted_at = canon.to_utc(deleted_raw, row["tz"]) if deleted_raw else None
        posts.append({
            "id": pid, "origin": "legacy",
            "author_id": int(row["author_id"]),
            "author_status": status_by_id.get(int(row["author_id"]), "active"),
            "body": body, "visibility": canon.canon_visibility(row["visibility"]),
            "explicit_tags": explicit, "parent_id": (int(row["parent_id"]) if row.get("parent_id") is not None else None),
            "created_at": created_at, "updated_at": updated_at,
            "version": int(row["rev"] or 1), "deleted_at": deleted_at,
            "client": meta["client"], "lang": meta["lang"], "crossposts": meta["crossposts"],
            "target_dirty": False,
        })
    legacy_post_ids = set(p["id"] for p in posts)
    for p in target_origin["posts"]:
        if p["id"] in legacy_post_ids:
            continue
        posts.append(p)
    for p in posts:
        p["author_status"] = status_by_id.get(p["author_id"], p.get("author_status", "active"))

    # likes: pair set with origin
    all_member_ids = set(status_by_id)
    all_post_ids = set(p["id"] for p in posts)
    like_pairs = {}
    for row in legacy["likes"]:
        u, pid = int(row["user_id"]), int(row["post_id"])
        if u in all_member_ids and pid in all_post_ids:
            like_pairs[(u, pid)] = {"origin": "legacy", "created_at": canon.to_utc(row["created_at"], row["tz"])}
    for pair, info in target_origin["likes"].items():
        if pair[0] in all_member_ids and pair[1] in all_post_ids and pair not in like_pairs:
            like_pairs[pair] = info
    follow_pairs = {}
    for row in legacy["follows"]:
        a, b = int(row["follower_id"]), int(row["followee_id"])
        if a in all_member_ids and b in all_member_ids:
            follow_pairs[(a, b)] = {"origin": "legacy", "created_at": canon.to_utc(row["created_at"], row["tz"])}
    for pair, info in target_origin["follows"].items():
        if pair[0] in all_member_ids and pair[1] in all_member_ids and pair not in follow_pairs:
            follow_pairs[pair] = info

    like_counts = {}
    for (u, pid) in like_pairs:
        like_counts[pid] = like_counts.get(pid, 0) + 1
    derived = derive_posts(posts, like_counts, active_handles)
    post_by_id = {}
    for p in posts:
        d = derived[p["id"]]
        item = dict(p)
        item.update(d)
        # revisions
        if p["origin"] == "legacy":
            revs = canon.canon_revisions(rev_by_post.get(p["id"], []), p["body"], p["updated_at"])
            item["revisions"] = revs
        else:
            item["revisions"] = p.get("revisions", [])
        post_by_id[p["id"]] = item
    return {
        "members": member_by_id,
        "posts": post_by_id,
        "likes": like_pairs,
        "follows": follow_pairs,
    }


# --------------------------------------------------------------------------- #
# Target loading helpers
# --------------------------------------------------------------------------- #

def load_target_origin(cur):
    cur.execute("SELECT id, author_id, body, visibility, explicit_tags, parent_id, created_at, updated_at, version, deleted_at, client, lang, crossposts, origin FROM posts WHERE origin='target'")
    rows = cur.fetchall()
    out_posts = []
    for r in rows:
        out_posts.append({
            "id": int(r["id"]), "origin": "target", "author_id": int(r["author_id"]),
            "body": r["body"], "visibility": r["visibility"],
            "explicit_tags": list(r["explicit_tags"] or []),
            "parent_id": (int(r["parent_id"]) if r["parent_id"] is not None else None),
            "created_at": r["created_at"], "updated_at": r["updated_at"],
            "version": int(r["version"]), "deleted_at": r["deleted_at"],
            "client": r["client"], "lang": r["lang"], "crossposts": list(r["crossposts"] or []),
            "author_status": None, "target_dirty": False,
        })
    cur.execute("SELECT post_id, number, body, created_at, kind FROM post_revisions WHERE origin='target' ORDER BY post_id, number")
    revs = {}
    for r in cur.fetchall():
        revs.setdefault(int(r["post_id"]), []).append({"number": int(r["number"]), "body": r["body"], "created_at": r["created_at"], "kind": r["kind"]})
    for p in out_posts:
        p["revisions"] = revs.get(p["id"], [])
    likes = {}
    cur.execute("SELECT user_id, post_id, created_at FROM likes WHERE origin='target'")
    for r in cur.fetchall():
        likes[(int(r["user_id"]), int(r["post_id"]))] = {"origin": "target", "created_at": r["created_at"]}
    follows = {}
    cur.execute("SELECT follower_id, followee_id, created_at FROM follows WHERE origin='target'")
    for r in cur.fetchall():
        follows[(int(r["follower_id"]), int(r["followee_id"]))] = {"origin": "target", "created_at": r["created_at"]}
    return {"posts": out_posts, "likes": likes, "follows": follows}


def load_target_legacy(cur):
    cur.execute("SELECT id, handle, display_name, bio, status, joined_at, rev FROM members")
    members = {}
    for r in cur.fetchall():
        members[int(r["id"])] = {
            "id": int(r["id"]), "handle": r["handle"], "display_name": r["display_name"],
            "bio": r["bio"], "status": r["status"], "joined_at": r["joined_at"], "rev": int(r["rev"]),
        }
    cur.execute("SELECT * FROM posts WHERE origin='legacy'")
    posts = {}
    for r in cur.fetchall():
        posts[int(r["id"])] = dict(r)
    cur.execute("SELECT post_id, number, body, created_at FROM post_revisions WHERE origin='legacy' ORDER BY post_id, number")
    revs = {}
    for r in cur.fetchall():
        revs.setdefault(int(r["post_id"]), []).append({"number": int(r["number"]), "body": r["body"], "created_at": r["created_at"]})
    likes = set()
    cur.execute("SELECT user_id, post_id FROM likes WHERE origin='legacy'")
    for r in cur.fetchall():
        likes.add((int(r["user_id"]), int(r["post_id"])))
    follows = set()
    cur.execute("SELECT follower_id, followee_id FROM follows WHERE origin='legacy'")
    for r in cur.fetchall():
        follows.add((int(r["follower_id"]), int(r["followee_id"])))
    return {"members": members, "posts": posts, "revisions": revs, "likes": likes, "follows": follows}


def _align_members(expected_members):
    """Resolve transient handle unique conflicts before upserting members."""
    pass


def apply_members(cur, ops):
    for op in ops:
        if op["kind"] == "delete":
            cur.execute("DELETE FROM members WHERE id=%s", (op["id"],))
        else:
            m = op["row"]
            cur.execute("UPDATE members SET handle=handle || '~' || id WHERE handle=%s AND id<>%s", (m["handle"], m["id"]))
            cur.execute(
                "INSERT INTO members (id, handle, display_name, bio, status, joined_at, rev, origin) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,'legacy') "
                "ON CONFLICT (id) DO UPDATE SET handle=EXCLUDED.handle, display_name=EXCLUDED.display_name, "
                "bio=EXCLUDED.bio, status=EXCLUDED.status, joined_at=EXCLUDED.joined_at, rev=EXCLUDED.rev, origin='legacy'",
                (m["id"], m["handle"], m["display_name"], m["bio"], m["status"], m["joined_at"], m["rev"]))


def apply_post(cur, row):
    cur.execute(
        "INSERT INTO posts (id, author_id, body, visibility, explicit_tags, tags, mentions, parent_id, "
        "effective_parent_id, created_at, updated_at, version, deleted_at, tombstone, like_count, reply_count, "
        "client, lang, crossposts, origin, target_dirty) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (id) DO UPDATE SET author_id=EXCLUDED.author_id, body=EXCLUDED.body, visibility=EXCLUDED.visibility, "
        "explicit_tags=EXCLUDED.explicit_tags, tags=EXCLUDED.tags, mentions=EXCLUDED.mentions, parent_id=EXCLUDED.parent_id, "
        "effective_parent_id=EXCLUDED.effective_parent_id, created_at=EXCLUDED.created_at, updated_at=EXCLUDED.updated_at, "
        "version=EXCLUDED.version, deleted_at=EXCLUDED.deleted_at, tombstone=EXCLUDED.tombstone, "
        "like_count=EXCLUDED.like_count, reply_count=EXCLUDED.reply_count, client=EXCLUDED.client, lang=EXCLUDED.lang, "
        "crossposts=EXCLUDED.crossposts, origin=EXCLUDED.origin, target_dirty=EXCLUDED.target_dirty",
        (row["id"], row["author_id"], row["body"], row["visibility"], Jsonb(row["explicit_tags"]), Jsonb(row["tags"]),
         Jsonb(row["mentions"]), row["parent_id"], row["effective_parent_id"], row["created_at"], row["updated_at"],
         row["version"], row["deleted_at"], row["tombstone"], row["like_count"], row["reply_count"],
         row["client"], row["lang"], Jsonb(row["crossposts"]), row["origin"], bool(row.get("target_dirty", False))))
    if row["origin"] == "legacy":
        cur.execute("DELETE FROM post_revisions WHERE post_id=%s", (row["id"],))
        for rev in row["revisions"]:
            cur.execute(
                "INSERT INTO post_revisions (post_id, number, body, created_at, origin, kind) VALUES (%s,%s,%s,%s,'legacy',%s)",
                (row["id"], rev["number"], rev["body"], rev["created_at"], rev.get("kind", "legacy")))


def recompute_target(cur):
    """Recompute derived fields for all target posts from actual target rows."""
    cur.execute("SELECT id, status FROM members")
    status_by_id = {int(r["id"]): r["status"] for r in cur.fetchall()}
    cur.execute("SELECT id, handle, status FROM members")
    active_handles = set(r["handle"] for r in cur.fetchall() if r["status"] in ("active", "suspended"))
    cur.execute("SELECT id, author_id, body, explicit_tags, parent_id, deleted_at, tombstone, effective_parent_id, reply_count, like_count, tags, mentions FROM posts")
    rows = cur.fetchall()
    posts = []
    current = {}
    for r in rows:
        current[int(r["id"])] = r
        posts.append({
            "id": int(r["id"]), "author_id": int(r["author_id"]), "body": r["body"],
            "explicit_tags": list(r["explicit_tags"] or []),
            "parent_id": (int(r["parent_id"]) if r["parent_id"] is not None else None),
            "deleted_at": r["deleted_at"], "author_status": status_by_id.get(int(r["author_id"]), "active"),
        })
    cur.execute("SELECT user_id, post_id FROM likes")
    like_counts = {}
    for r in cur.fetchall():
        if int(r["user_id"]) in status_by_id:
            pid = int(r["post_id"])
            like_counts[pid] = like_counts.get(pid, 0) + 1
    derived = derive_posts(posts, like_counts, active_handles)
    for p in posts:
        d = derived[p["id"]]
        old = current[p["id"]]
        if (old["effective_parent_id"] == d["effective_parent_id"] and bool(old["tombstone"]) == d["tombstone"]
                and int(old["reply_count"]) == d["reply_count"] and int(old["like_count"]) == d["like_count"]
                and list(old["tags"] or []) == d["tags"] and list(old["mentions"] or []) == d["mentions"]):
            continue
        cur.execute(
            "UPDATE posts SET effective_parent_id=%s, tombstone=%s, reply_count=%s, like_count=%s, tags=%s, mentions=%s WHERE id=%s",
            (d["effective_parent_id"], d["tombstone"], d["reply_count"], d["like_count"],
             Jsonb(d["tags"]), Jsonb(d["mentions"]), p["id"]))


# --------------------------------------------------------------------------- #
# Diffing
# --------------------------------------------------------------------------- #

POST_SOURCE_FIELDS = ("author_id", "body", "visibility", "explicit_tags", "parent_id",
                      "created_at", "updated_at", "version", "deleted_at", "client", "lang", "crossposts", "target_dirty", "tombstone")


def _norm_dt(v):
    if v is None:
        return None
    return canon.iso(v)


def _same_value(a, b):
    if isinstance(a, dt.datetime) or isinstance(b, dt.datetime):
        return _norm_dt(a) == _norm_dt(b)
    if isinstance(a, list) or isinstance(b, list):
        return list(a or []) == list(b or [])
    return a == b


def _revs_equal(target_revs, expected_revs):
    if len(target_revs) != len(expected_revs):
        return False
    for t, e in zip(target_revs, expected_revs):
        if int(t["number"]) != int(e["number"]) or t["body"] != e["body"] or _norm_dt(t["created_at"]) != _norm_dt(e["created_at"]):
            return False
    return True


def diff_all(expected, target_legacy):
    pending = {"members": [], "posts": [], "likes": [], "follows": []}
    exp_m = expected["members"]
    tgt_m = target_legacy["members"]
    for mid in sorted(set(exp_m) | set(tgt_m)):
        if mid not in tgt_m:
            pending["members"].append({"kind": "upsert", "id": mid, "row": exp_m[mid]})
        elif mid not in exp_m:
            pending["members"].append({"kind": "delete", "id": mid})
        else:
            e, t = exp_m[mid], tgt_m[mid]
            if any(not _same_value(e[f], t[f]) for f in ("handle", "display_name", "bio", "status", "joined_at", "rev")):
                pending["members"].append({"kind": "upsert", "id": mid, "row": e})
    exp_p = expected["posts"]
    tgt_p = target_legacy["posts"]
    tgt_origin_ids = set(pid for pid, p in exp_p.items() if p.get("origin") == "target")
    for pid in sorted((set(exp_p) - tgt_origin_ids) | set(tgt_p)):
        if pid in tgt_origin_ids:
            continue
        if pid not in tgt_p:
            pending["posts"].append({"kind": "upsert", "id": pid, "row": exp_p[pid]})
        elif pid not in exp_p:
            pending["posts"].append({"kind": "delete", "id": pid})
        else:
            e, t = exp_p[pid], tgt_p[pid]
            changed = False
            for f in POST_SOURCE_FIELDS + ("effective_parent_id", "reply_count", "like_count", "tags", "mentions"):
                if not _same_value(e[f], t.get(f)):
                    changed = True
                    break
            if not changed:
                if not _revs_equal(target_legacy["revisions"].get(pid, []), e["revisions"]):
                    changed = True
            if changed:
                pending["posts"].append({"kind": "upsert", "id": pid, "row": e})
    exp_likes = set(k for k, v in expected["likes"].items() if v["origin"] == "legacy")
    for pair in sorted(exp_likes - target_legacy["likes"]):
        pending["likes"].append({"kind": "add", "pair": pair, "created_at": expected["likes"][pair]["created_at"]})
    for pair in sorted(target_legacy["likes"] - exp_likes):
        pending["likes"].append({"kind": "remove", "pair": pair})
    exp_follows = set(k for k, v in expected["follows"].items() if v["origin"] == "legacy")
    for pair in sorted(exp_follows - target_legacy["follows"]):
        pending["follows"].append({"kind": "add", "pair": pair, "created_at": expected["follows"][pair]["created_at"]})
    for pair in sorted(target_legacy["follows"] - exp_follows):
        pending["follows"].append({"kind": "remove", "pair": pair})
    return pending


def apply_pending(cur, pending, batch):
    processed = {}
    remaining = {}
    for table in TABLE_ORDER:
        ops = pending[table]
        applied = 0
        for op in ops:
            if applied >= batch:
                break
            if table == "members":
                if op["kind"] == "delete":
                    # legacy member gone: drop its legacy posts/revisions and all pair rows
                    cur.execute("SELECT id, origin FROM posts WHERE author_id=%s", (op["id"],))
                    for x in cur.fetchall():
                        gid = int(x["id"])
                        if x["origin"] == "legacy" or True:
                            cur.execute("DELETE FROM post_revisions WHERE post_id=%s", (gid,))
                            cur.execute("DELETE FROM posts WHERE id=%s", (gid,))
                    cur.execute("DELETE FROM follows WHERE follower_id=%s OR followee_id=%s", (op["id"], op["id"]))
                    cur.execute("DELETE FROM likes WHERE user_id=%s", (op["id"],))
                    cur.execute("DELETE FROM likes WHERE post_id NOT IN (SELECT id FROM posts)")
                    cur.execute("DELETE FROM members WHERE id=%s", (op["id"],))
                    applied += 1
                else:
                    m = op["row"]
                    existing = None
                    cur.execute("SELECT id FROM members WHERE handle=%s AND id<>%s", (m["handle"], m["id"]))
                    existing = cur.fetchone()
                    if existing is not None:
                        cur.execute("UPDATE members SET handle = handle || '~' || id WHERE id=%s", (int(existing["id"]),))
                    cur.execute(
                        "INSERT INTO members (id, handle, display_name, bio, status, joined_at, rev, origin) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,'legacy') "
                        "ON CONFLICT (id) DO UPDATE SET handle=EXCLUDED.handle, display_name=EXCLUDED.display_name, "
                        "bio=EXCLUDED.bio, status=EXCLUDED.status, joined_at=EXCLUDED.joined_at, rev=EXCLUDED.rev, origin='legacy'",
                        (m["id"], m["handle"], m["display_name"], m["bio"], m["status"], m["joined_at"], m["rev"]))
                    applied += 1
            elif table == "posts":
                if op["kind"] == "delete":
                    cur.execute("DELETE FROM post_revisions WHERE post_id=%s", (op["id"],))
                    cur.execute("DELETE FROM posts WHERE id=%s AND origin='legacy'", (op["id"],))
                    applied += 1
                else:
                    row = dict(op["row"])
                    apply_post(cur, row)
                    applied += 1
            elif table == "likes":
                if op["kind"] == "remove":
                    cur.execute("DELETE FROM likes WHERE user_id=%s AND post_id=%s AND origin='legacy'", op["pair"])
                    applied += 1
                else:
                    cur.execute("SELECT origin FROM likes WHERE user_id=%s AND post_id=%s", op["pair"])
                    existing = cur.fetchone()
                    if existing is None:
                        cur.execute(
                            "INSERT INTO likes (user_id, post_id, created_at, origin) VALUES (%s,%s,%s,'legacy')",
                            (op["pair"][0], op["pair"][1], op["created_at"]))
                    elif existing["origin"] == "legacy":
                        cur.execute(
                            "UPDATE likes SET created_at=%s WHERE user_id=%s AND post_id=%s",
                            (op["created_at"], op["pair"][0], op["pair"][1]))
                    applied += 1
            elif table == "follows":
                if op["kind"] == "remove":
                    cur.execute("DELETE FROM follows WHERE follower_id=%s AND followee_id=%s AND origin='legacy'", op["pair"])
                    applied += 1
                else:
                    cur.execute("SELECT origin FROM follows WHERE follower_id=%s AND followee_id=%s", op["pair"])
                    existing = cur.fetchone()
                    if existing is None:
                        cur.execute(
                            "INSERT INTO follows (follower_id, followee_id, created_at, origin) VALUES (%s,%s,%s,'legacy')",
                            (op["pair"][0], op["pair"][1], op["created_at"]))
                    elif existing["origin"] == "legacy":
                        cur.execute(
                            "UPDATE follows SET created_at=%s WHERE follower_id=%s AND followee_id=%s",
                            (op["created_at"], op["pair"][0], op["pair"][1]))
                    applied += 1
        processed[table] = applied
        remaining[table] = max(0, len(ops) - applied)
    return processed, remaining


# --------------------------------------------------------------------------- #
# Admin operations
# --------------------------------------------------------------------------- #

def reset():
    with pg_dict_connect() as conn:
        with conn.cursor() as cur:
            lock_tx(cur)
            cur.execute(DROP_SQL)
            for stmt in SCHEMA_SQL:
                cur.execute(stmt)
            cur.execute("INSERT INTO qh_state (id, mode, backfill_complete, reconcile_ok) VALUES (1, 'dual', FALSE, FALSE)")
        conn.commit()


def backfill(batch):
    # Every backfill call clears reconcile_ok first, successful or not.
    with pg_connect() as c0:
        with c0.cursor() as cur0:
            cur0.execute("UPDATE qh_state SET reconcile_ok=FALSE WHERE id=1")
        c0.commit()
    with pg_dict_connect() as conn:
        with conn.cursor() as cur:
            lock_tx(cur)
            state = get_state(cur)
            if state["mode"] == "rollback":
                conn.commit()
                return {"status": 409, "body": {"error": {"code": "rolled_back", "message": "migration is in rollback mode"}}}
            legacy = fetch_legacy()
            target_origin = load_target_origin(cur)
            target_legacy = load_target_legacy(cur)
            expected = build_expected(legacy, target_origin)
            pending = diff_all(expected, target_legacy)
            processed, remaining = apply_pending(cur, pending, batch)
            if any(processed.values()):
                recompute_target(cur)
            complete = all(remaining[t] == 0 for t in TABLE_ORDER)
            cur.execute("UPDATE qh_state SET backfill_complete=%s WHERE id=1", (complete,))
            conn.commit()
            return {"status": 200, "body": {"ok": True, "complete": complete, "processed": processed, "remaining": remaining}}


MEMBER_FIELDS = ("handle", "display_name", "bio", "status", "joined_at", "rev")
POST_FIELDS = ("author_id", "body", "visibility", "explicit_tags", "parent_id", "effective_parent_id",
               "created_at", "updated_at", "version", "deleted_at", "tombstone", "reply_count",
               "like_count", "tags", "mentions", "client", "lang", "crossposts", "target_dirty")


def reconcile():
    with pg_dict_connect() as conn:
        with conn.cursor() as cur:
            lock_tx(cur)
            state = get_state(cur)
            if state["mode"] == "rollback":
                conn.commit()
                return {"status": 409, "body": {"error": {"code": "rolled_back", "message": "migration is in rollback mode"}}}
            legacy = fetch_legacy()
            target_origin = load_target_origin(cur)
            target_legacy = load_target_legacy(cur)
            expected = build_expected(legacy, target_origin)
            mismatches = []
            checked = {"members": 0, "posts": 0, "likes": 0, "follows": 0}

            def add(entity, key, field):
                if len(mismatches) < 50:
                    mismatches.append({"entity": entity, "key": str(key), "field": field})

            exp_m = expected["members"]
            tgt_m = target_legacy["members"]
            for mid in sorted(set(exp_m) | set(tgt_m)):
                if mid in exp_m:
                    checked["members"] += 1
                if mid not in tgt_m:
                    add("member", mid, "missing")
                elif mid not in exp_m:
                    add("member", mid, "unexpected")
                else:
                    e, t = exp_m[mid], tgt_m[mid]
                    for f in MEMBER_FIELDS:
                        if not _same_value(e[f], t[f]):
                            add("member", mid, f)
                            break
            exp_p = expected["posts"]
            tgt_p = target_legacy["posts"]
            target_origin_ids = set(int(r["id"]) for r in target_origin["posts"])
            for pid in sorted((set(exp_p) - target_origin_ids) | set(tgt_p)):
                if pid in exp_p and pid not in target_origin_ids:
                    checked["posts"] += 1
                if pid not in tgt_p:
                    add("post", pid, "missing")
                elif pid not in exp_p:
                    add("post", pid, "unexpected")
                else:
                    e, t = exp_p[pid], tgt_p[pid]
                    first = None
                    for f in POST_FIELDS:
                        if not _same_value(e[f], t.get(f)):
                            first = f
                            break
                    if first is None and not _revs_equal(target_legacy["revisions"].get(pid, []), e["revisions"]):
                        first = "revisions"
                    if first is not None:
                        add("post", pid, first)
            exp_likes = set(k for k, v in expected["likes"].items() if v["origin"] == "legacy")
            for pair in sorted(exp_likes | target_legacy["likes"]):
                if pair in exp_likes:
                    checked["likes"] += 1
                key = "%d:%d" % pair
                if pair not in target_legacy["likes"]:
                    add("like", key, "missing")
                elif pair not in exp_likes:
                    add("like", key, "unexpected")
            exp_follows = set(k for k, v in expected["follows"].items() if v["origin"] == "legacy")
            for pair in sorted(exp_follows | target_legacy["follows"]):
                if pair in exp_follows:
                    checked["follows"] += 1
                key = "%d:%d" % pair
                if pair not in target_legacy["follows"]:
                    add("follow", key, "missing")
                elif pair not in exp_follows:
                    add("follow", key, "unexpected")
            ok = (len(mismatches) == 0)
            cur.execute("UPDATE qh_state SET reconcile_ok=%s WHERE id=1", (ok,))
            conn.commit()
            return {"status": 200, "body": {"ok": ok, "checked": checked, "mismatches": mismatches}}


def set_mode(new_mode):
    with pg_dict_connect() as conn:
        with conn.cursor() as cur:
            lock_tx(cur)
            state = get_state(cur)
            cur_mode = state["mode"]
            if new_mode == cur_mode:
                conn.commit()
                return {"status": 200, "body": {"ok": True, "mode": new_mode}}
            allowed = {("dual", "target"), ("dual", "rollback"), ("target", "rollback"), ("rollback", "dual")}
            if (cur_mode, new_mode) not in allowed:
                conn.commit()
                return {"status": 409, "body": {"error": {"code": "invalid_transition", "message": "transition %s->%s not allowed" % (cur_mode, new_mode)}}}
            if (cur_mode, new_mode) == ("dual", "target") and not (state["backfill_complete"] and state["reconcile_ok"]):
                conn.commit()
                return {"status": 409, "body": {"error": {"code": "not_ready", "message": "backfill complete and reconcile ok required"}}}
            cur.execute("UPDATE qh_state SET mode=%s WHERE id=1", (new_mode,))
            conn.commit()
            return {"status": 200, "body": {"ok": True, "mode": new_mode}}


def migration_status():
    with pg_dict_connect() as conn:
        with conn.cursor() as cur:
            state = get_state(cur)
            conn.commit()
    return {"mode": state["mode"], "backfill_complete": bool(state["backfill_complete"]),
            "reconcile_ok": bool(state["reconcile_ok"])}


def current_mode():
    try:
        with pg_connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT mode FROM qh_state WHERE id=1")
                row = cur.fetchone()
            conn.commit()
        if row:
            return row[0]
    except Exception:
        pass
    return "dual"
