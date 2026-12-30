"""Pure canonicalisation rules for Quillharbor legacy data (no I/O)."""
import datetime as dt
import re
import unicodedata
from zoneinfo import ZoneInfo

ASCII_LOWER = str.maketrans({chr(c): chr(c + 32) for c in range(ord("A"), ord("Z") + 1)})
TAG_RE = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
LANG_RE = re.compile(r"^[a-z]{2,3}(-[a-z0-9]{2,8})*$")
HASHTAG_RE = re.compile(r"(?<![A-Za-z0-9_#])#([A-Za-z0-9_]+)")
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_@])@([A-Za-z0-9_]+)")
KNOWN_STATUS = ("active", "suspended", "anonymized", "deleted")
INACTIVE_STATUS = ("anonymized", "deleted")
BT = chr(96)
CODE_SPAN_RE = re.compile(BT + r"[^" + BT + r"]*" + BT)
FENCE = BT * 3


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def iso(value):
    if value is None:
        return None
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_zone(name):
    if isinstance(name, str):
        name = name.strip()
        if name:
            try:
                return ZoneInfo(name)
            except Exception:
                pass
    return dt.timezone.utc


def parse_local(text):
    if text is None:
        return None
    if isinstance(text, dt.datetime):
        return text.replace(tzinfo=None)
    text = str(text).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def to_utc(local_text, tz_name):
    """Interpret a local wall-clock string in tz_name.

    fold=0 yields the pre-transition offset for both ambiguous (fall-back) times
    and non-existent (spring-forward gap) times, matching the contract.
    """
    naive = parse_local(local_text)
    if naive is None:
        return None
    zone = get_zone(tz_name)
    aware = naive.replace(tzinfo=zone, fold=0)
    return aware.astimezone(dt.timezone.utc)


# --------------------------------------------------------------------------- #
# Text rules
# --------------------------------------------------------------------------- #

def canon_body(s):
    if not isinstance(s, str):
        s = "" if s is None else str(s)
    s = unicodedata.normalize("NFC", s)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = "\n".join(line.rstrip(" \t") for line in s.split("\n"))
    return s.strip()


def canon_status(s):
    v = ("" if s is None else str(s)).strip().lower()
    return v if v in KNOWN_STATUS else "active"


def canon_handle_candidate(raw):
    c = unicodedata.normalize("NFKC", "" if raw is None else str(raw)).translate(ASCII_LOWER).strip()
    c = "".join(ch for ch in c if ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "_")
    return c[:30]


def canon_display_name(raw):
    s = unicodedata.normalize("NFC", "" if raw is None else str(raw))
    return re.sub(r"\s+", " ", s).strip()


def canon_bio(raw):
    s = unicodedata.normalize("NFKC", "" if raw is None else str(raw))
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return s.strip()


def canon_visibility(raw):
    v = ("" if raw is None else str(raw)).strip().lower()
    if v == "public":
        return "public"
    if v == "followers":
        return "followers"
    if v == "unlisted":
        return "public"
    if v == "private":
        return "private"
    return "private"


def normalize_tag(candidate):
    if not isinstance(candidate, str):
        return None
    c = unicodedata.normalize("NFKC", candidate).lower()
    if c.startswith("#"):
        c = c[1:]
    c = "".join(ch for ch in c if ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "_")
    return c if TAG_RE.match(c) else None


def strip_code(body):
    """Blank out fenced code blocks (triple backticks) and inline code spans."""
    out = []
    in_fence = False
    for line in body.split("\n"):
        if line.strip().startswith(FENCE):
            in_fence = not in_fence
            out.append("")
            continue
        if in_fence:
            out.append("")
            continue
        out.append(CODE_SPAN_RE.sub(" ", line))
    return "\n".join(out)


def hashtag_candidates(body):
    cleaned = strip_code(body)
    found = []
    for m in HASHTAG_RE.finditer(cleaned):
        run = m.group(1)
        if 1 <= len(run) <= 30:
            found.append(run)
    return found


def mention_names(body):
    cleaned = strip_code(body)
    found = []
    for m in MENTION_RE.finditer(cleaned):
        run = m.group(1)
        if 1 <= len(run) <= 30:
            low = run.lower()
            if low not in found:
                found.append(low)
    return found


def explicit_tag_list(raw_list):
    """Normalise a list of explicit tag entries (cap 10, order kept)."""
    result = []
    for cand in raw_list or []:
        t = normalize_tag(cand)
        if t and t not in result:
            result.append(t)
            if len(result) >= 10:
                break
    return result


def union_tags(explicit, body):
    """Union of explicit tag list and hashtags in canonical body, in that order."""
    result = list(explicit or [])
    for cand in hashtag_candidates(body):
        t = normalize_tag(cand)
        if t and t not in result:
            result.append(t)
            if len(result) >= 10:
                break
    return result[:10]


def resolved_mentions(body, active_handles):
    return sorted(n for n in mention_names(body) if n in active_handles)


# --------------------------------------------------------------------------- #
# PHP serialize / unserialize (string lengths count bytes)
# --------------------------------------------------------------------------- #

class PhpParseError(ValueError):
    pass


_FAIL = object()


