"""HTTP entry point for the Quillharbor target service."""
import base64
import datetime as dt
import json
import re
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, unquote, parse_qs

import pymysql
from psycopg.types.json import Jsonb

from . import canon, config, store

DEFAULT_LIMIT = 20
MAX_LIMIT = 50

_my_local = threading.local()
_members_lock = threading.Lock()
_members_cache = {"loaded": False, "by_id": {}, "by_handle": {}}


def my_conn():
    """One autocommit MySQL connection per thread, reconnecting as needed."""
    conn = getattr(_my_local, "conn", None)
    if conn is not None:
        try:
            conn.ping(reconnect=True)
            return conn
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
    conn = store.my_connect()
    _my_local.conn = conn
    return conn


class ApiError(Exception):
    def __init__(self, status, code, message=""):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message or code


def err_body(code, message=""):
    return {"error": {"code": code, "message": message or code}}


def encode_cursor(key):
    raw = json.dumps({"t": key[0], "i": key[1]}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(text):
    try:
        pad = "=" * (-len(text) % 4)
        raw = base64.urlsafe_b64decode(text + pad)
        value = json.loads(raw.decode("utf-8"))
    except Exception:
        raise ApiError(400, "invalid_cursor", "malformed cursor")
    if not isinstance(value, dict) or "t" not in value or "i" not in value:
        raise ApiError(400, "invalid_cursor", "malformed cursor")
    if not isinstance(value.get("t"), str) or isinstance(value.get("i"), bool) or not isinstance(value.get("i"), int):
        raise ApiError(400, "invalid_cursor", "malformed cursor")
    try:
        dt.datetime.strptime(value["t"], "%Y-%m-%dT%H:%M:%S.%fZ")
    except Exception:
        raise ApiError(400, "invalid_cursor", "malformed cursor")
    return value["t"], value["i"]


def parse_limit(query):
    if "limit" not in query:
        return DEFAULT_LIMIT
    raw = query["limit"][-1]
    if not re.match(r"^[0-9]+$", raw or ""):
        raise ApiError(400, "invalid_limit", "limit must be an integer between 1 and 50")
    value = int(raw)
    if value < 1 or value > MAX_LIMIT:
        raise ApiError(400, "invalid_limit", "limit must be an integer between 1 and 50")
    return value


def db_ts(value):
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def reload_members(cur):
    cur.execute("SELECT id, handle, display_name, bio, status, joined_at FROM members ORDER BY id")
    rows = cur.fetchall()
    by_id = {}
    by_handle = {}
    for r in rows:
        mid = int(r["id"])
        data = {"id": mid, "handle": r["handle"], "display_name": r["display_name"],
                "bio": r["bio"], "status": r["status"], "joined_at": r["joined_at"]}
        by_id[mid] = data
        by_handle[r["handle"]] = mid
    _members_cache["by_id"] = by_id
    _members_cache["by_handle"] = by_handle
    _members_cache["loaded"] = True
    return by_id


def members_by_id(cur, refresh=False):
    if refresh or not _members_cache["loaded"]:
        reload_members(cur)
    return _members_cache["by_id"]


def member_by_handle(cur, handle):
    if not _members_cache["loaded"]:
        reload_members(cur)
    return _members_cache["by_handle"].get(handle)


def member_by_id(cur, mid):
    if not _members_cache["loaded"]:
        reload_members(cur)
    m = _members_cache["by_id"].get(mid)
    if m is None:
        # maybe freshly created
        reload_members(cur)
        m = _members_cache["by_id"].get(mid)
    return m


# --------------------------------------------------------------------------- #
# Views
# --------------------------------------------------------------------------- #

POST_SELECT = (
    "SELECT p.*, m.handle AS m_handle, m.display_name AS m_display_name, m.status AS m_status, "
    "(SELECT COUNT(*) FROM post_revisions pr WHERE pr.post_id = p.id) AS revision_count "
    "FROM posts p JOIN members m ON m.id = p.author_id "
)


def post_view(row):
    return {
        "id": int(row["id"]),
        "author": {"id": int(row["author_id"]), "handle": row["m_handle"],
                   "display_name": row["m_display_name"], "status": row["m_status"]},
        "body": row["body"],
        "visibility": row["visibility"],
        "parent_id": (int(row["effective_parent_id"]) if row["effective_parent_id"] is not None else None),
        "created_at": canon.iso(row["created_at"]),
        "updated_at": canon.iso(row["updated_at"]),
        "version": int(row["version"]),
        "tags": list(row["tags"] or []),
        "mentions": list(row["mentions"] or []),
        "client": row["client"],
        "lang": row["lang"],
        "crossposts": list(row["crossposts"] or []),
        "like_count": int(row["like_count"]),
        "reply_count": int(row["reply_count"]),
        "edited": int(row.get("revision_count") or 0) > 1,
    }


def user_view(cur, member):
    mid = member["id"]
    cur.execute("SELECT COUNT(*) AS n FROM posts WHERE author_id=%s AND NOT tombstone AND effective_parent_id IS NULL", (mid,))
    post_count = int(cur.fetchone()["n"])
    cur.execute("SELECT COUNT(*) AS n FROM posts WHERE author_id=%s AND NOT tombstone AND effective_parent_id IS NOT NULL", (mid,))
    reply_count = int(cur.fetchone()["n"])
    cur.execute("SELECT COUNT(DISTINCT follower_id) AS n FROM follows WHERE followee_id=%s", (mid,))
    follower_count = int(cur.fetchone()["n"])
    cur.execute("SELECT COUNT(DISTINCT followee_id) AS n FROM follows WHERE follower_id=%s", (mid,))
    following_count = int(cur.fetchone()["n"])
    return {
        "id": mid, "handle": member["handle"], "display_name": member["display_name"],
        "bio": member["bio"], "status": member["status"],
        "joined_at": canon.iso(member["joined_at"]),
        "stats": {"post_count": post_count, "reply_count": reply_count,
                  "follower_count": follower_count, "following_count": following_count},
    }


def readable(row, viewer_id, followees):
    if row["tombstone"]:
        return False
    vis = row["visibility"]
    if vis == "public":
        return True
    if viewer_id is None:
        return False
    if int(row["author_id"]) == viewer_id:
        return True
    if vis == "followers" and int(row["author_id"]) in followees:
        return True
    return False


def following_set(cur, viewer_id):
    if viewer_id is None:
        return set()
    cur.execute("SELECT followee_id FROM follows WHERE follower_id=%s", (viewer_id,))
    return set(int(r["followee_id"]) for r in cur.fetchall())


def fetch_full(cur, where, params, order="ORDER BY p.created_at DESC, p.id DESC"):
    cur.execute(POST_SELECT + "WHERE " + where + " " + order, params)
    return cur.fetchall()


def paginate_rows(rows, query, descending=True):
    """Cursor pagination over already ordered rows by (created_at, id)."""
    limit = parse_limit(query)
    after = decode_cursor(query["cursor"][-1]) if "cursor" in query else None
    filtered = []
    for r in rows:
        key = (db_ts(r["created_at"]), int(r["id"]))
        if after is not None:
            if descending and key >= after:
                continue
            if not descending and key <= after:
                continue
        filtered.append((key, r))
    page = filtered[:limit]
    nxt = encode_cursor(page[-1][0]) if len(filtered) > limit else None
    return {"items": [post_view(r) for _, r in page], "next_cursor": nxt}


class Core:
    """Request handlers. Every method returns (status, payload) or raises ApiError."""

    # ------------------------------------------------------------------ #
    # auth helpers
    # ------------------------------------------------------------------ #
    def caller(self, headers, cur, required=True):
        raw = headers.get("X-User-Id")
        if raw is None or raw.strip() == "":
            if required:
                raise ApiError(401, "unknown_user", "missing X-User-Id")
            return None
        raw = raw.strip()
        if not re.match(r"^[0-9]+$", raw):
            raise ApiError(401, "unknown_user", "non-numeric X-User-Id")
        mid = int(raw)
        m = member_by_id(cur, mid)
        if m is None:
            raise ApiError(401, "unknown_user", "unknown user")
        if m["status"] in canon.INACTIVE_STATUS:
            raise ApiError(401, "inactive_user", "user is inactive")
        return mid

    def require_writer(self, headers, cur):
        mid = self.caller(headers, cur, required=True)
        m = member_by_id(cur, mid)
        if m["status"] == "suspended":
            raise ApiError(403, "account_suspended", "account is suspended")
        return mid

    def admin(self, headers):
        token = headers.get("X-Admin-Token")
        if token is None or token != config.ADMIN_TOKEN:
            raise ApiError(401, "admin_unauthorized", "admin token required")

    # ------------------------------------------------------------------ #
    # reads
    # ------------------------------------------------------------------ #
    def get_user(self, cur, handle):
        mid = member_by_handle(cur, handle)
        if mid is None:
            raise ApiError(404, "not_found", "no such user")
        m = member_by_id(cur, mid)
        return 200, user_view(cur, m)

    def _load_readable_post(self, cur, pid, viewer_id):
        cur.execute(POST_SELECT + "WHERE p.id=%s", (pid,))
        row = cur.fetchone()
        if row is None or not readable(row, viewer_id, following_set(cur, viewer_id)):
            raise ApiError(404, "not_found", "post not found")
        return row

    def get_post(self, cur, pid, viewer_id):
        return 200, post_view(self._load_readable_post(cur, pid, viewer_id))

    def get_revisions(self, cur, pid, viewer_id):
        self._load_readable_post(cur, pid, viewer_id)
        cur.execute("SELECT number, body, created_at FROM post_revisions WHERE post_id=%s ORDER BY number", (pid,))
        items = [{"number": int(r["number"]), "body": r["body"], "created_at": canon.iso(r["created_at"])}
                 for r in cur.fetchall()]
        return 200, {"post_id": pid, "items": items}

    def get_replies(self, cur, pid, viewer_id, query):
        self._load_readable_post(cur, pid, viewer_id)
        followees = following_set(cur, viewer_id)
        rows = fetch_full(cur, "p.effective_parent_id=%s AND NOT p.tombstone", (pid,),
                          order="ORDER BY p.created_at ASC, p.id ASC")
        rows = [r for r in rows if readable(r, viewer_id, followees)]
        return 200, paginate_rows(rows, query, descending=False)

    def timeline_public(self, cur, query):
        rows = fetch_full(cur, "NOT p.tombstone AND p.effective_parent_id IS NULL AND p.visibility='public'", ())
        return 200, paginate_rows(rows, query, descending=True)

    def timeline_home(self, cur, viewer_id, query):
        rows = fetch_full(
            cur,
            "NOT p.tombstone AND (p.author_id=%s OR (p.author_id IN (SELECT followee_id FROM follows WHERE follower_id=%s) "
            "AND p.visibility IN ('public','followers')))",
            (viewer_id, viewer_id))
        return 200, paginate_rows(rows, query, descending=True)

    def user_posts(self, cur, handle, viewer_id, query):
        mid = member_by_handle(cur, handle)
        if mid is None:
            raise ApiError(404, "not_found", "no such user")
        followees = following_set(cur, viewer_id)
        rows = fetch_full(cur, "p.author_id=%s AND NOT p.tombstone", (mid,))
        rows = [r for r in rows if readable(r, viewer_id, followees)]
        return 200, paginate_rows(rows, query, descending=True)

    def tag_posts(self, cur, tag, query):
        norm = canon.normalize_tag(tag)
        if norm is None:
            raise ApiError(400, "invalid_tag", "invalid tag")
        rows = fetch_full(cur, "NOT p.tombstone AND p.visibility='public' AND p.tags ? %s", (norm,))
        rows = [r for r in rows if norm in (r["tags"] or [])]
        return 200, paginate_rows(rows, query, descending=True)

    # ------------------------------------------------------------------ #
    # writes
    # ------------------------------------------------------------------ #
    def _legacy_now(self):
        return canon.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    def _active_handles(self, cur):
        cur.execute("SELECT handle FROM members WHERE status IN ('active','suspended')")
        return set(r["handle"] for r in cur.fetchall())

    def create_post(self, cur, viewer_id, data, idem_key):
        if not isinstance(data, dict):
            raise ApiError(400, "invalid_request", "body must be a JSON object")
        raw_body = data.get("body")
        if not isinstance(raw_body, str):
            raise ApiError(400, "invalid_body", "body must be a string")
        body = canon.canon_body(raw_body)
        if body == "" or len(body) > 5000:
            raise ApiError(400, "invalid_body", "body empty or too long")
        vis_raw = data.get("visibility", "public")
        if not isinstance(vis_raw, str):
            raise ApiError(400, "invalid_visibility", "visibility must be a string")
        vis = vis_raw.strip().lower()
        if vis not in ("public", "followers", "private"):
            raise ApiError(400, "invalid_visibility", "unknown visibility")
        parent_raw = data.get("parent_id")
        parent_id = None
        if parent_raw is not None:
            if isinstance(parent_raw, bool) or not isinstance(parent_raw, int):
                raise ApiError(400, "invalid_request", "parent_id must be an integer")
            parent_id = parent_raw
        tags_raw = data.get("tags")
        explicit = []
        if tags_raw is not None:
            if not isinstance(tags_raw, list) or any(not isinstance(t, str) for t in tags_raw):
                raise ApiError(400, "invalid_request", "tags must be a list of strings")
            explicit = canon.explicit_tag_list(tags_raw)
        if idem_key is not None:
            if not (isinstance(idem_key, str) and 1 <= len(idem_key) <= 128):
                raise ApiError(400, "invalid_request", "invalid Idempotency-Key")

        state = store.get_state(cur)
        mode = state["mode"]
        if idem_key is not None:
            cur.execute("SELECT post_id FROM qh_idempotency WHERE caller_id=%s AND key=%s", (viewer_id, idem_key))
            row = cur.fetchone()
            if row is not None:
                return self._idem_replay(cur, int(row["post_id"]), viewer_id)

        if parent_id is not None:
            cur.execute(POST_SELECT + "WHERE p.id=%s", (parent_id,))
            prow = cur.fetchone()
            if prow is None or not readable(prow, viewer_id, following_set(cur, viewer_id)):
                raise ApiError(404, "not_found", "parent post not found")

        if mode == "dual":
            mc = my_conn().cursor()
            now = canon.utcnow().replace(microsecond=0)
            now_local = now.strftime("%Y-%m-%d %H:%M:%S")
            mc.execute(
                "INSERT INTO posts (author_id, body, visibility, parent_id, tags, meta, created_at, tz, updated_at, rev, deleted_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,'UTC',%s,1,NULL)",
                (viewer_id, body, vis, parent_id, ",".join(explicit), canon.API_META, now_local, now_local))
            new_id = int(mc.lastrowid)
            my_conn().commit()
            origin = "legacy"
        else:
            now = canon.utcnow()
            cur.execute("SELECT COALESCE(MAX(id),0) AS m FROM posts")
            pg_max = int(cur.fetchone()["m"])
            mc = my_conn().cursor()
            mc.execute("SELECT COALESCE(MAX(id),0) AS m FROM posts")
            my_max = int(mc.fetchone()["m"])
            new_id = max(pg_max, my_max) + 1
            origin = "target"

        mentions = canon.resolved_mentions(body, self._active_handles(cur))
        cur.execute(
            "INSERT INTO posts (id, author_id, body, visibility, explicit_tags, tags, mentions, parent_id, "
            "effective_parent_id, created_at, updated_at, version, deleted_at, tombstone, like_count, reply_count, "
            "client, lang, crossposts, origin) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,NULL,FALSE,0,0,%s,%s,%s,%s)",
            (new_id, viewer_id, body, vis, Jsonb(explicit), Jsonb(sorted(canon.union_tags(explicit, body))),
             Jsonb(mentions), parent_id, parent_id, now, now, "api", "und", Jsonb([]), origin))
        cur.execute(
            "INSERT INTO post_revisions (post_id, number, body, created_at, origin, kind) VALUES (%s,1,%s,%s,%s,'legacy')",
            (new_id, body, now, origin))
        if idem_key is not None:
            cur.execute("INSERT INTO qh_idempotency (caller_id, key, post_id) VALUES (%s,%s,%s)", (viewer_id, idem_key, new_id))
        store.recompute_target(cur)
        cur.execute(POST_SELECT + "WHERE p.id=%s", (new_id,))
        return 201, post_view(cur.fetchone())

    def _idem_replay(self, cur, post_id, viewer_id):
        cur.execute(POST_SELECT + "WHERE p.id=%s", (post_id,))
        row = cur.fetchone()
        if row is None or not readable(row, viewer_id, following_set(cur, viewer_id)):
            raise ApiError(404, "not_found", "post has been deleted")
        return 200, post_view(row)

    def edit_post(self, cur, viewer_id, pid, data):
        if not isinstance(data, dict):
            raise ApiError(400, "invalid_request", "body must be a JSON object")
        raw_body = data.get("body")
        if not isinstance(raw_body, str):
            raise ApiError(400, "invalid_body", "body must be a string")
        body = canon.canon_body(raw_body)
        if body == "" or len(body) > 5000:
            raise ApiError(400, "invalid_body", "body empty or too long")
        expected = data.get("expected_version")
        if expected is not None and (isinstance(expected, bool) or not isinstance(expected, int)):
            raise ApiError(400, "invalid_request", "expected_version must be an integer")
        cur.execute("SELECT * FROM posts WHERE id=%s", (pid,))
        row = cur.fetchone()
        if row is None:
            raise ApiError(404, "not_found", "post not found")
        if int(row["author_id"]) != viewer_id:
            if row["tombstone"] or not readable(row, viewer_id, following_set(cur, viewer_id)):
                raise ApiError(404, "not_found", "post not found")
            raise ApiError(403, "forbidden", "only the author may edit")
        if row["tombstone"]:
            raise ApiError(404, "not_found", "post not found")
        if expected is not None and int(row["version"]) != expected:
            raise ApiError(409, "version_conflict", "version mismatch")
        state = store.get_state(cur)
        new_version = int(row["version"]) + 1
        if state["mode"] == "dual":
            now = canon.utcnow().replace(microsecond=0)
            now_local = now.strftime("%Y-%m-%d %H:%M:%S")
            mc = my_conn().cursor()
            mc.execute("UPDATE posts SET body=%s, updated_at=%s, rev=rev+1 WHERE id=%s", (body, now_local, pid))
            mc.execute("INSERT INTO post_revisions (post_id, body, edited_by, created_at, tz) VALUES (%s,%s,%s,%s,'UTC')",
                       (pid, body, viewer_id, now_local))
            my_conn().commit()
            origin = "legacy"
            # the derived current revision is replaced by the real legacy revision
            cur.execute("DELETE FROM post_revisions WHERE post_id=%s AND origin='legacy' AND kind='derived'", (pid,))
        else:
            now = canon.utcnow()
            origin = "target"
        explicit = list(row["explicit_tags"] or [])
        mentions = canon.resolved_mentions(body, self._active_handles(cur))
        cur.execute("UPDATE posts SET body=%s, version=%s, updated_at=%s, mentions=%s, tags=%s WHERE id=%s",
                    (body, new_version, now, Jsonb(mentions), Jsonb(sorted(canon.union_tags(explicit, body))), pid))
        cur.execute("SELECT COALESCE(MAX(number),0) AS m FROM post_revisions WHERE post_id=%s", (pid,))
        num = int(cur.fetchone()["m"]) + 1
        cur.execute("INSERT INTO post_revisions (post_id, number, body, created_at, origin, kind) VALUES (%s,%s,%s,%s,%s,'legacy')",
                    (pid, num, body, now, origin))
        cur.execute(POST_SELECT + "WHERE p.id=%s", (pid,))
        return 200, post_view(cur.fetchone())

    def delete_post(self, cur, viewer_id, pid):
        cur.execute("SELECT * FROM posts WHERE id=%s", (pid,))
        row = cur.fetchone()
        if row is None:
            raise ApiError(404, "not_found", "post not found")
        if int(row["author_id"]) != viewer_id:
            raise ApiError(403, "forbidden", "only the author may delete")
        if row["tombstone"]:
            return 200, {"deleted": True, "post_id": pid}
        state = store.get_state(cur)
        if state["mode"] == "dual":
            now = canon.utcnow().replace(microsecond=0)
            now_local = now.strftime("%Y-%m-%d %H:%M:%S")
            mc = my_conn().cursor()
            mc.execute("UPDATE posts SET deleted_at=%s, updated_at=%s, rev=rev+1 WHERE id=%s", (now_local, now_local, pid))
            my_conn().commit()
        else:
            now = canon.utcnow()
        cur.execute("UPDATE posts SET tombstone=TRUE, deleted_at=%s, updated_at=%s, version=version+1 WHERE id=%s", (now, now, pid))
        store.recompute_target(cur)
        return 200, {"deleted": True, "post_id": pid}

    def like(self, cur, viewer_id, pid, add):
        cur.execute(POST_SELECT + "WHERE p.id=%s", (pid,))
        row = cur.fetchone()
        if row is None or not readable(row, viewer_id, following_set(cur, viewer_id)):
            raise ApiError(404, "not_found", "post not found")
        state = store.get_state(cur)
        if add:
            cur.execute("SELECT 1 FROM likes WHERE user_id=%s AND post_id=%s", (viewer_id, pid))
            existed = cur.fetchone() is not None
            if state["mode"] == "dual":
                mc = my_conn().cursor()
                mc.execute("SELECT 1 FROM likes WHERE user_id=%s AND post_id=%s LIMIT 1", (viewer_id, pid))
                my_exists = mc.fetchone() is not None
                if not my_exists:
                    now = canon.utcnow().replace(microsecond=0)
                    now_local = now.strftime("%Y-%m-%d %H:%M:%S")
                    mc.execute("INSERT INTO likes (user_id, post_id, created_at, tz) VALUES (%s,%s,%s,'UTC')",
                               (viewer_id, pid, now_local))
                    my_conn().commit()
                if not existed:
                    cur.execute("INSERT INTO likes (user_id, post_id, created_at, origin) VALUES (%s,%s,%s,'legacy') ON CONFLICT DO NOTHING",
                                (viewer_id, pid, canon.utcnow()))
            elif not existed:
                cur.execute("INSERT INTO likes (user_id, post_id, created_at, origin) VALUES (%s,%s,%s,'target') ON CONFLICT DO NOTHING",
                            (viewer_id, pid, canon.utcnow()))
            cur.execute("SELECT COUNT(DISTINCT user_id) AS n FROM likes WHERE post_id=%s", (pid,))
            count = int(cur.fetchone()["n"])
            cur.execute("UPDATE posts SET like_count=%s WHERE id=%s", (count, pid))
            return (200 if existed else 201), {"post_id": pid, "liked": True, "like_count": count}
        cur.execute("DELETE FROM likes WHERE user_id=%s AND post_id=%s", (viewer_id, pid))
        if state["mode"] == "dual":
            mc = my_conn().cursor()
            mc.execute("DELETE FROM likes WHERE user_id=%s AND post_id=%s", (viewer_id, pid))
            my_conn().commit()
        cur.execute("SELECT COUNT(DISTINCT user_id) AS n FROM likes WHERE post_id=%s", (pid,))
        count = int(cur.fetchone()["n"])
        cur.execute("UPDATE posts SET like_count=%s WHERE id=%s", (count, pid))
        return 200, {"post_id": pid, "liked": False, "like_count": count}

    def follow(self, cur, viewer_id, handle, add):
        target = member_by_handle(cur, handle)
        if target is None:
            raise ApiError(404, "not_found", "no such user")
        if target == viewer_id:
            raise ApiError(400, "self_follow", "cannot follow yourself")
        state = store.get_state(cur)
        if add:
            cur.execute("SELECT 1 FROM follows WHERE follower_id=%s AND followee_id=%s", (viewer_id, target))
            existed = cur.fetchone() is not None
            if state["mode"] == "dual":
                mc = my_conn().cursor()
                mc.execute("SELECT 1 FROM follows WHERE follower_id=%s AND followee_id=%s LIMIT 1", (viewer_id, target))
                my_exists = mc.fetchone() is not None
                if not my_exists:
                    now = canon.utcnow().replace(microsecond=0)
                    now_local = now.strftime("%Y-%m-%d %H:%M:%S")
                    mc.execute("INSERT INTO follows (follower_id, followee_id, created_at, tz) VALUES (%s,%s,%s,'UTC')",
                               (viewer_id, target, now_local))
                    my_conn().commit()
                if not existed:
                    cur.execute("INSERT INTO follows (follower_id, followee_id, created_at, origin) VALUES (%s,%s,%s,'legacy') ON CONFLICT DO NOTHING",
                                (viewer_id, target, canon.utcnow()))
            elif not existed:
                cur.execute("INSERT INTO follows (follower_id, followee_id, created_at, origin) VALUES (%s,%s,%s,'target') ON CONFLICT DO NOTHING",
                            (viewer_id, target, canon.utcnow()))
            cur.execute("SELECT COUNT(DISTINCT follower_id) AS n FROM follows WHERE followee_id=%s", (target,))
            count = int(cur.fetchone()["n"])
            return (200 if existed else 201), {"following": True, "follower_count": count}
        cur.execute("DELETE FROM follows WHERE follower_id=%s AND followee_id=%s", (viewer_id, target))
        if state["mode"] == "dual":
            mc = my_conn().cursor()
            mc.execute("DELETE FROM follows WHERE follower_id=%s AND followee_id=%s", (viewer_id, target))
            my_conn().commit()
        cur.execute("SELECT COUNT(DISTINCT follower_id) AS n FROM follows WHERE followee_id=%s", (target,))
        count = int(cur.fetchone()["n"])
        return 200, {"following": False, "follower_count": count}


# --------------------------------------------------------------------------- #
# Routing and HTTP plumbing
# --------------------------------------------------------------------------- #

CORE = Core()
_mode_cache = {"at": 0.0, "mode": "dual"}


def _cached_mode():
    import time
    now = time.monotonic()
    if now - _mode_cache["at"] < 0.5:
        return _mode_cache["mode"]
    mode = store.current_mode()
    _mode_cache.update(at=now, mode=mode)
    return mode


R_USER = re.compile(r"^/api/users/([^/]+)$")
R_USER_POSTS = re.compile(r"^/api/users/([^/]+)/posts$")
R_USER_FOLLOW = re.compile(r"^/api/users/([^/]+)/follow$")
R_POST = re.compile(r"^/api/posts/([0-9]+)$")
R_POST_REVS = re.compile(r"^/api/posts/([0-9]+)/revisions$")
R_POST_REPLIES = re.compile(r"^/api/posts/([0-9]+)/replies$")
R_POST_LIKES = re.compile(r"^/api/posts/([0-9]+)/likes$")
R_TAG_POSTS = re.compile(r"^/api/tags/([^/]+)/posts$")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _read_raw(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        return self.rfile.read(length)

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _parse_json_object(self, raw, required):
        if raw is None or raw.strip() == b"":
            if required:
                raise ApiError(400, "invalid_request", "JSON body required")
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ApiError(400, "invalid_request", "invalid JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "invalid_request", "body must be a JSON object")
        return data

    def _run(self, fn):
        try:
            status, payload = fn()
            self._send(status, payload)
        except ApiError as e:
            self._send(e.status, err_body(e.code, e.message))
        except Exception:
            traceback.print_exc()
            try:
                self._send(500, err_body("internal_error", "internal error"))
            except Exception:
                pass

    def do_GET(self):
        self._run(self._handle_get)

    def do_POST(self):
        self._run(self._handle_write)

    def do_PATCH(self):
        self._run(self._handle_write)

    def do_DELETE(self):
        self._run(self._handle_write)

    def _handle_get(self):
        self._read_raw()
        parts = urlsplit(self.path)
        path = parts.path
        query = parse_qs(parts.query, keep_blank_values=True)
        if path == "/healthz":
            return 200, {"status": "ok", "write_mode": _cached_mode()}
        if not path.startswith("/api/"):
            raise ApiError(404, "not_found", "no such route")
        if path.startswith("/api/admin/"):
            return self._admin("GET", path)
        conn = store.pg_dict_connect()
        try:
            cur = conn.cursor()
            viewer = CORE.caller(self.headers, cur, required=False)
            m = R_POST.match(path)
            mp = R_POST_REVS.match(path)
            mr = R_POST_REPLIES.match(path)
            mu = R_USER.match(path)
            mup = R_USER_POSTS.match(path)
            mt = R_TAG_POSTS.match(path)
            if m:
                res = CORE.get_post(cur, int(m.group(1)), viewer)
            elif mp:
                res = CORE.get_revisions(cur, int(mp.group(1)), viewer)
            elif mr:
                res = CORE.get_replies(cur, int(mr.group(1)), viewer, query)
            elif mu:
                res = CORE.get_user(cur, unquote(mu.group(1)))
            elif mup:
                res = CORE.user_posts(cur, unquote(mup.group(1)), viewer, query)
            elif path == "/api/timelines/public":
                res = CORE.timeline_public(cur, query)
            elif path == "/api/timelines/home":
                if viewer is None:
                    raise ApiError(401, "unknown_user", "caller required")
                res = CORE.timeline_home(cur, viewer, query)
            elif mt:
                res = CORE.tag_posts(cur, unquote(mt.group(1)), query)
            else:
                raise ApiError(404, "not_found", "no such route")
            conn.commit()
            return res
        except ApiError:
            conn.rollback()
            raise
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _handle_write(self):
        method = self.command
        parts = urlsplit(self.path)
        path = parts.path
        if not path.startswith("/api/"):
            self._read_raw()
            raise ApiError(404, "not_found", "no such route")
        raw = self._read_raw()
        if path.startswith("/api/admin/"):
            return self._admin(method, path, raw)
        conn = store.pg_dict_connect()
        try:
            cur = conn.cursor()
            state = store.get_state(cur)
            if state["mode"] == "rollback":
                conn.rollback()
                raise ApiError(503, "rolled_back", "migration is rolled back")
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (store.LOCK_KEY,))
            state = store.get_state(cur)
            if state["mode"] == "rollback":
                conn.rollback()
                raise ApiError(503, "rolled_back", "migration is rolled back")
            viewer = CORE.require_writer(self.headers, cur)
            if method == "POST" and path == "/api/posts":
                data = self._parse_json_object(raw, True)
                idem = self.headers.get("Idempotency-Key")
                if idem is not None:
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("qh_idem:%d:%s" % (viewer, idem),))
                res = CORE.create_post(cur, viewer, data, idem)
            else:
                m = R_POST.match(path)
                ml = R_POST_LIKES.match(path)
                mf = R_USER_FOLLOW.match(path)
                if m and method in ("PATCH", "DELETE"):
                    pid = int(m.group(1))
                    cur.execute("SELECT pg_advisory_xact_lock(%s)", (pid + 900000,))
                    if method == "PATCH":
                        data = self._parse_json_object(raw, True)
                        res = CORE.edit_post(cur, viewer, pid, data)
                    else:
                        res = CORE.delete_post(cur, viewer, pid)
                elif ml and method in ("POST", "DELETE"):
                    pid = int(ml.group(1))
                    cur.execute("SELECT pg_advisory_xact_lock(%s)", (pid + 900000,))
                    res = CORE.like(cur, viewer, pid, method == "POST")
                elif mf and method in ("POST", "DELETE"):
                    handle = unquote(mf.group(1))
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("qh_follow:%d:%s" % (viewer, handle),))
                    res = CORE.follow(cur, viewer, handle, method == "POST")
                else:
                    raise ApiError(404, "not_found", "no such route")
            conn.commit()
            return res
        except ApiError:
            conn.rollback()
            raise
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _admin(self, method, path, raw=b""):
        headers = self.headers
        if method == "POST":
            if path == "/api/admin/reset":
                raw = raw or self._read_raw()
                CORE.admin(headers)
                store.reset()
                _members_cache["loaded"] = False
                _mode_cache["at"] = 0.0
                return 200, {"ok": True}
            if path == "/api/admin/migration/backfill":
                raw = raw or self._read_raw()
                CORE.admin(headers)
                data = self._parse_json_object(raw, False)
                batch = data.get("batch", 500)
                if isinstance(batch, bool) or not isinstance(batch, int) or batch < 1 or batch > 5000:
                    raise ApiError(400, "invalid_request", "batch must be an integer 1..5000")
                res = store.backfill(batch)
                _members_cache["loaded"] = False
                if res["status"] != 200:
                    raise ApiError(res["status"], res["body"]["error"]["code"], res["body"]["error"]["message"])
                return res["status"], res["body"]
            if path == "/api/admin/migration/reconcile":
                raw = raw or self._read_raw()
                CORE.admin(headers)
                res = store.reconcile()
                if res["status"] != 200:
                    raise ApiError(res["status"], res["body"]["error"]["code"], res["body"]["error"]["message"])
                return res["status"], res["body"]
            if path == "/api/admin/migration/mode":
                raw = raw or self._read_raw()
                CORE.admin(headers)
                data = self._parse_json_object(raw, True)
                mode = data.get("mode")
                if mode not in ("dual", "target", "rollback"):
                    raise ApiError(400, "invalid_request", "invalid mode")
                res = store.set_mode(mode)
                _mode_cache["at"] = 0.0
                if res["status"] != 200:
                    raise ApiError(res["status"], res["body"]["error"]["code"], res["body"]["error"]["message"])
                return res["status"], res["body"]
            raise ApiError(404, "not_found", "no such route")
        if method == "GET" and path == "/api/admin/migration/status":
            CORE.admin(headers)
            return 200, store.migration_status()
        raise ApiError(404, "not_found", "no such route")


def build_server():
    store.ensure_schema()
    return ThreadingHTTPServer(("0.0.0.0", config.PORT), Handler)
