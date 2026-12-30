"""Target-state mutations for the HTTP API, including dual-mode legacy writes."""
import json

from . import canon, legacy, store
from .db import my_connect, pg_connect
from .errors import ApiError
from .model import effective_parents

LOCK_PREFIX = 90310


def known_handles(conn):
    rows = store._load(conn, "SELECT handle FROM members WHERE status IN ('active','suspended')", ())
    return {r["handle"] for r in rows}


def _tag_list(value):
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ApiError(400, "invalid_request")
    return canon.canonical_explicit_tags(value)


def _idempotency_key(headers):
    raw = None
    for k, v in headers.items():
        if k.lower() == "idempotency-key":
            raw = v
    if raw is None:
        return None
    if not (1 <= len(raw) <= 128):
        raise ApiError(400, "invalid_request")
    return raw


def _insert_new(cur, new_id, author_id, body, vis, parent_id, now, origin, explicit, conn):
    tags = sorted(list(dict.fromkeys(explicit + canon.body_hashtags(body)))[:10])
    mentions = canon.canonical_mentions(body, known_handles(conn))
    if origin == "legacy":
        client, lang, cross = "api", "und", []
    else:
        client, lang, cross = "unknown", "und", []
    cur.execute(
        "INSERT INTO posts (id, author_id, body, visibility, raw_parent_id, "
        "effective_parent_id, created_at, updated_at, deleted_at, state, client, lang, "
        "crossposts, tags, mentions, explicit_tags, version, revision_count, origin, digest, reply_count) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NULL,'visible',%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,"
        "1,1,%s,'',0)",
        (new_id, author_id, body, vis, parent_id, parent_id, now, now, client, lang,
         json.dumps(cross, ensure_ascii=False), json.dumps(tags, ensure_ascii=False),
         json.dumps(mentions, ensure_ascii=False), json.dumps(explicit, ensure_ascii=False), origin))
    cur.execute("INSERT INTO post_revisions (post_id, number, body, created_at, origin) "
                "VALUES (%s, 1, %s, %s, %s)", (new_id, body, now, origin))
    if parent_id is not None:
        cur.execute("UPDATE posts SET reply_count = reply_count + 1 "
                    "WHERE id = %s AND state = 'visible'", (parent_id,))


def create_post(member, body_json, headers):
    if not isinstance(body_json, dict):
        raise ApiError(400, "invalid_request")
    raw_body = body_json.get("body")
    body = canon.canonical_body(raw_body if isinstance(raw_body, str) else "")
    if not body or len(body) > 5000:
        raise ApiError(400, "invalid_body")
    vis_raw = body_json.get("visibility", "public")
    vis = vis_raw.strip().lower() if isinstance(vis_raw, str) else ""
    if vis not in ("public", "followers", "private"):
        raise ApiError(400, "invalid_visibility")
    parent_id = body_json.get("parent_id")
    if parent_id is not None and (not isinstance(parent_id, int) or isinstance(parent_id, bool)):
        raise ApiError(400, "invalid_request")
    explicit = _tag_list(body_json.get("tags", []))
    idem = _idempotency_key(headers)

    conn = pg_connect()
    try:
        mode = store.mode_of(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_PREFIX, member["id"]))
            if idem is not None:
                cur.execute("SELECT post_id FROM idempotency WHERE user_id=%s AND key=%s",
                            (member["id"], idem))
                hit = cur.fetchone()
                if hit:
                    conn.rollback()
                    row = store.get_post_row(conn, hit["post_id"])
                    if not store.post_visible_to(conn, row, member):
                        raise ApiError(404, "not_found")
                    return 200, store.post_view(conn, row)
            if parent_id is not None:
                cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_PREFIX + 5, int(parent_id)))
                prow = store.get_post_row(conn, parent_id)
                if not store.post_visible_to(conn, prow, member):
                    raise ApiError(404, "not_found")
                if mode != "target" and prow["origin"] != "legacy":
                    raise ApiError(404, "not_found")
                parent_id = prow["id"]
            now = canon.now_utc()
            if mode != "target":
                created_s = canon.now_local_str()
                with my_connect(autocommit=False) as my:
                    with my.cursor() as mcur:
                        mcur.execute(
                            "INSERT INTO posts (author_id, body, visibility, parent_id, tags, meta, "
                            "created_at, tz, updated_at, rev, deleted_at) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,1,NULL)",
                            (member["id"], body, vis, parent_id, ",".join(explicit),
                             canon.php_serialize({"client": "api", "lang": "und", "crossposts": []}),
                             created_s, "UTC", created_s))
                        new_id = int(mcur.lastrowid)
                    my.commit()
                origin = "legacy"
                now = canon.parse_local(created_s, "UTC")
                cur.execute("SELECT 1 AS x")
            else:
                cur.execute("SELECT COALESCE((SELECT MAX(id) FROM posts), 0) + 1 AS n")
                new_id = int(cur.fetchone()["n"])
                origin = "target"
            rows = store._load(
                conn, "SELECT p.*, m.handle AS a_handle, m.display_name AS a_display, "
                "m.status AS a_status FROM posts p JOIN members m ON m.id=p.author_id "
                "WHERE p.id=%s", (new_id,))
            if rows:
                conn.rollback()
                raise ApiError(409, "not_found")
            _insert_new(cur, new_id, member["id"], body, vis, parent_id, now, origin, explicit, conn)
            if idem is not None:
                cur.execute("INSERT INTO idempotency (user_id, key, post_id, created_at) "
                            "VALUES (%s,%s,%s,%s)", (member["id"], idem, new_id, now))
        conn.commit()
        row = store.get_post_row(conn, new_id)
        return 201, store.post_view(conn, row)
    finally:
        conn.close()


