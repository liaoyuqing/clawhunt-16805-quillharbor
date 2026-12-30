"""Canonicalisation rules shared by the API and the migration tooling."""
import re
import unicodedata
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

TAG_RE = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
LANG_RE = re.compile(r"^[a-z]{2,3}(-[a-z0-9]{2,8})*$")
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_@])@([A-Za-z0-9_]{1,30})")
HASHTAG_RE = re.compile(r"(?<![A-Za-z0-9_#])#([A-Za-z0-9_]{1,30})")
FENCE_RE = re.compile(r"```.*?```", re.S)
FENCE_OPEN_RE = re.compile(r"```.*\Z", re.S)
INLINE_RE = re.compile(r"`[^`\n]*`")

def nfc(s):
    return unicodedata.normalize("NFC", s if isinstance(s, str) else "")

def normalize_text(s):
    s = unicodedata.normalize("NFKC", s if isinstance(s, str) else "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return s

def canonical_body(raw):
    s = nfc(raw)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = "\n".join(line.rstrip(" \t") for line in s.split("\n"))
    return s.strip()

def canonical_bio(raw):
    s = normalize_text(raw)
    return s.strip()

def canonical_display_name(raw):
    s = " ".join(nfc(raw).split())
    return s

def canonical_handle(raw):
    s = unicodedata.normalize("NFKC", raw if isinstance(raw, str) else "")
    s = s.lower().strip()
    s = re.sub(r"[^a-z0-9_]", "", s)
    return s[:30]

def canonical_status(raw):
    s = (raw if isinstance(raw, str) else "").strip().lower()
    return s if s in ("active", "suspended", "anonymized", "deleted") else "active"

def canonical_visibility(raw):
    s = (raw if isinstance(raw, str) else "").strip().lower()
    if s in ("public", "followers", "private"):
        return s
    if s == "unlisted":
        return "public"
    return "private"

def canonical_tag_candidate(raw):
    s = unicodedata.normalize("NFKC", raw if isinstance(raw, str) else "")
    s = s.strip().lower()
    if s.startswith("#"):
        s = s[1:]
    s = re.sub(r"[^a-z0-9_]", "", s)
    return s if TAG_RE.fullmatch(s) else None

def canonical_tags_from_column(raw):
    out = []
    for part in (raw or "").split(","):
        t = canonical_tag_candidate(part)
        if t and t not in out:
            out.append(t)
    return out

def strip_code(body):
    s = FENCE_RE.sub(" ", body)
    s = FENCE_OPEN_RE.sub(" ", s)
    s = INLINE_RE.sub(" ", s)
    return s

def body_hashtags(body):
    out = []
    for m in HASHTAG_RE.finditer(strip_code(body)):
        t = canonical_tag_candidate(m.group(1))
        if t and t not in out:
            out.append(t)
    return out

def canonical_tags(explicit_tags, body):
    out = []
    for t in list(explicit_tags or []) + body_hashtags(body):
        if t and t not in out:
            out.append(t)
        if len(out) >= 10:
            break
    return sorted(out)

def canonical_mentions(body, known_handles):
    out = set()
    for m in MENTION_RE.finditer(strip_code(body)):
        name = m.group(1).lower()
        if name in known_handles:
            out.add(name)
    return sorted(out)

def canonical_explicit_tags(items):
    out = []
    for raw in items or []:
        t = canonical_tag_candidate(raw if isinstance(raw, str) else "")
        if t and t not in out:
            out.append(t)
        if len(out) >= 10:
            break
    return out

# ---------------------------------------------------------------- PHP meta

def _php_unserialize(data):
    pos = 0
    size = len(data)

    def parse():
        nonlocal pos
        if pos >= size:
            raise ValueError("eof")
        t = data[pos:pos + 1]
        if t == b"N":
            if data[pos:pos + 2] != b"N;":
                raise ValueError("null")
            pos += 2
            return None
        if t in (b"b", b"i", b"d"):
            if data[pos + 1:pos + 2] != b":":
                raise ValueError("colon")
            end = data.index(b";", pos)
            raw = data[pos + 2:end]
            if not raw:
                raise ValueError("scalar")
            pos = end + 1
            if t == b"b":
                if raw not in (b"0", b"1"):
                    raise ValueError("bool")
                return raw == b"1"
            if t == b"i":
                return int(raw)
            return float(raw)
        if t == b"s":
            cpos = data.index(b":", pos + 2)
            q1 = data.index(b"\"", cpos)
            length = int(data[pos + 2:cpos])
            if length < 0:
                raise ValueError("len")
            start = q1 + 1
            val = data[start:start + length]
            if len(val) != length:
                raise ValueError("short")
            if data[start + length:start + length + 2] != b"\";":
                raise ValueError("end")
            pos = start + length + 2
            return val.decode("utf-8", "replace")
        if t == b"a":
            if data[pos + 1:pos + 2] != b":":
                raise ValueError("colon")
            c1 = data.index(b":", pos + 2)
            count = int(data[pos + 2:c1])
            if count < 0 or count > 200:
                raise ValueError("count")
            if data[c1 + 1:c1 + 2] != b"{":
                raise ValueError("brace")
            pos = c1 + 2
            out = {}
            for _ in range(count):
                key = parse()
                val = parse()
                if not isinstance(key, (str, int)):
                    raise ValueError("key")
                out[key] = val
            if data[pos:pos + 1] != b"}":
                raise ValueError("close")
            pos += 1
            return out
        raise ValueError("type")

    val = parse()
    return val

def canonical_client(raw):
    if not isinstance(raw, str):
        return "unknown"
    s = raw.strip().lower()
    if not s:
        return "unknown"
    return s[:32]

def canonical_lang(raw):
    if not isinstance(raw, str):
        return "und"
    s = raw.strip().lower()
    return s if LANG_RE.fullmatch(s) else "und"

def canonical_crossposts(raw):
    if not isinstance(raw, dict):
        return []
    out = []
    for v in raw.values():
        if not isinstance(v, str):
            continue
        s = v.strip()
        if s and s not in out:
            out.append(s)
        if len(out) >= 5:
            break
    return out

def parse_meta(raw):
    default = {"client": "unknown", "lang": "und", "crossposts": []}
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        val = _php_unserialize(raw.encode("utf-8"))
    except Exception:
        return default
    if not isinstance(val, dict):
        return default
    return {
        "client": canonical_client(val.get("client")),
        "lang": canonical_lang(val.get("lang")),
        "crossposts": canonical_crossposts(val.get("crossposts")),
    }

def php_serialize(value):
    """Minimal PHP serialize() for the shapes the target writes (dict/list/str/int/bool)."""
    if value is None:
        return "N;"
    if isinstance(value, bool):
        return "b:%d;" % (1 if value else 0)
    if isinstance(value, int):
        return "i:%d;" % value
    if isinstance(value, str):
        b = value.encode("utf-8")
        return "s:%d:\"%s\";" % (len(b), value)
    if isinstance(value, (list, tuple)):
        items = list(value)
        body = "".join(php_serialize(i) + php_serialize(v) for i, v in enumerate(items))
        return "a:%d:{%s}" % (len(items), body)
    if isinstance(value, dict):
        body = ""
        for k, v in value.items():
            body += php_serialize(k) + php_serialize(v)
        return "a:%d:{%s}" % (len(value), body)
    return "N;"

# ---------------------------------------------------------------- time

def parse_local(ts, tz):
    """Legacy wall-clock string in an IANA zone -> aware UTC datetime (fold=0)."""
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
    return naive.replace(tzinfo=zone, fold=0).astimezone(timezone.utc)

def fmt_utc(dt):
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0)

def now_local_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