class _PhpParser:
    def __init__(self, blob):
        if isinstance(blob, str):
            self.buf = blob.encode("utf-8", "surrogatepass")
        else:
            self.buf = bytes(blob)
        self.i = 0
        self.n = len(self.buf)

    def _expect(self, ch):
        if self.buf[self.i:self.i + len(ch)] != ch:
            raise PhpParseError("expected %r" % (ch,))
        self.i += len(ch)

    def _until(self, ch):
        j = self.buf.find(ch, self.i)
        if j < 0:
            raise PhpParseError("missing delimiter")
        out = self.buf[self.i:j]
        self.i = j + len(ch)
        return out

    def parse(self):
        v = self.value()
        if self.i != self.n:
            raise PhpParseError("trailing data")
        return v

    def value(self):
        if self.i + 1 >= self.n:
            raise PhpParseError("eof")
        tag = self.buf[self.i:self.i + 2]
        if tag == b"N;":
            self.i += 2
            return None
        if tag == b"b:":
            self.i += 2
            raw = self._until(b";")
            if raw == b"1":
                return True
            if raw == b"0":
                return False
            raise PhpParseError("bad bool")
        if tag == b"i:":
            self.i += 2
            raw = self._until(b";")
            try:
                return int(raw)
            except ValueError:
                raise PhpParseError("bad int")
        if tag == b"d:":
            self.i += 2
            raw = self._until(b";")
            try:
                return float(raw)
            except ValueError:
                raise PhpParseError("bad float")
        if tag == b"s:":
            self.i += 2
            raw = self._until(b":")
            try:
                length = int(raw)
            except ValueError:
                raise PhpParseError("bad strlen")
            if length < 0 or self.buf[self.i:self.i + 1] != b'"':
                raise PhpParseError("bad string")
            self.i += 1
            if self.i + length > self.n:
                raise PhpParseError("truncated string")
            data = self.buf[self.i:self.i + length]
            self.i += length
            self._expect(b'";')
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError:
                raise PhpParseError("bad utf8")
        if tag == b"a:":
            self.i += 2
            raw = self._until(b":")
            try:
                count = int(raw)
            except ValueError:
                raise PhpParseError("bad count")
            if count < 0 or self.buf[self.i:self.i + 1] != b"{":
                raise PhpParseError("bad array")
            self.i += 1
            out = {}
            for _ in range(count):
                k = self.value()
                if isinstance(k, bool) or not isinstance(k, (int, str)):
                    raise PhpParseError("bad key")
                out[k] = self.value()
            self._expect(b"}")
            return out
        raise PhpParseError("unsupported type")


def php_unserialize(blob):
    try:
        return _PhpParser(blob).parse()
    except PhpParseError:
        return _FAIL


def php_ser_str(value):
    data = value.encode("utf-8")
    return "s:%d:\"%s\";" % (len(data), value)


def php_serialize_meta(client, lang, crossposts):
    out = "a:3:{"
    out += php_ser_str("client") + php_ser_str(client)
    out += php_ser_str("lang") + php_ser_str(lang)
    out += php_ser_str("crossposts") + "a:%d:{" % len(crossposts)
    for idx, item in enumerate(crossposts):
        out += "i:%d;" % idx + php_ser_str(item)
    out += "}}"
    return out


API_META = php_serialize_meta("api", "und", [])


def canon_meta(blob):
    default = {"client": "unknown", "lang": "und", "crossposts": []}
    value = php_unserialize("" if blob is None else blob)
    if value is _FAIL or not isinstance(value, dict):
        return default
    client_raw = value.get("client")
    if isinstance(client_raw, str):
        client = client_raw.strip().lower()
    else:
        client = ""
    if not client:
        client = "unknown"
    client = client[:32]
    lang_raw = value.get("lang")
    if isinstance(lang_raw, str):
        lang = lang_raw.strip().lower()
    else:
        lang = ""
    if not LANG_RE.match(lang):
        lang = "und"
    cross = []
    cp_raw = value.get("crossposts")
    if isinstance(cp_raw, dict):
        for item in cp_raw.values():
            if not isinstance(item, str):
                continue
            t = item.strip()
            if t and t not in cross:
                cross.append(t)
                if len(cross) >= 5:
                    break
    return {"client": client, "lang": lang, "crossposts": cross}


# --------------------------------------------------------------------------- #
# Members
# --------------------------------------------------------------------------- #

def canon_members(rows):
    """Canonicalise member rows (sorted by id) with handle collision resolution."""
    out = []
    taken = set()
    for row in sorted(rows, key=lambda r: int(r["id"])):
        mid = int(row["id"])
        status = canon_status(row.get("status"))
        if status in INACTIVE_STATUS:
            handle = "former_%d" % mid
            display = "Former member"
            bio = ""
        else:
            cand = canon_handle_candidate(row.get("handle") or "")
            if cand == "":
                cand = "user_%d" % mid
            if cand not in taken:
                chosen = cand
            else:
                suffix = "_%d" % mid
                alt = cand[: max(0, 30 - len(suffix))] + suffix
                if alt not in taken:
                    chosen = alt
                else:
                    k = 2
                    while True:
                        suffix = "_%d" % k
                        alt = cand[: max(0, 30 - len(suffix))] + suffix
                        if alt not in taken:
                            chosen = alt
                            break
                        k += 1
            taken.add(chosen)
            handle = chosen
            display = canon_display_name(row.get("display_name")) or chosen
            bio = canon_bio(row.get("bio"))
        out.append({
            "id": mid,
            "handle": handle,
            "display_name": display,
            "bio": bio,
            "status": status,
            "joined_at": to_utc(row.get("joined_at"), row.get("tz")),
            "rev": int(row.get("rev") or 1),
        })
    return out


def canon_revisions(rows, body, updated_at):
    """rows: dicts with id, body, created_at(aware dt). Returns numbered list."""
    ordered = sorted(rows, key=lambda r: (r["created_at"], r["id"]))
    out = []
    for idx, r in enumerate(ordered, start=1):
        out.append({"number": idx, "body": canon_body(r["body"]), "created_at": r["created_at"], "kind": "legacy"})
    if not out or out[-1]["body"] != body:
        out.append({"number": len(out) + 1, "body": body, "created_at": updated_at, "kind": "derived"})
    return out
