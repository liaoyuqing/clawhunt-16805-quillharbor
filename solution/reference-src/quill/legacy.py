"""Writes against the frozen MySQL legacy application (dual mode only)."""
import json

from . import canon
from .db import my_connect


def _meta_for_write():
    return canon.php_serialize({"client": "api", "lang": "und", "crossposts": {}})


def insert_post(author_id, body, visibility, parent_id, explicit_tags, created_s):
    with my_connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO posts (author_id, body, visibility, parent_id, tags, meta, "
            "created_at, tz, updated_at, rev, deleted_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,1,NULL)",
            (author_id, body, visibility, parent_id, ",".join(explicit_tags),
             _meta_for_write(), created_s, "UTC", created_s))
        new_id = cur.lastrowid
        conn.commit()
        return int(new_id)


def edit_post(post_id, body, author_id, now_s):
    with my_connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("SELECT rev FROM posts WHERE id=%s FOR UPDATE", (post_id,))
        row = cur.fetchone()
        rev = int(row["rev"] if row else 1) + 1
        cur.execute("UPDATE posts SET body=%s, updated_at=%s, rev=%s WHERE id=%s",
                    (body, now_s, rev, post_id))
        cur.execute(
            "INSERT INTO post_revisions (post_id, body, edited_by, created_at, tz) "
            "VALUES (%s,%s,%s,%s,%s)", (post_id, body, author_id, now_s, "UTC"))
        rev_id = int(cur.lastrowid)
        conn.commit()
        return rev, rev_id


def delete_post(post_id, now_s):
    with my_connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("SELECT rev FROM posts WHERE id=%s FOR UPDATE", (post_id,))
        row = cur.fetchone()
        rev = int(row["rev"] if row else 1) + 1
        cur.execute("UPDATE posts SET deleted_at=%s, updated_at=%s, rev=%s WHERE id=%s",
                    (now_s, now_s, rev, post_id))
        conn.commit()
        return rev


def insert_like(user_id, post_id, now_s):
    with my_connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO likes (user_id, post_id, created_at, tz) VALUES (%s,%s,%s,%s)",
                    (user_id, post_id, now_s, "UTC"))
        conn.commit()


def delete_like(user_id, post_id):
    with my_connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM likes WHERE user_id=%s AND post_id=%s", (user_id, post_id))
        conn.commit()


def insert_follow(follower_id, followee_id, now_s):
    with my_connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO follows (follower_id, followee_id, created_at, tz) "
                    "VALUES (%s,%s,%s,%s)", (follower_id, followee_id, now_s, "UTC"))
        conn.commit()


def delete_follow(follower_id, followee_id):
    with my_connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM follows WHERE follower_id=%s AND followee_id=%s",
                    (follower_id, followee_id))
        conn.commit()


def next_post_id():
    with my_connect(autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT COALESCE(MAX(id),0)+1 AS nxt FROM posts")
        return int(cur.fetchone()["nxt"])


def php_meta_literal(raw):
    return json.dumps(raw)
