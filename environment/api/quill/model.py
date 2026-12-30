"""Canonical records for the migration: build expected target rows from legacy rows."""
import hashlib
import json

from . import canon


def digest_of(obj):
    blob = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def iso(dt):
    return canon.fmt_utc(dt)


def build_members(rows):
    """rows: legacy members dicts. Returns {id: record}."""
    rows = sorted(rows, key=lambda r: r["id"])
    used = set()
    for r in rows:
        if canon.canonical_status(r.get("status")) in ("anonymized", "deleted"):
            used.add("former_%d" % r["id"])
    out = {}
    for r in rows:
        status = canon.canonical_status(r.get("status"))
        if status in ("anonymized", "deleted"):
            handle = "former_%d" % r["id"]
            display = "Former member"
            bio = ""
        else:
            base = canon.canonical_handle(r.get("handle")) or ("user_%d" % r["id"])
            if base in used:
                sfx = "_%d" % r["id"]
                cand = base[:30 - len(sfx)] + sfx
                k = 2
                while cand in used:
                    sfx = "_%d_%d" % (r["id"], k)
                    cand = base[:30 - len(sfx)] + sfx
                    k += 1
                base = cand
            used.add(base)
            handle = base
            display = canon.canonical_display_name(r.get("display_name")) or handle
            bio = canon.canonical_bio(r.get("bio"))
        joined = canon.parse_local(r.get("joined_at"), r.get("tz"))
        rec = {"id": r["id"], "handle": handle, "display_name": display, "bio": bio,
               "status": status, "joined_at": iso(joined)}
        rec["digest"] = digest_of([handle, display, bio, status, iso(joined)])
        out[r["id"]] = rec
    return out


def effective_parents(posts):
    """posts: {id: {"parent": raw_parent_or_None, "deleted": bool}}. Returns {id: ep}."""
    rawp = {i: p.get("parent") for i, p in posts.items()}
    broken = set()
    state = {}
    for start in posts:
        if state.get(start):
            continue
        path = []
        index = {}
        cur = start
        while cur is not None and cur in posts and state.get(cur) is None:
            state[cur] = 1
            index[cur] = len(path)
            path.append(cur)
            cur = rawp.get(cur)
        if cur is not None and cur in posts and state.get(cur) == 1:
            cycle = path[index[cur]:]
            broken.add(min(cycle))
        for node in path:
            state[node] = 2
    eff = {i: (None if i in broken else rawp.get(i)) for i in posts}
    ep = {i: None for i in posts}
    for i in posts:
        if posts[i]["deleted"]:
            continue
        chain = []
        cur = i
        res = None
        while True:
            r = eff.get(cur)
            if r is None or r not in posts:
                res = None
                break
            if posts[r]["deleted"]:
                if not posts[cur]["deleted"]:
                    chain.append(cur)
                cur = r
                continue
            res = r
            break
        ep[i] = res
        for c in chain:
            ep[c] = res
    return ep


def post_digest(rec):
    return digest_of({
        "author_id": rec["author_id"], "body": rec["body"],
        "visibility": rec["visibility"], "raw_parent_id": rec["raw_parent_id"],
        "effective_parent_id": rec["effective_parent_id"],
        "created_at": rec["created_at"], "updated_at": rec["updated_at"],
        "deleted_at": rec["deleted_at"], "state": rec["state"],
        "client": rec["client"], "lang": rec["lang"], "crossposts": rec["crossposts"],
        "tags": rec["tags"], "mentions": rec["mentions"], "version": rec["version"],
        "revisions": rec["revisions"],
    })


