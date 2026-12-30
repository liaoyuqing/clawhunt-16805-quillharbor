"""Reconcile: compare the target with the canonical image of the legacy database."""
import json

from . import backfill, canon
from .db import pg_connect
from .errors import ApiError
from .model import build_members, build_posts, effective_parents, expected_follows, expected_likes

CAP = 50


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


def _now_iso(value):
    return canon.fmt_utc(value)


def run():
    conn = pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT mode FROM migration_state WHERE id=1")
            mode = cur.fetchone()["mode"]
        if mode == "rollback":
            raise ApiError(409, "rolled_back")
        data = backfill.snapshot()
        member_recs = build_members(data["members"])
        post_recs = build_posts(data["posts"], data["post_revisions"], member_recs)
        member_ids = set(member_recs)
        post_ids = set(post_recs)
        like_recs = expected_likes(data["likes"], member_ids, post_ids)
        follow_recs = expected_follows(data["follows"], member_ids)
        mismatches = []
        checked = {"members": 0, "posts": 0, "likes": 0, "follows": 0}

        def add(entity, key, field):
            if len(mismatches) < CAP:
                mismatches.append({"entity": entity, "key": key, "field": field})

        with conn.cursor() as cur:
            t_members, t_posts, t_revs, t_likes, t_follows = backfill.load_target(cur)

            for mid in sorted(member_recs):
                rec = member_recs[mid]
                checked["members"] += 1
                row = t_members.get(mid)
                if row is None:
                    add("member", str(mid), "missing")
                    continue
                fields = [("handle", row["handle"], rec["handle"]),
                          ("display_name", row["display_name"], rec["display_name"]),
                          ("bio", row["bio"], rec["bio"]),
                          ("status", row["status"], rec["status"]),
                          ("joined_at", _now_iso(row["joined_at"]), rec["joined_at"])]
                for name, left, right in fields:
                    if left != right:
                        add("member", str(mid), name)
                        break
            for pid in sorted(post_recs):
                rec = post_recs[pid]
                checked["posts"] += 1
                row = t_posts.get(pid)
                if row is None:
                    add("post", str(pid), "missing")
                    continue
                fields = [("author_id", row["author_id"], rec["author_id"]),
                          ("body", row["body"], rec["body"]),
                          ("visibility", row["visibility"], rec["visibility"]),
                          ("raw_parent_id", row["raw_parent_id"], rec["raw_parent_id"]),
                          ("effective_parent_id", row["effective_parent_id"],
                           rec["effective_parent_id"]),
                          ("created_at", _now_iso(row["created_at"]), rec["created_at"]),
                          ("updated_at", _now_iso(row["updated_at"]), rec["updated_at"]),
                          ("deleted_at", _now_iso(row["deleted_at"]), rec["deleted_at"]),
                          ("state", row["state"], rec["state"]),
                          ("client", row["client"], rec["client"]),
                          ("lang", row["lang"], rec["lang"]),
                          ("crossposts", _j(row["crossposts"]), rec["crossposts"]),
                          ("tags", _j(row["tags"]), rec["tags"]),
                          ("mentions", _j(row["mentions"]), rec["mentions"]),
                          ("version", int(row["version"]), rec["version"])]
                bad = None
                for name, left, right in fields:
                    if left != right:
                        bad = name
                        break
                if bad is None:
                    stored = [backfill._row_rev_tuple(r) for r in t_revs.get(pid, [])]
                    wanted = [backfill._rev_tuple(r) for r in rec["revisions"]]
                    if stored != wanted:
                        bad = "revisions"
                if bad is not None:
                    add("post", str(pid), bad)
            for key in sorted(like_recs):
                checked["likes"] += 1
                row = t_likes.get(key)
                if row is None:
                    add("like", "%d:%d" % (key[1], key[0]), "missing")
                elif _now_iso(row["created_at"]) != canon.fmt_utc(like_recs[key]):
                    add("like", "%d:%d" % (key[1], key[0]), "created_at")
            for key, row in sorted(t_likes.items()):
                if row["origin"] == "legacy" and key not in like_recs:
                    add("like", "%d:%d" % (key[1], key[0]), "unexpected")
            for key in sorted(follow_recs):
                checked["follows"] += 1
                row = t_follows.get(key)
                if row is None:
                    add("follow", "%d:%d" % key, "missing")
                elif _now_iso(row["created_at"]) != canon.fmt_utc(follow_recs[key]):
                    add("follow", "%d:%d" % key, "created_at")
            for key, row in sorted(t_follows.items()):
                if row["origin"] == "legacy" and key not in follow_recs:
                    add("follow", "%d:%d" % key, "unexpected")

            ok = not mismatches
            cur.execute("UPDATE migration_state SET reconcile_ok=%s WHERE id=1", (ok,))
        conn.commit()
        return {"ok": ok, "checked": checked, "mismatches": mismatches}
    finally:
        conn.close()