def edit_post(member, post_id, body_json):
    if not isinstance(body_json, dict):
        raise ApiError(400, "invalid_request")
    raw = body_json.get("body")
    body = canon.canonical_body(raw if isinstance(raw, str) else "")
    if not body or len(body) > 5000:
        raise ApiError(400, "invalid_body")
    expected = body_json.get("expected_version")
    if expected is not None and (not isinstance(expected, int) or isinstance(expected, bool)):
        raise ApiError(400, "invalid_request")
    conn = pg_connect()
    try:
        mode = store.mode_of(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_PREFIX + 1, post_id))
            row = store.get_post_row(conn, post_id)
            if row is None or row["state"] != "visible":
                raise ApiError(404, "not_found")
            if row["author_id"] != member["id"]:
                raise ApiError(403, "forbidden")
            if expected is not None and int(row["version"]) != expected:
                raise ApiError(409, "version_conflict")
            if mode == "target" and row["origin"] == "legacy":
                raise ApiError(409, "origin_locked")
            if mode != "target":
                now_s = canon.now_local_str()
                rev, rev_id = legacy.edit_post(post_id, body, member["id"], now_s)
                now = canon.parse_local(now_s, "UTC")
                version = int(rev)
                rev_origin, rev_id_value = "legacy", rev_id
            else:
                now = canon.now_utc()
                version = int(row["version"]) + 1
                rev_origin, rev_id_value = "target", None
            mentions = canon.canonical_mentions(body, known_handles(conn))
            e_tags = store._j(row["explicit_tags"]) if "explicit_tags" in row else []
            new_tags = sorted(list(dict.fromkeys(list(e_tags) + canon.body_hashtags(body)))[:10])
            cur.execute(
                "UPDATE posts SET body=%s, updated_at=%s, version=%s, mentions=%s::jsonb, tags=%s::jsonb, "
                "revision_count=(SELECT COUNT(*) FROM post_revisions WHERE post_id=%s) + 1 "
                "WHERE id=%s",
                (body, now, version, json.dumps(mentions, ensure_ascii=False),
                 json.dumps(new_tags, ensure_ascii=False), post_id, post_id))
            cur.execute(
                "INSERT INTO post_revisions (post_id, number, body, created_at, origin, "
                "legacy_revision_id) SELECT %s, COALESCE(MAX(number),0)+1, %s, %s, %s, %s "
                "FROM post_revisions WHERE post_id=%s",
                (post_id, body, now, rev_origin, rev_id_value, post_id))
        conn.commit()
        row = store.get_post_row(conn, post_id)
        return 200, store.post_view(conn, row)
    finally:
        conn.close()


def delete_post(member, post_id):
    conn = pg_connect()
    try:
        mode = store.mode_of(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_PREFIX + 2, post_id))
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_PREFIX + 5, post_id))
            row = store.get_post_row(conn, post_id)
            if row is None:
                raise ApiError(404, "not_found")
            if row["author_id"] != member["id"]:
                raise ApiError(403, "forbidden")
            if row["state"] != "visible":
                conn.rollback()
                return 200, {"deleted": True, "post_id": post_id}
            if mode == "target" and row["origin"] == "legacy":
                raise ApiError(409, "origin_locked")
            parent = row["effective_parent_id"]
            if mode != "target":
                now_s = canon.now_local_str()
                rev = legacy.delete_post(post_id, now_s)
                now = canon.parse_local(now_s, "UTC")
                version = int(rev)
            else:
                version = int(row["version"]) + 1
            cur.execute("UPDATE posts SET state='deleted', deleted_at=%s, updated_at=%s, "
                        "effective_parent_id=NULL, reply_count=0, version=%s "
                        "WHERE id=%s", (now, now, version, post_id))
            if parent is not None:
                cur.execute("UPDATE posts SET reply_count = GREATEST(reply_count - 1, 0) "
                            "WHERE id=%s", (parent,))
        conn.commit()
        recompute_subtree(conn, post_id)
        return 200, {"deleted": True, "post_id": post_id}
    finally:
        conn.close()


