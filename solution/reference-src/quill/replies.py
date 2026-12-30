"""Reply listing (direct children by effective parent, ascending)."""

from . import store
from .errors import ApiError


def list_replies(handler, conn, post_id, qs, viewer):
    row = store.get_post_row(conn, post_id)
    if not store.post_visible_to(conn, row, viewer):
        raise ApiError(404, "not_found")
    base = ("SELECT p.*, m.handle AS a_handle, m.display_name AS a_display, "
            "m.status AS a_status FROM posts p JOIN members m ON m.id = p.author_id "
            "WHERE p.state = 'visible' AND p.effective_parent_id = %s")
    page, nxt = store.paginate(conn, base, [post_id], False, qs,
                               lambda r: store.post_visible_to(conn, r, viewer))
    return handler._send(200, {"items": store.post_views(conn, page), "next_cursor": nxt})