def build_posts(post_rows, rev_rows, members):
    """Returns {id: record}. members: output of build_members."""
    known_handles = {m["handle"] for m in members.values()
                     if m["status"] in ("active", "suspended")}
    revs_by_post = {}
    for r in rev_rows:
        revs_by_post.setdefault(r["post_id"], []).append(r)
    basic = {}
    for r in post_rows:
        author = members.get(r["author_id"])
        body = canon.canonical_body(r["body"])
        visibility = canon.canonical_visibility(r["visibility"])
        meta = canon.parse_meta(r["meta"])
        created = canon.parse_local(r["created_at"], r["tz"])
        updated = canon.parse_local(r["updated_at"], r["tz"])
        deleted_at = canon.parse_local(r["deleted_at"], r["tz"]) if r.get("deleted_at") else None
        deleted = (deleted_at is not None or author is None
                   or author["status"] == "deleted" or body == "")
        basic[r["id"]] = {
            "id": r["id"], "author_id": r["author_id"], "body": body,
            "visibility": visibility, "raw_parent_id": r.get("parent_id"),
            "created_at": created, "updated_at": updated, "deleted_at": deleted_at,
            "state": "deleted" if deleted else "visible",
            "client": meta["client"], "lang": meta["lang"],
            "crossposts": meta["crossposts"], "version": int(r.get("rev") or 1),
            "explicit_tags": canon.canonical_tags_from_column(r.get("tags")),
            "hashtags": canon.body_hashtags(body),
        }
    graph = {i: {"parent": b["raw_parent_id"], "deleted": b["state"] == "deleted"}
             for i, b in basic.items()}
    ep = effective_parents(graph)
    recs = {}
    for i, b in basic.items():
        body = b["body"]
        tags = []
        mentions = canon.canonical_mentions(body, known_handles)
        for t in b["explicit_tags"] + b["hashtags"]:
            if t not in tags:
                tags.append(t)
            if len(tags) >= 10:
                break
        tags = sorted(tags)
        lrevs = sorted(revs_by_post.get(i, []),
                       key=lambda r: (canon.parse_local(r["created_at"], r["tz"]), r["id"]))
        revs = []
        for r in lrevs:
            revs.append({"number": len(revs) + 1,
                         "body": canon.canonical_body(r["body"]),
                         "created_at": iso(canon.parse_local(r["created_at"], r["tz"])),
                         "origin": "legacy", "legacy_revision_id": r["id"]})
        if not revs or revs[-1]["body"] != body:
            revs.append({"number": len(revs) + 1, "body": body,
                         "created_at": iso(b["updated_at"]),
                         "origin": "derived", "legacy_revision_id": None})
        rec = {
            "id": i, "author_id": b["author_id"], "body": body,
            "visibility": b["visibility"], "raw_parent_id": b["raw_parent_id"],
            "effective_parent_id": ep[i] if b["state"] == "visible" else None,
            "created_at": iso(b["created_at"]), "updated_at": iso(b["updated_at"]),
            "deleted_at": iso(b["deleted_at"]), "state": b["state"],
            "client": b["client"], "lang": b["lang"], "crossposts": b["crossposts"],
            "tags": tags, "mentions": mentions, "version": b["version"],
            "explicit_tags": b["explicit_tags"],
            "revisions": revs, "origin": "legacy",
        }
        rec["digest"] = post_digest(rec)
        recs[i] = rec
    counts = {}
    for i, r in recs.items():
        if r["state"] == "visible" and r["effective_parent_id"] is not None:
            counts[r["effective_parent_id"]] = counts.get(r["effective_parent_id"], 0) + 1
    for i, r in recs.items():
        r["reply_count"] = counts.get(i, 0) if r["state"] == "visible" else 0
    return recs


def expected_likes(rows, member_ids, post_ids):
    """Distinct (post_id, user_id) -> created_at (earliest)."""
    out = {}
    for r in rows:
        p, u = r["post_id"], r["user_id"]
        if p not in post_ids or u not in member_ids:
            continue
        ts = canon.parse_local(r["created_at"], r["tz"])
        key = (p, u)
        if key not in out or (ts is not None and ts < out[key]):
            out[key] = ts
    return out


def expected_follows(rows, member_ids):
    out = {}
    for r in rows:
        a, b = r["follower_id"], r["followee_id"]
        if a not in member_ids or b not in member_ids:
            continue
        ts = canon.parse_local(r["created_at"], r["tz"])
        key = (a, b)
        if key not in out or (ts is not None and ts < out[key]):
            out[key] = ts
    return out
