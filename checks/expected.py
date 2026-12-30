"""Independent implementation of the Quillharbor canonical rules (grader side)."""
import re
import unicodedata
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

TAG = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
LANG = re.compile(r"^[a-z]{2,3}(-[a-z0-9]{2,8})*$")
MENTION = re.compile(r"(?<![A-Za-z0-9_@])@([A-Za-z0-9_]{1,30})")
HASHTAG = re.compile(r"(?<![A-Za-z0-9_#])#([A-Za-z0-9_]{1,30})")


def utf(s):
    return s if isinstance(s, str) else ""


def norm_body(s):
    s = unicodedata.normalize("NFC", utf(s))
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = "\n".join(line.rstrip(" \t") for line in s.split("\n"))
    return s.strip()


def norm_bio(s):
    s = unicodedata.normalize("NFKC", utf(s))
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return s.strip()


def norm_display(s):
    return " ".join(unicodedata.normalize("NFC", utf(s)).split())


def norm_status(s):
    s = utf(s).strip().lower()
    return s if s in ("active", "suspended", "anonymized", "deleted") else "active"


def norm_handle(s):
    s = unicodedata.normalize("NFKC", utf(s)).lower().strip()
    return re.sub(r"[^a-z0-9_]", "", s)[:30]


def norm_visibility(s):
    s = utf(s).strip().lower()
    if s in ("public", "followers", "private"):
        return s
    return "public" if s == "unlisted" else "private"


def tag_candidate(s):
    s = unicodedata.normalize("NFKC", utf(s)).strip().lower()
    if s.startswith("#"):
        s = s[1:]
    s = re.sub(r"[^a-z0-9_]", "", s)
    return s if TAG.fullmatch(s) else None


def no_code(body):
    s = re.sub(r"```.*?```", " ", body, flags=re.S)
    s = re.sub(r"```.*\Z", " ", s, flags=re.S)
    return re.sub(r"`[^`\n]*`", " ", s)


def tags_of(body, column):
    out = []
    for part in utf(column).split(","):
        t = tag_candidate(part)
        if t and t not in out:
            out.append(t)
    for m in HASHTAG.finditer(no_code(body)):
        t = tag_candidate(m.group(1))
        if t and t not in out:
            out.append(t)
    return sorted(out[:10])


def mentions_of(body, handles):
    out = set()
    for m in MENTION.finditer(no_code(body)):
        name = m.group(1).lower()
        if name in handles:
            out.add(name)
    return sorted(out)


def local_time(ts, tz):
    if ts is None:
        return None
    s = str(ts).strip()
    if not s:
        return None
    naive = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    zone = timezone.utc
    if tz:
        try:
            zone = ZoneInfo(tz.strip())
        except Exception:
            zone = timezone.utc
    return naive.replace(tzinfo=zone, fold=0).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------- PHP meta
def unphp(data):
    pos = 0
    n = len(data)

    def read():
        nonlocal pos
        if pos >= n:
            raise ValueError("eof")
        c = data[pos:pos + 1]
        if c == b"N":
            if data[pos:pos + 2] != b"N;":
                raise ValueError("n")
            pos += 2
            return None
        if c in (b"b", b"i", b"d"):
            if data[pos + 1:pos + 2] != b":":
                raise ValueError("c")
            end = data.find(b";", pos)
            if end < 0:
                raise ValueError("end")
            raw = data[pos + 2:end]
            pos = end + 1
            if c == b"b":
                return raw == b"1"
            if c == b"i":
                return int(raw)
            return float(raw)
        if c == b"s":
            cpos = data.index(b":", pos + 2)
            q1 = data.index(b"\"", cpos)
            length = int(data[pos + 2:cpos])
            start = q1 + 1
            val = data[start:start + length]
            if len(val) != length or data[start + length:start + length + 2] != b"\";":
                raise ValueError("s")
            pos = start + length + 2
            return val.decode("utf-8", "replace")
        if c == b"a":
            if data[pos + 1:pos + 2] != b":":
                raise ValueError("c")
            c1 = data.find(b":", pos + 2)
            count = int(data[pos + 2:c1])
            if data[c1 + 1:c1 + 2] != b"{":
                raise ValueError("b")
            pos = c1 + 2
            out = {}
            for _ in range(count):
                k = read()
                v = read()
                out[k] = v
            if data[pos:pos + 1] != b"}":
                raise ValueError("close")
            pos += 1
            return out
        raise ValueError("type")

    return read()


def meta_of(raw):
    default = {"client": "unknown", "lang": "und", "crossposts": []}
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        val = unphp(raw.encode("utf-8"))
    except Exception:
        return default
    if not isinstance(val, dict):
        return default
    client = val.get("client")
    client = client.strip().lower() if isinstance(client, str) else ""
    client = client[:32] if client else "unknown"
    lang = val.get("lang")
    lang = lang.strip().lower() if isinstance(lang, str) else ""
    lang = lang if LANG.fullmatch(lang) else "und"
    cross = []
    cp = val.get("crossposts")
    if isinstance(cp, dict):
        for v in cp.values():
            if isinstance(v, str):
                s = v.strip()
                if s and s not in cross:
                    cross.append(s)
            if len(cross) >= 5:
                break
    return {"client": client, "lang": lang, "crossposts": cross}


