"""PostgreSQL queries, views and pagination."""
import base64
import json
import re
from datetime import datetime, timezone

from . import canon
from .errors import ApiError

ORDER_PUBLIC = "created_at DESC, id DESC"
ORDER_ASC = "created_at ASC, id ASC"


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def mode_of(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT mode FROM migration_state WHERE id = 1")
        row = cur.fetchone()
    return row["mode"] if row else "dual"


def state_of(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM migration_state WHERE id = 1")
        return cur.fetchone()


def update_state(conn, mode=None, reconcile_ok=None, backfill_complete=None):
    sets, args = [], []
    if mode is not None:
        sets.append("mode=%s")
        args.append(mode)
    if reconcile_ok is not None:
        sets.append("reconcile_ok=%s")
        args.append(reconcile_ok)
    if backfill_complete is not None:
        sets.append("backfill_complete=%s")
        args.append(backfill_complete)
    if sets:
        with conn.cursor() as cur:
            cur.execute("UPDATE migration_state SET " + ", ".join(sets) + " WHERE id=1", args)
        conn.commit()


def _is_member(row):
    return row is not None and row["status"] not in ("anonymized", "deleted")


def get_member(conn, member_id):
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM members WHERE id=%s", (member_id,))
        return cur.fetchone()


def get_member_by_handle(conn, handle):
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM members WHERE handle=%s", (handle,))
        return cur.fetchone()


def member_brief(row):
    return {"id": row["id"], "handle": row["handle"],
            "display_name": row["display_name"], "status": row["status"]}


def follows(conn, follower_id, followee_id):
    with conn.cursor() as cur:
        cur.execute("SELECT 1 AS x FROM follows WHERE follower_id=%s AND followee_id=%s",
                    (follower_id, followee_id))
        return cur.fetchone() is not None


def post_visible_to(conn, post, viewer):
    if post is None or post["state"] != "visible":
        return False
    if not _is_member(viewer):
        return post["visibility"] == "public"
    if viewer["id"] == post["author_id"]:
        return True
    if post["visibility"] == "public":
        return True
    if post["visibility"] == "followers":
        return follows(conn, viewer["id"], post["author_id"])
    return False


def _load(conn, sql, args):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def _load_one(conn, sql, args):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchone()


def get_post_row(conn, post_id):
    return _load_one(conn,
                     "SELECT p.*, m.handle AS a_handle, m.display_name AS a_display, "
                     "m.status AS a_status FROM posts p JOIN members m ON m.id=p.author_id "
                     "WHERE p.id=%s", (post_id,))


def like_counts(conn, ids):
    if not ids:
        return {}
    rows = _load(conn, "SELECT post_id, COUNT(*) AS n FROM likes WHERE post_id = ANY(%s) "
                 "GROUP BY post_id", (list(ids),))
    return {r["post_id"]: int(r["n"]) for r in rows}


def post_views(conn, rows, revise_counts=True):
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    counts = like_counts(conn, ids) if revise_counts else {}
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "author": {"id": r["author_id"], "handle": r["a_handle"],
                       "display_name": r["a_display"], "status": r["a_status"]},
            "body": r["body"],
            "visibility": r["visibility"],
            "parent_id": r["effective_parent_id"],
            "created_at": canon.fmt_utc(r["created_at"]),
            "updated_at": canon.fmt_utc(r["updated_at"]),
            "version": int(r["version"]),
            "tags": _j(r["tags"]),
            "mentions": _j(r["mentions"]),
            "client": r["client"],
            "lang": r["lang"],
            "crossposts": _j(r["crossposts"]),
            "like_count": counts.get(r["id"], 0),
            "reply_count": int(r["reply_count"]),
            "edited": int(r["revision_count"]) > 1,
        })
    return out


def post_view(conn, row):
    views = post_views(conn, [row])
    return views[0] if views else None


def user_stats(conn, member_id):
    row = _load_one(conn,
                    "SELECT "
                    "(SELECT COUNT(*) FROM posts WHERE author_id=%s AND state='visible' "
                    " AND effective_parent_id IS NULL) AS posts, "
                    "(SELECT COUNT(*) FROM posts WHERE author_id=%s AND state='visible' "
                    " AND effective_parent_id IS NOT NULL) AS replies, "
                    "(SELECT COUNT(*) FROM follows WHERE followee_id=%s) AS followers, "
                    "(SELECT COUNT(*) FROM follows WHERE follower_id=%s) AS following",
                    (member_id, member_id, member_id, member_id))
    return {"post_count": int(row["posts"] or 0), "reply_count": int(row["replies"] or 0),
            "follower_count": int(row["followers"] or 0),
            "following_count": int(row["following"] or 0)}


def user_view(conn, member):
    return {"id": member["id"], "handle": member["handle"],
            "display_name": member["display_name"], "bio": member["bio"],
            "status": member["status"],
            "joined_at": canon.fmt_utc(member["joined_at"]),
            "stats": user_stats(conn, member["id"])}


# --------------------------------------------------------------- pagination

CURSOR_RE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)_([0-9]{1,18})$")


def encode_cursor(created_at, post_id):
    raw = ("%s_%s" % (canon.fmt_utc(created_at), post_id)).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(value):
    try:
        pad = "=" * (-len(value) % 4)
        raw = base64.urlsafe_b64decode((value + pad).encode("ascii")).decode("utf-8")
    except Exception:
        raise ApiError(400, "invalid_cursor")
    m = CURSOR_RE.match(raw)
    if not m:
        raise ApiError(400, "invalid_cursor")
    try:
        ts = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ApiError(400, "invalid_cursor")
    return ts, int(m.group(2))


def parse_limit(qs):
    vals = qs.get("limit")
    if not vals:
        return 20
    raw = vals[0]
    if not re.fullmatch(r"[+-]?[0-9]{1,6}", raw or ""):
        raise ApiError(400, "invalid_limit")
    n = int(raw)
    if n < 1 or n > 50:
        raise ApiError(400, "invalid_limit")
    return n


def paginate(conn, base_sql, base_args, order_desc, qs, visible, viewer=None):
    limit = parse_limit(qs)
    cursor = None
    vals = qs.get("cursor")
    if vals:
        cursor = decode_cursor(vals[0])
        if order_desc:
            base_sql += " AND (p.created_at, p.id) < (%s, %s)"
        else:
            base_sql += " AND (p.created_at, p.id) > (%s, %s)"
        base_args = list(base_args) + [cursor[0], cursor[1]]
    order = ORDER_PUBLIC if order_desc else ORDER_ASC
    sql = base_sql + " ORDER BY " + order + " LIMIT %s"
    rows = _load(conn, sql, list(base_args) + [limit + 5])
    kept = []
    for row in rows:
        if visible(row):
            kept.append(row)
        if len(kept) > limit:
            break
    page = kept[:limit]
    nxt = None
    if len(kept) > limit:
        last = page[-1]
        nxt = encode_cursor(last["created_at"], last["id"])
    return page, nxt


def page_payload(conn, page, nxt):
    return {"items": post_views(conn, page), "next_cursor": nxt}
