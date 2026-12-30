"""Revision listing."""

from . import canon, store
from .errors import ApiError


def list_revisions(handler, conn, post_id, viewer):
    row = store.get_post_row(conn, post_id)
    if not store.post_visible_to(conn, row, viewer):
        raise ApiError(404, "not_found")
    rows = store._load(conn, "SELECT number, body, created_at FROM post_revisions "
                       "WHERE post_id=%s ORDER BY number ASC", (post_id,))
    items = [{"number": int(r["number"]), "body": r["body"],
              "created_at": canon.fmt_utc(r["created_at"])} for r in rows]
    return handler._send(200, {"post_id": post_id, "items": items})