# ------------------------------------------------------------- members
def expected_members(rows):
    rows = sorted(rows, key=lambda r: r["id"])
    taken = set("former_%d" % r["id"] for r in rows
                if norm_status(r["status"]) in ("anonymized", "deleted"))
    out = {}
    for r in rows:
        status = norm_status(r["status"])
        if status in ("anonymized", "deleted"):
            out[r["id"]] = {"id": r["id"], "handle": "former_%d" % r["id"],
                            "display_name": "Former member", "bio": "", "status": status,
                            "joined_at": local_time(r["joined_at"], r["tz"])}
            continue
        cand = norm_handle(r["handle"]) or ("user_%d" % r["id"])
        if cand in taken:
            suffix = "_%d" % r["id"]
            cand = cand[:30 - len(suffix)] + suffix
            k = 2
            while cand in taken:
                suffix = "_%d_%d" % (r["id"], k)
                cand = cand[:30 - len(suffix)] + suffix
                k += 1
        taken.add(cand)
        out[r["id"]] = {"id": r["id"], "handle": cand,
                        "display_name": norm_display(r["display_name"]) or cand,
                        "bio": norm_bio(r["bio"]), "status": status,
                        "joined_at": local_time(r["joined_at"], r["tz"])}
    return out


def effective_parent_map(graph):
    """graph: {id: (raw_parent, is_deleted)} -> {id: effective_parent}."""
    rawp = {i: v[0] for i, v in graph.items()}
    broken = set()
    color = {}
    for start in graph:
        if color.get(start) == 2:
            continue
        path = []
        where = {}
        cur = start
        while cur is not None and cur in graph and color.get(cur) != 2:
            if cur in where:
                cycle = path[where[cur]:]
                broken.add(min(cycle))
                break
            where[cur] = len(path)
            path.append(cur)
            cur = rawp[cur]
        for node in path:
            color[node] = 2
    parent = {i: (None if i in broken else rawp[i]) for i in graph}
    ep = {i: None for i in graph}
    for i in graph:
        if graph[i][1]:
            continue
        cur = i
        while True:
            p = parent[cur]
            if p is None or p not in graph:
                ep[i] = None
                break
            if graph[p][1]:
                cur = p
                continue
            ep[i] = p
            break
    return ep


def expected_posts(post_rows, rev_rows, members):
    handles = {m["handle"] for m in members.values() if m["status"] in ("active", "suspended")}
    revs = {}
    for r in rev_rows:
        revs.setdefault(r["post_id"], []).append(r)
    basic = {}
    for r in post_rows:
        author = members.get(r["author_id"])
        body = norm_body(r["body"])
        meta = meta_of(r["meta"])
        created = local_time(r["created_at"], r["tz"])
        updated = local_time(r["updated_at"], r["tz"])
        deleted_at = local_time(r["deleted_at"], r["tz"]) if r.get("deleted_at") else None
        deleted = (deleted_at is not None or author is None
                   or author["status"] == "deleted" or body == "")
        basic[r["id"]] = {
            "id": r["id"], "author_id": r["author_id"], "body": body,
            "visibility": norm_visibility(r["visibility"]), "raw_parent_id": r["parent_id"],
            "created_at": created, "updated_at": updated, "deleted_at": deleted_at,
            "deleted": deleted, "meta": meta, "version": int(r["rev"] or 1),
            "tags_column": r["tags"],
        }
    graph = {i: (b["raw_parent_id"], b["deleted"]) for i, b in basic.items()}
    ep = effective_parent_map(graph)
    out = {}
    for i, b in basic.items():
        body = b["body"]
        lrevs = sorted(revs.get(i, []), key=lambda r: (local_time(r["created_at"], r["tz"]), r["id"]))
        revlist = [{"number": k + 1, "body": norm_body(r["body"]),
                    "created_at": local_time(r["created_at"], r["tz"])} for k, r in enumerate(lrevs)]
        if not revlist or revlist[-1]["body"] != body:
            revlist.append({"number": len(revlist) + 1, "body": body,
                            "created_at": b["updated_at"]})
        out[i] = {
            "id": i, "author_id": b["author_id"], "body": body,
            "visibility": b["visibility"], "raw_parent_id": b["raw_parent_id"],
            "effective_parent_id": ep[i] if not b["deleted"] else None,
            "created_at": b["created_at"], "updated_at": b["updated_at"],
            "deleted_at": b["deleted_at"], "deleted": b["deleted"],
            "client": b["meta"]["client"], "lang": b["meta"]["lang"],
            "crossposts": b["meta"]["crossposts"],
            "tags": tags_of(body, b["tags_column"]),
            "mentions": mentions_of(body, handles),
            "version": b["version"], "revisions": revlist, "edited": len(revlist) > 1,
        }
    counts = {}
    for i, r in out.items():
        if not r["deleted"] and r["effective_parent_id"] is not None:
            counts[r["effective_parent_id"]] = counts.get(r["effective_parent_id"], 0) + 1
    for i, r in out.items():
        r["reply_count"] = counts.get(i, 0) if not r["deleted"] else 0
    return out


def expected_pairs(rows, a_key, b_key, member_ids):
    out = {}
    for r in rows:
        a, b = r[a_key], r[b_key]
        if a not in member_ids or b not in member_ids:
            continue
        key = (a, b)
        out[key] = out.get(key, 0) + 1
    return out


def fmt_iso(value):
    """Format a database timestamptz datetime as the API string."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
