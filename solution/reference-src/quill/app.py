"""HTTP application: routing, identity, write gate and handlers."""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import backfill, canon, config, reconcile, schema, store, writes
from .db import pg_connect
from .errors import ApiError
from .replies import list_replies
from .revisions import list_revisions

ID_RE = re.compile(r"^[0-9]{1,18}$")
SQ = "'"

POST_COLS = ("SELECT p.*, m.handle AS a_handle, m.display_name AS a_display, "
             "m.status AS a_status FROM posts p JOIN members m ON m.id=p.author_id ")


def _json_body(raw):
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        raise ApiError(400, "invalid_request")


def _member_id(value):
    if value is None:
        raise ApiError(401, "unknown_user")
    raw = value.strip()
    if not ID_RE.match(raw):
        raise ApiError(401, "unknown_user")
    return int(raw)


def resolve_viewer(conn, headers):
    raw = headers.get("X-User-Id")
    if raw is None:
        return None
    mid = _member_id(raw)
    member = store.get_member(conn, mid)
    if member is None:
        raise ApiError(401, "unknown_user")
    if member["status"] in ("anonymized", "deleted"):
        raise ApiError(401, "inactive_user")
    return member


def require_writer(conn, headers, mode):
    member = resolve_viewer(conn, headers)
    if member is None:
        raise ApiError(401, "unknown_user")
    if member["status"] == "suspended":
        raise ApiError(403, "account_suspended")
    if mode == "rollback":
        raise ApiError(503, "rolled_back")
    return member


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Quillharbor/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _error(self, exc):
        self._send(exc.status, {"error": {"code": exc.code, "message": exc.message}})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        self.raw_body = self.rfile.read(length) if length else b""
        try:
            self._route(method)
        except ApiError as exc:
            self._error(exc)
        except Exception as exc:
            self._send(500, {"error": {"code": "internal", "message": str(exc)[:200]}})

    def _route(self, method):
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        qs = parse_qs(parts.query, keep_blank_values=True)
        seg = [unquote(s) for s in path.split("/") if s]

        if path == "/healthz" and method == "GET":
            conn = pg_connect(autocommit=True)
            try:
                mode = store.mode_of(conn)
            finally:
                conn.close()
            return self._send(200, {"status": "ok", "write_mode": mode})

        if seg[:2] == ["api", "admin"]:
            return self._admin(method, seg)
        if seg[:1] != ["api"]:
            raise ApiError(404, "not_found")

        conn = pg_connect()
        try:
            mode = store.mode_of(conn)
            if method != "GET" and mode == "rollback":
                raise ApiError(503, "rolled_back")
            viewer = resolve_viewer(conn, self.headers)
            return self._api(method, seg, qs, conn, viewer, mode)
        finally:
            conn.close()

    def _api(self, method, seg, qs, conn, viewer, mode):
        def need_writer():
            return require_writer(conn, self.headers, mode)

        if seg == ["api", "timelines", "public"] and method == "GET":
            base = (POST_COLS + "WHERE p.state = " + SQ + "visible" + SQ +
                    " AND p.effective_parent_id IS NULL AND p.visibility = " + SQ + "public" + SQ)
            page, nxt = store.paginate(conn, base, [], True, qs,
                                       lambda r: store.post_visible_to(conn, r, viewer))
            return self._send(200, store.page_payload(conn, page, nxt))

        if seg == ["api", "timelines", "home"] and method == "GET":
            if viewer is None:
                raise ApiError(401, "unknown_user")
            base = (POST_COLS + "WHERE p.state = " + SQ + "visible" + SQ +
                    " AND (p.author_id = %s OR EXISTS (SELECT 1 FROM follows f "
                    "WHERE f.follower_id = %s AND f.followee_id = p.author_id))")
            page, nxt = store.paginate(conn, base, [viewer["id"], viewer["id"]], True, qs,
                                       lambda r: store.post_visible_to(conn, r, viewer))
            return self._send(200, store.page_payload(conn, page, nxt))

        if seg[:2] == ["api", "tags"] and len(seg) == 4 and seg[3] == "posts" and method == "GET":
            tag = canon.canonical_tag_candidate(seg[2])
            if tag is None:
                raise ApiError(400, "invalid_tag")
            base = (POST_COLS + "WHERE p.state = " + SQ + "visible" + SQ +
                    " AND p.visibility = " + SQ + "public" + SQ + " AND p.tags ? %s")
            page, nxt = store.paginate(conn, base, [tag], True, qs,
                                       lambda r: store.post_visible_to(conn, r, viewer))
            return self._send(200, store.page_payload(conn, page, nxt))

        if seg[:2] == ["api", "users"] and len(seg) == 3 and method == "GET":
            member = store.get_member_by_handle(conn, seg[2])
            if member is None:
                raise ApiError(404, "not_found")
            return self._send(200, store.user_view(conn, member))

        if (seg[:2] == ["api", "users"] and len(seg) == 4 and seg[3] == "posts"
                and method == "GET"):
            member = store.get_member_by_handle(conn, seg[2])
            if member is None:
                raise ApiError(404, "not_found")
            base = (POST_COLS + "WHERE p.state = " + SQ + "visible" + SQ +
                    " AND p.author_id = %s")
            page, nxt = store.paginate(conn, base, [member["id"]], True, qs,
                                       lambda r: store.post_visible_to(conn, r, viewer))
            return self._send(200, store.page_payload(conn, page, nxt))

        if seg[:2] == ["api", "users"] and len(seg) == 4 and seg[3] == "follow":
            if method not in ("POST", "DELETE"):
                raise ApiError(404, "not_found")
            member = need_writer()
            status, payload = writes.set_follow(member, seg[2], method == "POST")
            return self._send(status, payload)

        if seg == ["api", "posts"] and method == "POST":
            member = need_writer()
            status, payload = writes.create_post(member, _json_body(self.raw_body), self.headers)
            return self._send(status, payload)

        if seg[:2] == ["api", "posts"] and len(seg) >= 3:
            if not ID_RE.match(seg[2]):
                raise ApiError(404, "not_found")
            post_id = int(seg[2])
            if len(seg) == 3:
                if method == "GET":
                    row = store.get_post_row(conn, post_id)
                    if not store.post_visible_to(conn, row, viewer):
                        raise ApiError(404, "not_found")
                    return self._send(200, store.post_view(conn, row))
                if method == "PATCH":
                    member = need_writer()
                    status, payload = writes.edit_post(member, post_id, _json_body(self.raw_body))
                    return self._send(status, payload)
                if method == "DELETE":
                    member = need_writer()
                    status, payload = writes.delete_post(member, post_id)
                    return self._send(status, payload)
                raise ApiError(404, "not_found")
            tail = seg[3]
            if tail == "replies" and method == "GET":
                return list_replies(self, conn, post_id, qs, viewer)
            if tail == "revisions" and method == "GET":
                return list_revisions(self, conn, post_id, viewer)
            if tail == "likes" and method in ("POST", "DELETE"):
                member = need_writer()
                status, payload = writes.set_like(member, post_id, method == "POST")
                return self._send(status, payload)
        raise ApiError(404, "not_found")

    def _admin(self, method, seg):
        token = self.headers.get("X-Admin-Token")
        if not config.ADMIN_TOKEN or token != config.ADMIN_TOKEN:
            raise ApiError(401, "admin_unauthorized")
        body = _json_body(self.raw_body) if self.raw_body else {}
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise ApiError(400, "invalid_request")
        conn = pg_connect()
        try:
            if seg == ["api", "admin", "reset"] and method == "POST":
                schema.reset(conn)
                return self._send(200, {"ok": True})
            if seg == ["api", "admin", "migration", "status"] and method == "GET":
                st = store.state_of(conn)
                return self._send(200, {"mode": st["mode"],
                                        "backfill_complete": bool(st["backfill_complete"]),
                                        "reconcile_ok": bool(st["reconcile_ok"])})
            if seg == ["api", "admin", "migration", "backfill"] and method == "POST":
                batch = body.get("batch", 500)
                if (not isinstance(batch, int) or isinstance(batch, bool)
                        or batch < 1 or batch > 5000):
                    raise ApiError(400, "invalid_request")
                return self._send(200, backfill.run(batch))
            if seg == ["api", "admin", "migration", "reconcile"] and method == "POST":
                return self._send(200, reconcile.run())
            if seg == ["api", "admin", "migration", "mode"] and method == "POST":
                return self._set_mode(conn, body)
        finally:
            conn.close()
        raise ApiError(404, "not_found")

    def _set_mode(self, conn, body):
        want = body.get("mode")
        if want not in ("dual", "target", "rollback"):
            raise ApiError(400, "invalid_request")
        st = store.state_of(conn)
        cur_mode = st["mode"]
        if want == cur_mode:
            return self._send(200, {"ok": True, "mode": want})
        allowed = [("dual", "target"), ("dual", "rollback"), ("target", "rollback"),
                   ("rollback", "dual")]
        if (cur_mode, want) not in allowed:
            raise ApiError(409, "invalid_transition")
        if want == "target" and not (st["backfill_complete"] and st["reconcile_ok"]):
            raise ApiError(409, "not_ready")
        if want == "rollback":
            store.update_state(conn, mode=want, reconcile_ok=False, backfill_complete=False)
        else:
            store.update_state(conn, mode=want)
        return self._send(200, {"ok": True, "mode": want})


def build_server():
    return ThreadingHTTPServer(("0.0.0.0", config.PORT), Handler)