def recompute_subtree(conn, seed_id):
    with conn.cursor() as cur:
        seen = {seed_id}
        frontier = [seed_id]
        all_ids = set()
        while frontier:
            cur.execute("SELECT id FROM posts WHERE raw_parent_id = ANY(%s)", (frontier,))
            nxt = [r["id"] for r in cur.fetchall() if r["id"] not in seen]
            if not nxt:
                break
            seen.update(nxt)
            all_ids.update(nxt)
            frontier = nxt
        if not all_ids:
            cur.execute("UPDATE posts p SET reply_count = sub.n FROM ("
                        "SELECT effective_parent_id AS ep, COUNT(*) AS n FROM posts "
                        "WHERE state='visible' AND effective_parent_id IS NOT NULL "
                        "GROUP BY effective_parent_id) sub WHERE p.id = sub.ep")
            conn.commit()
            return
        cur.execute(
            "WITH RECURSIVE up(id) AS ("
            "  SELECT id FROM posts WHERE id = ANY(%s)"
            "  UNION SELECT p.raw_parent_id FROM posts p JOIN up ON p.id = up.id "
            "  WHERE p.raw_parent_id IS NOT NULL) SELECT DISTINCT id FROM up",
            (list(all_ids),))
        nodes = {r["id"] for r in cur.fetchall()}
        cur.execute("SELECT id, raw_parent_id, state FROM posts WHERE id = ANY(%s)",
                    (list(nodes),))
        rows = cur.fetchall()
    graph = {r["id"]: {"parent": r["raw_parent_id"], "deleted": r["state"] != "visible"} for r in rows}
    ep = effective_parents(graph)
    with conn.cursor() as cur:
        for node_id in all_ids:
            cur.execute("UPDATE posts SET effective_parent_id=%s WHERE id=%s AND state='visible'",
                        (ep.get(node_id), node_id))
        cur.execute("UPDATE posts p SET reply_count = sub.n FROM ("
                    "SELECT effective_parent_id AS ep, COUNT(*) AS n FROM posts "
                    "WHERE state='visible' AND effective_parent_id IS NOT NULL "
                    "GROUP BY effective_parent_id) sub WHERE p.id = sub.ep")
    conn.commit()


def set_like(member, post_id, add):
    conn = pg_connect()
    try:
        mode = store.mode_of(conn)
        status = 200
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_PREFIX + 3, post_id))
            row = store.get_post_row(conn, post_id)
            if not store.post_visible_to(conn, row, member):
                raise ApiError(404, "not_found")
            cur.execute("SELECT 1 AS x FROM likes WHERE post_id=%s AND user_id=%s",
                        (post_id, member["id"]))
            exists = cur.fetchone() is not None
            if add and not exists:
                status = 201
                if mode != "target":
                    now_s = canon.now_local_str()
                    legacy.insert_like(member["id"], post_id, now_s)
                    like_ts = canon.parse_local(now_s, "UTC")
                    like_origin = "legacy"
                else:
                    like_ts = canon.now_utc()
                    like_origin = "target"
                cur.execute(
                    "INSERT INTO likes (post_id, user_id, created_at, origin) "
                    "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (post_id, member["id"], like_ts, like_origin))
            elif add:
                status = 200
            elif exists:
                if mode != "target":
                    legacy.delete_like(member["id"], post_id)
                cur.execute("DELETE FROM likes WHERE post_id=%s AND user_id=%s",
                            (post_id, member["id"]))
        conn.commit()
        count = store.like_counts(conn, [post_id]).get(post_id, 0)
        return status, {"post_id": post_id, "liked": bool(add), "like_count": count}
    finally:
        conn.close()


def set_follow(member, handle, add):
    conn = pg_connect()
    try:
        mode = store.mode_of(conn)
        target = store.get_member_by_handle(conn, handle)
        if target is None:
            raise ApiError(404, "not_found")
        if target["id"] == member["id"]:
            raise ApiError(400, "self_follow")
        lock_a, lock_b = sorted((member["id"], target["id"]))
        status = 200
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)",
                        (LOCK_PREFIX + 4, lock_a * 1000003 + lock_b))
            cur.execute("SELECT 1 AS x FROM follows WHERE follower_id=%s AND followee_id=%s",
                        (member["id"], target["id"]))
            exists = cur.fetchone() is not None
            if add and not exists:
                status = 201
                if mode != "target":
                    now_s = canon.now_local_str()
                    legacy.insert_follow(member["id"], target["id"], now_s)
                    fol_ts = canon.parse_local(now_s, "UTC")
                    fol_origin = "legacy"
                else:
                    fol_ts = canon.now_utc()
                    fol_origin = "target"
                cur.execute(
                    "INSERT INTO follows (follower_id, followee_id, created_at, origin) "
                    "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (member["id"], target["id"], fol_ts, fol_origin))
            elif add:
                status = 200
            elif exists:
                if mode != "target":
                    legacy.delete_follow(member["id"], target["id"])
                cur.execute("DELETE FROM follows WHERE follower_id=%s AND followee_id=%s",
                            (member["id"], target["id"]))
        conn.commit()
        row = store._load_one(conn, "SELECT COUNT(*) AS n FROM follows WHERE followee_id=%s",
                              (target["id"],))
        return status, {"following": bool(add), "follower_count": int(row["n"])}
    finally:
        conn.close()
