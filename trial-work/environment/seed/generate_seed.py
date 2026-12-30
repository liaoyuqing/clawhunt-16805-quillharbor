#!/usr/bin/env python3
"""Deterministic generator for environment/seed/legacy.sql.

Quillharbor legacy seed (fictional microblogging community). Everything in it is
synthetic: handles, display names and posts are invented, and every e-mail uses
the reserved ``quillharbor.invalid`` domain.

Usage (from any directory; paths are derived from this file's location):

    python environment/seed/generate_seed.py            # writes legacy.sql + edge_cases.json
    python environment/seed/generate_seed.py --check    # verify the files on disk match

Properties the task relies on:

* Python 3.11+, stdlib only, no network, no locale dependence;
* seeded with ``random.Random(16805)`` and iterated in explicit order, so two
  runs are byte-identical (UTF-8, LF, no BOM);
* every SQL statement is on exactly ONE physical line. String literals are
  escaped for MySQL (backslash, single quote, LF, CR, tab) so a raw newline can
  never appear inside a literal;
* the CREATE TABLE statements are taken verbatim from environment/legacy/schema.sql
  and the generator refuses to run if that file has a different number of tables;
* deliberate edge cases are indexed by id in edge_cases.json.

Dataset (seed 16805):
    members         600   (500 active, 30 suspended, 35 anonymized, 35 deleted)
    posts           2958 ids 1..2958 plus 42 graph-edge posts ids 5001..5042 = 3000
    post_revisions  1500 rows over 450 posts (1..4 rows each)
    likes           6000 rows, 5450 distinct (user, post) pairs (500 pairs duplicated)
    follows         3000 rows, 2700 distinct pairs (300 pairs duplicated), no self-follows
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import random
import sys
import unicodedata
from pathlib import Path

SEED_DIR = Path(__file__).resolve().parent
LEGACY_DIR = SEED_DIR.parent / "legacy"
OUT_SQL = SEED_DIR / "legacy.sql"
OUT_EDGE = SEED_DIR / "edge_cases.json"

RNG = random.Random(16805)

N_MEMBERS = 600
N_POSTS = 3000
N_REVISIONS = 1500
N_LIKES = 6000
N_FOLLOWS = 3000
N_REVISION_POSTS = 450
BASE_POSTS = 2958  # normal posts 1..2958 plus the 42 graph-edge posts 5001..5042
N_DANGLING_PARENTS = 40

# Literal handles that a random member must never draw: they are exactly the
# canonical handles the deliberate special members (ids 1..64) resolve to.
RESERVED_RANDOM_HANDLES = {
    "wren_quill", "wren_quill_2", "wren_quill_3", "wren_quill_24", "wren_quill_38",
    "mira_sol", "mira_sol_5", "mira_sol_28", "taro_field", "quill_quill",
}

DOMAIN = "quillharbor.invalid"

# --------------------------------------------------------------------------- #
# DDL - must stay identical to the CREATE TABLE block of schema.sql             #
# --------------------------------------------------------------------------- #

TABLES = [
    "members",
    "posts",
    "post_revisions",
    "likes",
    "follows",
]


def schema_ddl() -> list[str]:
    """The CREATE TABLE statements exactly as found in environment/legacy/schema.sql."""
    text = (LEGACY_DIR / "schema.sql").read_text(encoding="utf-8")
    statements: list[str] = []
    current: list[str] = []
    for raw_line in text.splitlines():
        if not current and not raw_line.startswith("CREATE TABLE"):
            continue
        current.append(raw_line)
        if raw_line.rstrip().endswith(";"):
            statements.append("\n".join(current))
            current = []
    if current:
        raise SystemExit("schema.sql: unterminated CREATE TABLE statement")
    if len(statements) != len(TABLES):
        raise SystemExit(f"schema.sql: expected {len(TABLES)} tables")
    return statements


def sql_text(value: str) -> str:
    """Quote a Python string as a single-quoted MySQL literal that never contains a raw newline."""
    out = (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return "'" + out + "'"


def sql_value(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, int):
        return str(value)
    return sql_text(str(value))


def insert_line(table: str, columns: list[str], rows: list[list]) -> str:
    """One INSERT ... VALUES statement per table, entirely on one physical line."""
    values = ",".join("(" + ",".join(sql_value(v) for v in row) + ")" for row in rows)
    return "INSERT INTO " + table + " (" + ",".join(columns) + ") VALUES " + values + ";"


# --------------------------------------------------------------------------- #
# Deterministic helpers                                                         #
# --------------------------------------------------------------------------- #

ZONES = [
    "UTC",
    "America/Los_Angeles",
    "America/New_York",
    "Europe/Berlin",
    "Asia/Kolkata",
    "Asia/Kathmandu",
    "Asia/Shanghai",
    "Australia/Lord_Howe",
    "",
    "Mars/Olympus",
]
ZONE_WEIGHTS = [22, 14, 12, 12, 8, 6, 12, 5, 6, 3]

FMT = "%Y-%m-%d %H:%M:%S"
EPOCH = dt.datetime(2019, 1, 1)
SPAN_SECONDS = int((dt.datetime(2025, 12, 31) - EPOCH).total_seconds())


def pick_zone() -> str:
    return RNG.choices(ZONES, weights=ZONE_WEIGHTS, k=1)[0]


def random_naive() -> dt.datetime:
    return (EPOCH + dt.timedelta(seconds=RNG.randrange(0, SPAN_SECONDS))).replace(microsecond=0)


def fmt(ts: dt.datetime) -> str:
    return ts.strftime(FMT)


def parse_naive(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, FMT)


def add_minutes(ts: dt.datetime, low: int, high: int) -> dt.datetime:
    return ts + dt.timedelta(minutes=RNG.randint(low, high))


# --------------------------------------------------------------------------- #
# Vocabulary: fictional members and craft-writing posts                         #
# --------------------------------------------------------------------------- #

FIRST = [
    "wren", "mira", "taro", "elsa", "niko", "june", "kavi", "rin", "otto", "sable",
    "lumi", "asen", "poppy", "quill", "ferdi", "moss", "zed", "hana", "orson", "tilde",
    "cass", "dov", "ines", "kito", "lark", "marlow", "nells", "opal", "pim", "quen",
    "rive", "soren", "tess", "umbra", "vale", "willa", "xan", "yara", "zev", "bram",
    "cleta", "dune", "ember", "fenn", "gala", "hale", "iris", "jomo", "keel", "loam",
]

LAST = [
    "quill", "sol", "field", "then", "lane", "auric", "barrows", "corvid", "dovetail", "ember",
    "ferro", "glass", "hollow", "inlet", "jute", "kestrel", "loom", "marlow", "north", "oriole",
    "plume", "quartz", "reed", "stitch", "thread", "umber", "vellum", "wick", "yarn", "zinc",
    "ash", "birch", "cobalt", "dye", "elm", "fig", "gild", "hemp", "ink", "juniper",
    "kiln", "linen", "marigold", "nettle", "oat", "parch", "quarrel", "resin", "sage", "tallow",
]

WRITING_TAGS = [
    "writing", "craft", "fiction", "poetry", "essay", "drafting", "revision", "notebooks",
    "letters", "memoir", "zines", "worldbuilding", "plotting", "dialogue", "meter",
    "stationery", "fountainpen", "inkwell", "bookbinding", "papercraft", "embroider",
    "knitting", "pottery", "letterpress", "sketchbook", "calligraphy", "watercolor",
    "quilling", "linocut", "bookclub",
]

MENTION_POOL = [
    "wren_quill", "mira_sol", "taro_field", "june_then", "kavi_lane", "rin_auric", "otto_barrows",
    "sable_corvid", "poppy_loom", "moss_kestrel", "zed_north", "hana_oriole", "quill_reed",
    "ember_ash", "lark_wick", "opal_yarn", "xan_gild", "iris_ink", "loam_hemp", "tess_jute",
]

CLIENTS = ["iphone", "android", "web", "desktop"]
LANGS = ["en", "es", "ja", "pt-BR"]
CROSSPOSTS = ["Birdnest", "Facetome", "Chirpy", "Postly"]

BODY_OPENERS = [
    "Spent the morning redrafting chapter three",
    "A quiet idea about notebooks and margins",
    "Trying a new fountain pen nib today",
    "The zine layout finally works",
    "Rebuilt the letterpress proof",
    "Three drafts into this essay",
    "Drying the watercolor wash",
    "Blocked out the plot on index cards",
    "Reading old letters in the archive",
    "Testing a stitched binding",
    "Cutting linocut proofs until midnight",
    "Metre check: the second line is short",
    "Fixing the dialogue rhythm in scene two",
    "Gathered the poetry submission list",
    "The kiln came out clean",
]

BODY_MIDDLES = [
    "and it finally holds together",
    "though the ending still wobbles",
    "with a margin note to trim later",
    "while the radio sang about roads",
    "after two cups of tea",
    "before the rain started",
    "with a pencil that keeps breaking",
    "and the editor said maybe",
    "just in time for the deadline",
    "which is more than I expected",
]

BODY_CLOSERS = [
    "Notes welcome.",
    "Slowly getting there.",
    "Tell me your process.",
    "Back to the page tomorrow.",
    "Feeling good about this one.",
    "More next week.",
    "Reading suggestions appreciated.",
    "Still deciding on the cover.",
    "Wish me luck with the revisions.",
    "That is the whole update.",
]

BIO_PIECES = [
    "Fiction and embroidery.",
    "Short essays about small crafts.",
    "Letterpress by night.",
    "Poems, mostly about rivers.",
    "Notebook hoarder.",
    "Zine maker since forever.",
    "Ink and patience.",
    "Craft writing, slow posting.",
    "Bookbinder learning to plumb.",
    "Marginalia enthusiast.",
    "Watercolour washes and one long novel.",
    "I write about making things.",
]

DISPLAY_WORDS = [
    "Wren Quill", "Mira Sol", "Taro Field", "June Then", "Kavi Lane", "Rin Auric", "Otto Barrows",
    "Sable Corvid", "Poppy Loom", "Moss Kestrel", "Zed North", "Hana Oriole", "Quill Reed",
    "Ember Ash", "Lark Wick", "Opal Yarn", "Xan Gild", "Iris Ink", "Loam Hemp", "Tess Jute",
    "Niko Glass", "Elsa Ferro", "Asen Plum", "Olive Kiln", "Bram Sedges", "Cleta Reed", "Feran Yew",
]

STATUS_WEIGHTS = [("active", 1300), ("suspended", 60), ("anonymized", 70), ("deleted", 70)]


def php_ser_str(value: str) -> str:
    """PHP serialize() string fragment. PHP counts BYTES, not characters."""
    return 's:' + str(len(value.encode('utf-8'))) + ':"' + value + '";'


def php_serialize(obj) -> str:
    """Minimal PHP serialize() for dict / list / str / int / None."""
    if isinstance(obj, dict):
        out = 'a:' + str(len(obj)) + ':{'
        for key, value in obj.items():
            out += php_ser_str(str(key)) + php_serialize(value)
        return out + '}'
    if isinstance(obj, (list, tuple)):
        out = 'a:' + str(len(obj)) + ':{'
        for index, value in enumerate(obj):
            out += 'i:' + str(index) + ';' + php_serialize(value)
        return out + '}'
    if isinstance(obj, bool):
        return 'b:' + ('1' if obj else '0') + ';'
    if isinstance(obj, int):
        return 'i:' + str(obj) + ';'
    if obj is None:
        return 'N;'
    return php_ser_str(str(obj))


def meta_blob(client: str, lang: str, crossposts: list) -> str:
    return php_serialize({"client": client, "lang": lang, "crossposts": list(crossposts)})


# --------------------------------------------------------------------------- #
# Members                                                                       #
# --------------------------------------------------------------------------- #

ASCII_LOWER = {c: c + 32 for c in range(ord('A'), ord('Z') + 1)}

TARGET_STATUS_COUNTS = {"active": 500, "suspended": 30, "anonymized": 35, "deleted": 35}
INACTIVE_STATUSES = ("anonymized", "deleted")

DISPLAY_WORDS_LOWER = [w.lower() for w in DISPLAY_WORDS]
BIO_CYCLE = BIO_PIECES


def special_member_defs() -> dict:
    S: dict = {}

    def add(mid, handle, status="active", **kw):
        S[mid] = dict(handle=handle, status=status, **kw)

    # --- handle normalisation / collision family --------------------------
    add(1, "Wren_Quill")
    add(2, " Wren_Quill ")
    add(3, "wren_quill")
    add(4, "MIRA-SOL")
    add(5, "mira_sol")
    add(6, "caf\u00e9_writer")
    add(7, "  Spaced_Handle  ")
    add(8, "Padded_Handle ")
    add(9, "this_handle_is_really_long_and_gets_truncated_at_thirty_characters"[:64])
    add(10, "")
    add(11, "!!!")
    add(12, "   ")
    add(13, "user_10")
    add(14, "MIRA-SOL", "anonymized")
    add(15, "wren_quill", "deleted")
    add(16, "former_20")
    add(17, "user_10_13")
    add(18, "TARO_FIELD")
    add(19, "quill_20")
    add(20, " quill ")
    add(21, "", "suspended")
    add(22, "THIS_HANDLE_IS_REALLY_LONG_AND_GETS_TRUNCATED_AT_THIRTY_CHARACTERS_EXTRA"[:64])
    add(23, "\ufb01ne_press")
    add(24, "\uff37\uff32\uff25\uff2e\uff3f\uff31\uff35\uff29\uff2c\uff2c")
    add(25, "Writer@Home!")
    add(26, "tab\thandle")
    add(27, "\u00c9crit_Noir")
    add(28, "Mira-Sol", "suspended")
    add(29, "mira_sol", "deleted")
    add(30, "wren_quill", "anonymized")

    # --- local wall-clock times inside DST gaps / repeated hours -----------
    add(31, "dst_gap_la", joined_at="2024-03-10 02:30:00", tz="America/Los_Angeles")
    add(32, "dst_gap_berlin", joined_at="2024-03-31 02:30:00", tz="Europe/Berlin")
    add(33, "dst_gap_lordhowe", joined_at="2024-10-06 02:15:00", tz="Australia/Lord_Howe")
    add(34, "dst_ambig_la", joined_at="2024-11-03 01:30:00", tz="America/Los_Angeles")
    add(35, "dst_ambig_berlin", joined_at="2024-10-27 02:30:00", tz="Europe/Berlin")
    add(36, "dst_ambig_lordhowe", joined_at="2024-04-07 01:45:00", tz="Australia/Lord_Howe")

    # --- empty and unknown zones -------------------------------------------
    add(37, "empty_tz_member", tz="")
    add(38, "\uff37\uff52\uff45\uff4e\uff3f\uff31\uff55\uff49\uff4c\uff4c", tz="")
    add(39, "empty_tz_member3", status="suspended", tz="")
    add(40, "mars_zone_member", tz="Mars/Olympus")
    add(41, "mars_zone_member2", tz="Mars/Olympus")
    add(42, "mars_zone_member3", tz="Mars/Olympus")

    # --- display_name and bio edges -----------------------------------------
    add(43, "display_empty", display_name="")
    add(44, "display_spaces", display_name="   ")
    add(45, "display_runs", display_name="Wren   Quill")
    add(46, "display_tab", display_name="Mira\tSol")
    add(47, "display_mixed", display_name="  June\t\tThen  ")
    add(48, "display_ligature", display_name="\ufb01ne Gardener")
    add(49, "display_nfd", display_name="e\u0301crivain")
    add(50, "display_fullwidth", display_name="\uff23\uff41\uff46\uff45 \uff21\uff55\uff52\uff49\uff43")
    add(51, "bio_crlf", bio="Line one\r\nLine two\r\n")
    add(52, "bio_cr", bio="Alpha\rBeta")
    add(53, "bio_trim", bio="  \tQuill maker \t ")
    add(54, "bio_ligature", bio="\ufb01ne binding and \ufb02ow")
    add(55, "bio_fullwidth", bio="\uff37\uff52\uff49\uff54\uff45\uff52\u3000\uff4f\uff46\u3000\uff53\uff4d\uff41\uff4c\uff4c\u3000\uff54\uff48\uff49\uff4e\uff47\uff53")
    add(56, "blank_display_and_bio", display_name="", bio="")
    add(57, "whitespace_display", display_name="\t\n ")
    add(58, "bio_inner_spaces", bio="  caf\u00e9   \u2014  nano  notes  ")
    add(59, "quill_59", display_name="Former member")
    add(60, "Quill!")

    # --- original handles that must not take part in collisions -------------
    add(61, "quiet_ghost", "anonymized")
    add(62, "lost_inkwell", "deleted")

    # --- literal handles that collide with generated user_<id>/suffix forms ---
    add(63, "user_10_17")
    add(64, "  WREN_QUILL  ")
    return S


def generate_members():
    special = special_member_defs()
    fixed_ids = set(special)
    remaining_ids = [i for i in range(1, N_MEMBERS + 1) if i not in fixed_ids]
    pool: list[str] = []
    for status in ("active", "suspended", "anonymized", "deleted"):
        fixed_count = sum(1 for s in special.values() if s["status"] == status)
        pool.extend([status] * (TARGET_STATUS_COUNTS[status] - fixed_count))
    if len(pool) != len(remaining_ids):
        raise SystemExit(f"member status pool mismatch: {len(pool)} vs {len(remaining_ids)}")
    RNG.shuffle(pool)
    status_of = {mid: special[mid]["status"] for mid in fixed_ids}
    for mid, st in zip(remaining_ids, pool):
        status_of[mid] = st

    members = []
    for mid in range(1, N_MEMBERS + 1):
        spec = special.get(mid, {})
        status = status_of[mid]
        if spec:
            handle = spec["handle"]
            display = spec.get("display_name", DISPLAY_WORDS[mid % len(DISPLAY_WORDS)])
            bio = spec.get("bio", BIO_CYCLE[mid % len(BIO_CYCLE)])
            tz = spec.get("tz", pick_zone())
            joined = parse_naive(spec["joined_at"]) if "joined_at" in spec else random_naive()
            email = f"member{mid}@{DOMAIN}"
        else:
            while True:
                first = RNG.choice(FIRST)
                last = RNG.choice(LAST)
                handle = f"{first}_{last}"
                if RNG.random() < 0.30:
                    handle += str(RNG.randint(1, 99))
                if handle not in RESERVED_RANDOM_HANDLES:
                    break
            display = RNG.choice(DISPLAY_WORDS)
            roll = RNG.random()
            if roll < 0.15:
                display = ""
            elif roll < 0.25:
                display = display.replace(" ", "  ")
            elif roll < 0.30:
                display = display.replace(" ", "\t")
            bio = ""
            for _ in range(RNG.choice([0, 1, 1, 1, 2])):
                piece = RNG.choice(BIO_PIECES)
                bio = (bio + " " + piece).strip()
            tz = pick_zone()
            joined = random_naive()
            email = f"{first}_{last}{mid}@{DOMAIN}"
        updated = add_minutes(joined, 5, 5000) if not spec.get("joined_at") else add_minutes(joined, 5, 5000)
        rev = RNG.randint(1, 5)
        members.append([mid, handle, display, bio, status, fmt(joined), tz, email, rev, fmt(updated)])

    return members, status_of


def canonical_handles(members, status_of) -> dict[int, str]:
    """Reference implementation of the canonical member handle rule.

    Only active/suspended members take part in collision resolution; anonymized
    and deleted members simply become former_<id>. A member whose *taken* base
    collides gets _<id> appended, then _<k> (k >= 2) if that is still taken.
    """
    taken: set[str] = set()
    out: dict[int, str] = {}
    for row in members:
        mid, handle = row[0], row[1]
        if status_of[mid] in INACTIVE_STATUSES:
            out[mid] = f"former_{mid}"
            continue
        candidate = unicodedata.normalize("NFKC", handle).translate(ASCII_LOWER).strip()
        candidate = "".join(ch for ch in candidate if ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "_")
        candidate = candidate[:30]
        if candidate == "":
            candidate = f"user_{mid}"
        if candidate not in taken:
            chosen = candidate
        else:
            suffix = f"_{mid}"
            alt = candidate[: 30 - len(suffix)] + suffix
            if alt not in taken:
                chosen = alt
            else:
                k = 2
                while True:
                    suffix = f"_{k}"
                    alt = candidate[: 30 - len(suffix)] + suffix
                    if alt not in taken:
                        chosen = alt
                        break
                    k += 1
        taken.add(chosen)
        out[mid] = chosen
    return out


# --------------------------------------------------------------------------- #
# Posts: topology                                                               #
# --------------------------------------------------------------------------- #

# Post ids 1..3000 are the normal posts. Ids 5001..5042 are the parent-graph
# edge cases (they sit outside 1..3000 on purpose). No other post may use an id
# from 5001..5042 as a parent; only SPECIAL_GRAPH does.
SPECIAL_IDS = list(range(5001, 5043))
ALL_POST_IDS = list(range(1, BASE_POSTS + 1)) + SPECIAL_IDS
SPECIAL_GRAPH = {
    5001: 5002,   # cycle A: 5001 -> 5002 -> 5001
    5002: 5001,
    5010: 5011,   # cycle B: 5010 -> 5011 -> 5012 -> 5010
    5011: 5012,
    5012: 5010,
    5020: 5020,   # self loop
    5030: 5001,   # entry node into cycle A
    5040: 5041,   # cycle C: 5040 -> 5041 -> 5040; 5040 is deleted (smallest id)
    5041: 5040,
    5042: 5041,   # entry node into cycle C
}
RESERVED_ROOTS = set(range(2800, 2959))          # forward-reference targets: top level
CHAIN_BLOCKS = [(2000, 24, 5), (2120, 21, 5)]     # (start, count, length): deep chains, depth 4-5
CHAIN_IDS = set()
for _start, _count, _length in CHAIN_BLOCKS:
    CHAIN_IDS.update(range(_start, _start + _count * _length))

POST_END = dt.datetime(2025, 11, 1)
POST_SPAN = int((POST_END - EPOCH).total_seconds())
REPLY_PROB = 0.35
FORWARD_PROB = 0.12


def build_topology() -> dict:
    parent: dict[int, int | None] = {}

    # --- deep chains (length 4-5, i.e. depth up to 5) in 2000..2224 --------
    for start, count, length in CHAIN_BLOCKS:
        for c in range(count):
            base = start + c * length
            for j in range(length):
                parent[base + j] = None if j == 0 else base + j - 1
    # two chains that pass through deleted posts (effective-parent skipping)
    parent[2001] = 2000       # root
    parent[2002] = 2001       # deleted -> children re-parent to 2000
    parent[2003] = 2002
    parent[2004] = 2003
    parent[2005] = None       # root
    parent[2006] = 2005       # deleted
    parent[2007] = 2006       # deleted -> children re-parent to 2005
    parent[2008] = 2007
    # forward-reference chain: 2790 -> 2791 -> ... -> 2798 (parents have larger ids)
    for j in range(1, 9):
        parent[2789 + j] = 2789 + j + 1
    parent[2798] = None

    # --- the special graph ---------------------------------------------------
    parent.update(SPECIAL_GRAPH)
    for special_id in SPECIAL_IDS:
        parent.setdefault(special_id, None)

    # empty-body tombstones 2900..2924 are top-level (no parent)
    for i in range(2900, 2925):
        parent[i] = None

    # --- everything else -----------------------------------------------------
    normal_ids = list(range(1, BASE_POSTS + 1))
    forward_roots = sorted(RESERVED_ROOTS)
    for i in normal_ids:
        if i in parent:
            continue
        if i in RESERVED_ROOTS:
            parent[i] = None
            continue
        roll = RNG.random()
        if roll >= REPLY_PROB:
            parent[i] = None
            continue
        # 12% of replies point at a post with a LARGER id (forward reference).
        if RNG.random() < FORWARD_PROB:
            forward = [x for x in forward_roots if x > i]
            if forward:
                parent[i] = RNG.choice(forward)
                continue
        earlier = [x for x in normal_ids if x < i]
        if not earlier:
            parent[i] = None
        else:
            parent[i] = RNG.choice(earlier)

    children: dict[int, list[int]] = {i: [] for i in ALL_POST_IDS}
    for pid, par in parent.items():
        if par is not None and par in children:
            children[par].append(pid)
    return {"parent": parent, "children": children}


def build_post_times():
    """Naive local wall-clock times + tz per post. updated_at = created_at + minutes."""
    times = {}
    for pid in ALL_POST_IDS:
        created = (EPOCH + dt.timedelta(seconds=RNG.randrange(0, POST_SPAN))).replace(microsecond=0)
        tz = pick_zone()
        minutes = RNG.randint(1, 4000)
        times[pid] = {"created": created, "updated": created + dt.timedelta(minutes=minutes),
                      "tz": tz, "rev": RNG.randint(1, 5)}
    # zone edge cases on specific posts
    special_tz_posts = {
        1901: "", 1902: "", 1903: "", 1904: "Mars/Olympus", 1905: "Mars/Olympus",
        1906: "Mars/Olympus", 1907: "", 1908: "Mars/Olympus", 1909: "UTC",
    }
    for pid, tz in special_tz_posts.items():
        times[pid]["tz"] = tz
    return times


# --------------------------------------------------------------------------- #
# Posts: content edge cases and generation                                      #
# --------------------------------------------------------------------------- #

BODY_EDGE: dict[int, str] = {
    101: "First line\r\nSecond line\r\nThird line",
    102: "Line A\rLine B",
    103: "Trailing spaces   \nnext line\t\t\nlast line \t ",
    104: "    indented opening\n  second line",
    105: "Draft notes #Writing #WRITE #Craft #writing",
    106: "#one #two #three #four #five #six #seven #eight #nine #ten #eleven #twelve",
    107: "Tag test #2024 #a-b #_lead #-dash #!! #end.",
    108: "Try `#notatag` and `@wren_quill` in code then #real_tag",
    109: "Intro #visible\n```\n#fenced #hidden\n@wren_quill\n```\nafter #after",
    110: "```php\n#hash\n```\n#real",
    111: "Hi @Wren_Quill, meet @mira_sol.",
    112: "@taro_field: hello (@quill_20!) and @quill_2?",
    113: "write to writer@wren_quill.example about #craft",
    114: "@nobody_here @ghost_writer hi #writing",
    115: "@mira_sol @MIRA_SOL @mira_sol hi",
    116: "@quiet_ghost @lost_inkwell hello #craft",
    117: "@former_61 and @former_14 writing",
    118: "word#notatag and (#parenthesized) and #valid_1",
    119: "##double #single",
    120: "#" + "a" * 31 + " and #" + "b" * 30,
    121: "#caf\u00e9 #\u65e5\u672c\u8a9e #write_\u65e5\u672c",
    122: "Mix #Writing and #writing",
    123: "Line one #alpha   \r\nLine two #beta\t\r\n",
    124: "No trailing here?   \t ",
    125: "Between   words\tkeep  spaces",
    126: "\tindented with tab\n\tsecond",
    127: "@wren_quill_2 and @wren_quill!",
    128: "@@wren_quill",
    129: "@writer2024 and @2cool still unknown",
    130: "start\n#newline_tag here",
    131: "Use `#a` or `#b` but #real.",
    132: "Backtick `a` then #after_code works.",
    133: "```\n#hidden\n@mira_sol\n```",
    134: "Great! #craft, #writing. #fountainpen; #essay:",
    135: "Draft done.   \r\n\r\n",
    136: "@mira_sol_28 and @user_21 hello",
    137: "@wren_quill_2 @quill_2 @user_10 write in",
    138: "mail me at first.last@mira_sol.example or @mira_sol",
    139: "#craft @wren_quill\r\nsecond #essay @mira_sol\r\n",
    140: "Between   words\tkeep  spaces and #Craft_2",
}

TAG_EDGE_IDS = list(range(201, 211))

META_EDGE: dict[int, str] = {
    301: "",
    302: 'a:3:{s:6:"clie',
    303: 's:4:"none"',
    304: php_serialize({"client": "web", "lang": "EN-US ", "crossposts": ["Birdnest"]}),
    305: php_serialize({"client": "web", "lang": "english", "crossposts": []}),
    306: php_serialize({"client": "", "lang": "en", "crossposts": []}),
    307: php_serialize({"client": "iphone", "lang": "en", "crossposts": ["Birdnest", "Facetome", "Birdnest", "Chirpy", "Postly", "Birdnest", "Facetome", "Chirpy"]}),
    308: php_serialize({"client": "android", "lang": "es", "crossposts": ["Birdnest", "", "   ", 42, None, "Chirpy", True, []]}),
    309: php_serialize({"client": "caf\u00e9", "lang": "en", "crossposts": ["Caf\u00e9", "Birdnest"]}),
    310: php_serialize({"client": "   ", "lang": "", "crossposts": ["  Birdnest  ", "Birdnest"]}),
    311: php_serialize({"client": "Desktop ", "lang": " PT-br ", "crossposts": ["Postly", "postly"]}),
    312: php_serialize({"client": "web", "lang": "zh-Hans", "crossposts": []}),
    313: php_serialize({"client": "web", "lang": "ja", "crossposts": ["Birdnest", "Facetome", "Chirpy", "Postly", "Birdnest2", "Chirpy2", "Facetome2"]}),
    314: 'a:2:{s:6:"client";s:3:"web";s:4:"lang";s:2:"en',
    315: php_serialize({"client": "web", "lang": "en", "crossposts": [], "source": "legacy"}),
    316: php_serialize({"client": "web"}),
    317: 'O:8:"stdClass":0:{}',
    318: php_serialize({"client": "IPHONE ", "lang": " ES ", "crossposts": []}),
    319: php_serialize({"client": "iphone", "lang": "en", "crossposts": [" Birdnest ", "Birdnest", "birdnest", "Birdnest"]}),
    320: php_serialize({"client": "web", "lang": "en", "crossposts": ["Chirpy"]}) + "garbage",
    321: "a:0:{}",
    322: php_serialize({"client": "x" * 40, "lang": "en", "crossposts": []}),
    323: php_serialize({"client": "web", "lang": "en_US", "crossposts": []}),
    324: php_serialize({"client": "web", "lang": "pt-BR ", "crossposts": ["", "   "]}),
    325: php_serialize({"client": "Desktop", "lang": "en-US", "crossposts": ["Postly"]}),
}

TZ_EDGE_IDS = list(range(1901, 1910))

EMPTY_BODY_IDS = list(range(2900, 2925))
EMPTY_BODY_VARIANTS = [
    "   ", "\t\t", "\n\n", "  \n\t \n  ", "\r\n \t\r\n", " \t \n\t ",
    "\t\r\n\t", "   \r\n   ", "\n\t\n\t\n", "     ", "\r\r", " \n \n ",
    "\t \t", "\r\n", " \t\r\n ", "\n \n", "   \t   ", "\t\n\t",
    "  \r", " \n\t", "\t\t ", "\n\t\n", " \t  ", "\r \n", "   ",
]

FIXED_POST_IDS = (
    set(BODY_EDGE) | set(TAG_EDGE_IDS) | set(META_EDGE) | set(TZ_EDGE_IDS)
    | CHAIN_IDS | set(EMPTY_BODY_IDS) | RESERVED_ROOTS | set(range(2789, 2799))
)

DRAFT_PREFIXES = [
    "Earlier draft: ", "First pass: ", "v1: ", "Original: ", "Rough note: ",
]


def random_tags_cell() -> str:
    roll = RNG.random()
    if roll < 0.20:
        return ""
    entries: list[str] = []
    n = RNG.choice([1, 2, 2, 3, 3, 4, 5, 6, 7])
    for _ in range(n):
        word = RNG.choice(WRITING_TAGS)
        form = RNG.random()
        if form < 0.15:
            word = "#" + word
        elif form < 0.30:
            word = word.upper()
        elif form < 0.40:
            word = "#" + word.capitalize()
        elif form < 0.48:
            word = "  " + word + " "
        entries.append(word)
    if RNG.random() < 0.12:
        entries.append(RNG.choice(["2024", "!!", "two words", "caf\u00e9", "\u65e5\u672c", "with-dash", "with.dot"]))
    if RNG.random() < 0.15 and entries:
        entries.append(RNG.choice(entries))
    sep = RNG.choice([",", ", ", " , ", ","])
    return sep.join(entries)[:500]


def random_mention(active_handles: list[str], suspended_handles: list[str]) -> str:
    roll = RNG.random()
    if roll < 0.75:
        return "@" + RNG.choice(active_handles)
    if roll < 0.90:
        return "@" + RNG.choice(suspended_handles)
    return "@" + RNG.choice(["nobody_here", "ghost_writer", "fan_2024", "mystery"])


def random_body(active_handles: list[str], suspended_handles: list[str]) -> str:
    opener = RNG.choice(BODY_OPENERS)
    middle = RNG.choice(BODY_MIDDLES)
    closer = RNG.choice(BODY_CLOSERS)
    parts = [opener + ", " + middle + "."]
    if RNG.random() < 0.35:
        parts.append(RNG.choice(BODY_CLOSERS))
    text = " ".join(parts)
    if RNG.random() < 0.72:
        tag = RNG.choice(WRITING_TAGS)
        style = RNG.random()
        if style < 0.25:
            tag = tag.capitalize()
        elif style < 0.40:
            tag = tag.upper()
        text += " #" + tag
        if RNG.random() < 0.35:
            text += " #" + RNG.choice(WRITING_TAGS)
    if RNG.random() < 0.10:
        text += " #2024 #a-b"
    if RNG.random() < 0.45:
        text = ("" if RNG.random() > 0.25 else "Hey ") + random_mention(active_handles, suspended_handles) + " " + text
    if RNG.random() < 0.10:
        text += " " + random_mention(active_handles, suspended_handles) + "."
    text += " " + closer
    # surface-level messiness the old editor allowed
    roll = RNG.random()
    if roll < 0.045:
        text = text + "   "
    elif roll < 0.080:
        lines = text.split(". ", 1)
        if len(lines) == 2:
            text = lines[0] + ".   \n" + lines[1] + "\t"
        else:
            text = "   " + text
    elif roll < 0.110:
        text = "    " + text
    return text


def random_valid_meta() -> str:
    client = RNG.choice(CLIENTS)
    lang = RNG.choice(LANGS)
    k = RNG.choice([0, 1, 1, 2, 2, 3, 3, 4])
    crossposts = RNG.sample(CROSSPOSTS, k)
    return meta_blob(client, lang, crossposts)


def build_posts(members, status_of, topology, canonical):
    parent = topology["parent"]
    times = build_post_times()
    fixed = set(FIXED_POST_IDS)
    pool = [i for i in ALL_POST_IDS if i not in fixed]
    RNG.shuffle(pool)
    cursor = 0

    def take(n: int) -> list[int]:
        nonlocal cursor
        chunk = pool[cursor:cursor + n]
        cursor += n
        return chunk

    deleted_ids = {2002, 2006, 2007, 5040}
    deleted_ids |= set(take(196))
    deleted_author_posts = take(22)
    anonymized_author_posts = take(24)
    dangling_posts = take(40)
    reply_to_deleted_posts = take(30)
    if cursor > len(pool):
        raise SystemExit("post cohort pools overlap")
    if deleted_ids & (set(deleted_author_posts) | set(anonymized_author_posts) | set(dangling_posts) | set(reply_to_deleted_posts)):
        raise SystemExit("post cohorts must be disjoint")

    # --- tombstone timestamps for deleted posts -----------------------------
    for pid in sorted(deleted_ids):
        created = times[pid]["created"]
        deleted_at = created + dt.timedelta(minutes=RNG.randint(30, 3000))
        times[pid]["deleted"] = deleted_at
        if deleted_at > times[pid]["updated"]:
            times[pid]["updated"] = deleted_at + dt.timedelta(minutes=RNG.randint(1, 60))
        else:
            times[pid]["updated"] = max(times[pid]["updated"], deleted_at)
    if not times[5040]["created"] < times[5040]["deleted"]:
        raise SystemExit("5040 deleted_at must follow created_at")

    # --- author cohorts -----------------------------------------------------
    deleted_members = sorted(m[0] for m in members if status_of[m[0]] == "deleted")
    anonymized_members = sorted(m[0] for m in members if status_of[m[0]] == "anonymized")
    forced_author: dict[int, int] = {}
    for pid in deleted_author_posts:
        forced_author[pid] = RNG.choice(deleted_members)
    for pid in anonymized_author_posts:
        forced_author[pid] = RNG.choice(anonymized_members)
    if len(set(forced_author.values())) < 15:
        raise SystemExit("author cohorts should span many distinct members")
    active_ids = sorted(m[0] for m in members if status_of[m[0]] == "active")
    suspended_ids = sorted(m[0] for m in members if status_of[m[0]] == "suspended")
    active_handles = sorted(canonical[i] for i in active_ids)
    suspended_handles = sorted(canonical[i] for i in suspended_ids)

    # --- visibility pool ----------------------------------------------------
    vis = ["Public "] * 60 + ["unlisted"] * 25 + ["FOLLOWERS"] * 20 + ["friends"] * 15 + [""] * 10
    vis += RNG.choices(["public", "followers", "private"], weights=[62, 21, 17], k=len(ALL_POST_IDS) - len(vis))
    RNG.shuffle(vis)
    vis_by_id = {pid: vis[i] for i, pid in enumerate(ALL_POST_IDS)}

    # --- dangling parents and replies to deleted posts ----------------------
    dangling_values = [990000 + i for i in range(1, N_DANGLING_PARENTS + 1)]
    for index, pid in enumerate(sorted(dangling_posts)):
        parent[pid] = dangling_values[index % len(dangling_values)]
    real_deleted_targets = sorted(deleted_ids - {5040})
    for pid in reply_to_deleted_posts:
        parent[pid] = RNG.choice(real_deleted_targets)

    tag_edge_cells = {
        201: '  #Writing  , writing, WRITING , craft ',
        202: '2024, !! , two words, caf\u00e9, \u65e5\u672c, valid_tag',
        203: 'one,two,three,four,five,six,seven,eight,nine,ten,eleven,twelve',
        204: '#alpha,#beta,alpha,#ALPHA',
        205: 'two words, #2024, _lead, -dash, ok_tag, with.dot',
        206: 'caf\u00e9, \u65e5\u672c\u8a9e, caf\u00e9_writer, \uff26\uff35\uff2c\uff2c, full',
        207: '',
        208: 'a, b, c, d, e, f, g, h, i, j, k, l, m, n, o, p',
        209: 'writing, writing, #writing, WriTing',
        210: 'foo-bar, foo_bar, foo bar, foo.bar, FOO_BAR',
    }
    body_edge_extra_tags = {111: "craft, #Writing, craft", 115: "craft, #Writing, craft", 122: "#Writing, writing", 134: "craft, #Writing"}

    posts = []
    for pid in ALL_POST_IDS:
        info = times[pid]
        created = info["created"]
        updated = info["updated"]
        tz = info["tz"]
        rev = info["rev"]
        deleted_at = info.get("deleted")
        author = forced_author[pid] if pid in forced_author else (RNG.choice(active_ids) if RNG.random() > 0.05 else RNG.choice(suspended_ids))
        visibility = vis_by_id[pid]
        if pid in EMPTY_BODY_IDS:
            body = EMPTY_BODY_VARIANTS[(pid - 2900) % len(EMPTY_BODY_VARIANTS)]
        elif pid in BODY_EDGE:
            body = BODY_EDGE[pid]
        else:
            body = random_body(active_handles, suspended_handles)
        if pid in TAG_EDGE_IDS:
            tags_cell = tag_edge_cells[pid]
        elif pid in BODY_EDGE:
            tags_cell = body_edge_extra_tags.get(pid, "")
        elif pid in EMPTY_BODY_IDS:
            tags_cell = RNG.choice(["", "craft", "writing, notes"])
        elif pid in META_EDGE:
            tags_cell = RNG.choice(["", "craft", "writing, notes", "#Craft, writing"])
        else:
            tags_cell = random_tags_cell()
        if pid in META_EDGE:
            meta = META_EDGE[pid]
        else:
            meta = random_valid_meta()
        posts.append([pid, author, body, visibility, parent[pid], tags_cell, meta,
                      fmt(created), tz, fmt(updated), rev, fmt(deleted_at) if deleted_at else None])

    return posts, times, parent, {
        "deleted_ids": sorted(deleted_ids),
        "deleted_author_posts": sorted(deleted_author_posts),
        "anonymized_author_posts": sorted(anonymized_author_posts),
        "dangling_posts": sorted(dangling_posts),
        "dangling_parents": dangling_values,
        "reply_to_deleted_posts": sorted(reply_to_deleted_posts),
        "empty_body_posts": sorted(EMPTY_BODY_IDS),
    }


# --------------------------------------------------------------------------- #
# post_revisions                                                                #
# --------------------------------------------------------------------------- #

REVISION_POST_COUNT = N_REVISION_POSTS   # 450 posts, 1500 revision rows
REVISION_COUNTS = [1] * 30 + [2] * 90 + [3] * 130 + [4] * 100 + [5] * 100
EQUAL_LATEST_SHARE = 0.55


def build_revisions(posts, times, status_of):
    """1500 revision rows over 450 posts (1..5 rows per post).

    For ~55% of the posts the latest revision equals the current body (so the
    derived-current-revision rule adds nothing); for the others it differs (so
    the target gains one more revision at posts.updated_at).
    """
    rows_by_id = {row[0]: row for row in posts}
    candidate_ids = [
        pid for pid in range(1, BASE_POSTS + 1)
        if pid not in FIXED_POST_IDS and rows_by_id[pid][11] is None
        and times[pid]["updated"] > times[pid]["created"]
    ]
    RNG.shuffle(candidate_ids)
    chosen = sorted(candidate_ids[:REVISION_POST_COUNT])
    if len(chosen) != REVISION_POST_COUNT:
        raise SystemExit("not enough revision candidate posts")
    counts = list(REVISION_COUNTS)
    if len(counts) != REVISION_POST_COUNT or sum(counts) != N_REVISIONS:
        raise SystemExit(f"revision layout drift: {len(counts)} posts, {sum(counts)} rows")
    RNG.shuffle(counts)

    member_ids = list(range(1, N_MEMBERS + 1))
    rows = []
    equal_flags = {}
    for pid, k in zip(chosen, counts):
        row = rows_by_id[pid]
        author = row[1]
        body = row[2]
        tz = row[8]
        created = parse_naive(row[7])
        updated = parse_naive(row[9])
        window = int((updated - created).total_seconds())
        same_latest = RNG.random() < EQUAL_LATEST_SHARE
        equal_flags[pid] = same_latest
        # strictly increasing offsets inside (0, window); if the window is too
        # small for distinct seconds, allow equal timestamps (ties break by id).
        if window > k:
            offsets = sorted(RNG.sample(range(1, window), k))
        else:
            offsets = [max(1, min(window - 1, j + 1)) for j in range(k)]
        for j in range(k):
            ts = created + dt.timedelta(seconds=offsets[j])
            is_last = j == k - 1
            if is_last and same_latest:
                rbody = body
            elif RNG.random() < 0.5:
                rbody = RNG.choice(DRAFT_PREFIXES) + body
            else:
                rbody = body + "  (draft " + str(j + 1) + ")"
            roll = RNG.random()
            if roll < 0.05:
                editor = None
            elif roll < 0.90:
                editor = author
            else:
                editor = RNG.choice(member_ids)
            rows.append([pid, rbody, editor, fmt(ts), tz])
        if k > 1 and same_latest and RNG.random() < 0.5:
            # occasionally the previous-to-last draft already equals the body too
            rows[-2][1] = body
    rows.sort(key=lambda r: (r[0], r[3], r[1]))
    out = []
    for rid, r in enumerate(rows, start=1):
        out.append([rid, r[0], r[1], r[2], r[3], r[4]])
    return out, {"revision_posts": len(chosen),
                  "equal_latest_posts": sorted(x for x, v in equal_flags.items() if v),
                  "differing_latest_posts": sorted(x for x, v in equal_flags.items() if not v)}


# --------------------------------------------------------------------------- #
# likes and follows                                                             #
# --------------------------------------------------------------------------- #

LIKE_UNIQUE_PAIRS = 5450
LIKE_DUP_PAIRS = 500            # 450 pairs doubled (1 extra row), 50 pairs tripled (2 extra rows)
FOLLOW_UNIQUE_PAIRS = 2700
FOLLOW_DUP_PAIRS = 300


def build_likes(deleted_ids):
    deleted_set = set(deleted_ids)
    pair_set: set[tuple[int, int]] = set()
    pairs: list[tuple[int, int]] = []
    # every deleted post keeps a few likes (likes survive deletion)
    for pid in sorted(deleted_set):
        for _ in range(RNG.randint(2, 4)):
            uid = RNG.randint(1, N_MEMBERS)
            if (uid, pid) not in pair_set:
                pair_set.add((uid, pid))
                pairs.append((uid, pid))
    # a few well-known pairs for hand checks: user 1 likes post 1, 2, 3
    for forced in ((1, 1), (2, 1), (3, 1), (1, 2), (1, 3), (1, 111), (2, 111)):
        if forced not in pair_set:
            pair_set.add(forced)
            pairs.append(forced)
    while len(pairs) < LIKE_UNIQUE_PAIRS:
        uid = RNG.randint(1, N_MEMBERS)
        pid = RNG.choice(ALL_POST_IDS)
        if (uid, pid) in pair_set:
            continue
        pair_set.add((uid, pid))
        pairs.append((uid, pid))
    if len(pairs) != LIKE_UNIQUE_PAIRS:
        raise SystemExit(f"like pair drift: {len(pairs)}")
    rows = []
    for uid, pid in pairs:
        created = random_naive()
        tz = pick_zone()
        rows.append((uid, pid, fmt(created), tz))
    dup_pairs = RNG.sample(range(len(rows)), LIKE_DUP_PAIRS)
    tripled = set(dup_pairs[:50])
    extra_rows = []
    for idx in dup_pairs:
        uid, pid, created, tz = rows[idx]
        extra_rows.append((uid, pid, created, tz))
        if idx in tripled:
            extra_rows.append((uid, pid, created, tz))
    rows.extend(extra_rows)
    if len(rows) != N_LIKES:
        raise SystemExit(f"likes total drift: {len(rows)}")
    RNG.shuffle(rows)
    out = [[i, r[0], r[1], r[2], r[3]] for i, r in enumerate(rows, start=1)]
    likes_on_deleted = sum(1 for r in out if r[2] in deleted_set)
    return out, {"unique_pairs": len(pairs), "duplicate_pairs": LIKE_DUP_PAIRS,
                  "pairs_with_duplicates": len(dup_pairs), "extra_duplicate_rows": len(extra_rows),
                  "posts_deleted_with_likes": len(deleted_set),
                  "rows_on_deleted_posts": likes_on_deleted,
                  "likes_on_deleted_post_ids": sorted(deleted_set)}


def build_follows():
    pair_set: set[tuple[int, int]] = set()
    pairs: list[tuple[int, int]] = []
    for forced in ((1, 2), (1, 4), (2, 1), (3, 5), (5, 1), (1, 10), (10, 1)):
        pair_set.add(forced)
        pairs.append(forced)
    while len(pairs) < FOLLOW_UNIQUE_PAIRS:
        a = RNG.randint(1, N_MEMBERS)
        b = RNG.randint(1, N_MEMBERS)
        if a == b or (a, b) in pair_set:
            continue
        pair_set.add((a, b))
        pairs.append((a, b))
    rows = []
    for a, b in pairs:
        created = random_naive()
        tz = pick_zone()
        rows.append((a, b, fmt(created), tz))
    dup_pairs = RNG.sample(range(len(rows)), FOLLOW_DUP_PAIRS)
    extra_rows = []
    for idx in dup_pairs:
        a, b, created, tz = rows[idx]
        extra_rows.append((a, b, created, tz))
    rows.extend(extra_rows)
    if len(rows) != N_FOLLOWS:
        raise SystemExit(f"follows total drift: {len(rows)}")
    if any(r[0] == r[1] for r in rows):
        raise SystemExit("self follow generated")
    RNG.shuffle(rows)
    out = [[i, r[0], r[1], r[2], r[3]] for i, r in enumerate(rows, start=1)]
    return out, {"unique_pairs": len(pairs), "duplicate_pairs": FOLLOW_DUP_PAIRS,
                  "pairs_with_duplicates": FOLLOW_DUP_PAIRS, "extra_duplicate_rows": len(extra_rows),
                  "self_follows": 0}


# --------------------------------------------------------------------------- #
# Assembly, verification and edge-case index                                    #
# --------------------------------------------------------------------------- #

MEMBER_COLS = ["id", "handle", "display_name", "bio", "status", "joined_at", "tz",
               "email", "rev", "updated_at"]
POST_COLS = ["id", "author_id", "body", "visibility", "parent_id", "tags", "meta",
             "created_at", "tz", "updated_at", "rev", "deleted_at"]
REVISION_COLS = ["id", "post_id", "body", "edited_by", "created_at", "tz"]
LIKE_COLS = ["id", "user_id", "post_id", "created_at", "tz"]
FOLLOW_COLS = ["id", "follower_id", "followee_id", "created_at", "tz"]


def build_all():
    ddl = schema_ddl()
    members, status_of = generate_members()
    canonical = canonical_handles(members, status_of)
    topology = build_topology()
    posts, times, parent, cohorts = build_posts(members, status_of, topology, canonical)
    revisions, rev_meta = build_revisions(posts, times, status_of)
    likes, like_meta = build_likes(cohorts["deleted_ids"])
    follows, follow_meta = build_follows()

    sql_lines = ["SET NAMES utf8mb4;", "DROP TABLE IF EXISTS follows,likes,post_revisions,posts,members;"]
    for stmt in ddl:
        sql_lines.extend(stmt.split("\n"))
    sql_lines.append(insert_line("members", MEMBER_COLS, members))
    sql_lines.append(insert_line("posts", POST_COLS, posts))
    sql_lines.append(insert_line("post_revisions", REVISION_COLS, revisions))
    sql_lines.append(insert_line("likes", LIKE_COLS, likes))
    sql_lines.append(insert_line("follows", FOLLOW_COLS, follows))
    for line in sql_lines:
        if "\n" in line or "\r" in line:
            raise SystemExit("SQL statement spans more than one physical line")
    sql = "\n".join(sql_lines) + "\n"

    edge = build_edge_index(members, status_of, canonical, posts, times, parent, cohorts,
                            revisions, rev_meta, likes, like_meta, follows, follow_meta)
    verify(members, status_of, canonical, posts, times, parent, cohorts, revisions,
           rev_meta, likes, like_meta, follows, follow_meta)
    return sql, edge


def rel_ids(ids) -> list[int]:
    return sorted(int(x) for x in ids)


def build_edge_index(members, status_of, canonical, posts, times, parent, cohorts,
                     revisions, rev_meta, likes, like_meta, follows, follow_meta) -> dict:
    stored_handle = {m[0]: m[1] for m in members}
    member_rows = {m[0]: m for m in members}
    post_rows = {p[0]: p for p in posts}
    status_counts = {s: sum(1 for m in members if m[5] and status_of[m[0]] == s) for s in
                     ("active", "suspended", "anonymized", "deleted")}

    def special_member(mid, kind):
        return {"id": mid, "stored_handle": stored_handle[mid], "kind": kind}

    dst_gap = [
        {"id": 31, "tz": member_rows[31][6], "joined_at": member_rows[31][5]},
        {"id": 32, "tz": member_rows[32][6], "joined_at": member_rows[32][5]},
        {"id": 33, "tz": member_rows[33][6], "joined_at": member_rows[33][5]},
    ]
    dst_ambiguous = [
        {"id": 34, "tz": member_rows[34][6], "joined_at": member_rows[34][5]},
        {"id": 35, "tz": member_rows[35][6], "joined_at": member_rows[35][5]},
        {"id": 36, "tz": member_rows[36][6], "joined_at": member_rows[36][5]},
    ]

    handle_variants = {
        "wren_quill_spellings": [special_member(1, "capitalised"), special_member(2, "padded_dots"),
                                  special_member(3, "space")],
        "mira_sol_spellings": [special_member(4, "capitalised_hyphen"), special_member(5, "plain")],
        "accents_removed": [special_member(6, "cafe_writer_accent"), special_member(27, "leading_accent")],
        "surrounding_spaces": [special_member(7, "surrounded"), special_member(8, "trailing")],
        "overlong_truncates_to_30": [special_member(9, "ascii_59_chars"), special_member(22, "ascii_63_chars")],
        "empty_after_cleaning": [special_member(10, "empty"), special_member(11, "bangs"),
                                  special_member(12, "spaces"), special_member(21, "suspended_empty")],
        "empty_candidate_literal_user_collisions": [special_member(13, "literal_user_10_for_member_10"),
                                                     special_member(17, "literal_user_10_collides_with_13")],
        "former_literal_collision": [special_member(16, "literal_former_20_while_member_20_becomes_former_20")],
        "mira_sol_suffix_collisions": [special_member(28, "suspended_second_mira_sol"),
                                        special_member(29, "deleted_suffix_candidate_mira_sol")],
        "inactive_original_handles_not_reused": [special_member(14, "anonymized_mira_sol"),
                                                   special_member(15, "deleted_wren_quill"),
                                                   special_member(30, "anonymized_wren_quill"),
                                                   special_member(61, "anonymized_quiet_ghost"),
                                                   special_member(62, "deleted_lost_inkwell")],
        "quill_suffix_collisions": [special_member(18, "taro_field_replaced_quill"),
                                      special_member(19, "literal_quill_20"),
                                      special_member(20, "plain_quill"),
                                      special_member(60, "plain_quill_second")],
        "ligature_handle": [special_member(23, "fi_ligature_in_handle")],
        "fullwidth_handle": [special_member(24, "fullwidth_wren_quill"),
                              special_member(38, "fullwidth_wren_quill_empty_tz")],
        "misc_punctuation": [special_member(25, "at_and_bang"), special_member(26, "embedded_tab")],
        "member_59_display_former_member": special_member(59, "active_actor_named_former_member"),
    }

    display_bio_edges = {
        "empty_display_name": rel_ids([43, 44, 56, 57]),
        "collapsed_whitespace_display": rel_ids([45, 46, 47]),
        "unicode_nfc_display": [48, 49, 50],
        "bio_crlf": [51],
        "bio_cr": [52],
        "bio_needs_trim": [53],
        "bio_nfkc_ligature": [54],
        "bio_fullwidth": [55],
        "bio_empty_or_blank": [56, 43],
        "bio_inner_spaces": [58],
        "inactive_members_with_original_bio": sorted(m[0] for m in members if status_of[m[0]] in INACTIVE_STATUSES)[:6],
    }
    member_tz_edges = {
        "empty_tz": rel_ids([37, 38, 39]),
        "unknown_tz": rel_ids([40, 41, 42]),
    }

    # --- posts -------------------------------------------------------------
    visibility_groups = {"capital_Public_space": [], "unlisted": [], "capital_FOLLOWERS": [],
                         "friends": [], "empty": []}
    for row in posts:
        vis = row[3]
        if vis == "Public ":
            visibility_groups["capital_Public_space"].append(row[0])
        elif vis == "unlisted":
            visibility_groups["unlisted"].append(row[0])
        elif vis == "FOLLOWERS":
            visibility_groups["capital_FOLLOWERS"].append(row[0])
        elif vis == "friends":
            visibility_groups["friends"].append(row[0])
        elif vis == "":
            visibility_groups["empty"].append(row[0])

    parent_graph = {
        "cycle_a": {"ids": [5001, 5002], "edges": [[5001, 5002], [5002, 5001]],
                     "note": "remove outgoing edge of smallest id (5001)"},
        "cycle_b": {"ids": [5010, 5011, 5012], "edges": [[5010, 5011], [5011, 5012], [5012, 5010]],
                     "note": "remove outgoing edge of smallest id (5010)"},
        "self_loop": {"ids": [5020], "edges": [[5020, 5020]], "note": "remove the self edge"},
        "cycle_c_deleted_minimum": {"ids": [5040, 5041], "edges": [[5040, 5041], [5041, 5040]],
                                     "deleted_ids": [5040], "note": "remove outgoing edge of smallest id (5040, deleted)"},
        "entry_nodes": {"5030": 5001, "5042": 5041},
        "only_these_edges_into_5001_5042": True,
    }
    chain_parent_pairs = {str(i): parent[i] for i in sorted(CHAIN_IDS)}
    forward_ref_pairs = {str(i): parent[i] for i in sorted(parent) if parent[i] is not None and parent[i] > i}
    dangling_pairs = {str(i): parent[i] for i in cohorts["dangling_posts"]}
    reply_deleted_pairs = {str(i): parent[i] for i in cohorts["reply_to_deleted_posts"]}
    deleted_by_tz = {}
    for pid in cohorts["deleted_ids"]:
        deleted_by_tz.setdefault(post_rows[pid][8] or "<empty>", 0)
        deleted_by_tz[post_rows[pid][8] or "<empty>"] += 1

    body_edge_ids = sorted(BODY_EDGE)
    post_edges = {
        "deleted_posts_ids": cohorts["deleted_ids"],
        "deleted_posts_count": len(cohorts["deleted_ids"]),
        "deleted_posts_tz_histogram": deleted_by_tz,
        "deleted_posts_with_body_kept": True,
        "empty_body_tombstones_ids": cohorts["empty_body_posts"],
        "empty_body_tombstones_note": "deleted_at IS NULL, body only whitespace",
        "deleted_author_posts_ids": cohorts["deleted_author_posts"],
        "deleted_author_posts_note": "author status deleted, deleted_at IS NULL",
        "anonymized_author_posts_ids": cohorts["anonymized_author_posts"],
        "anonymized_author_posts_note": "author status anonymized, deleted_at IS NULL",
        "dangling_parent_posts": dangling_pairs,
        "dangling_parent_ids": cohorts["dangling_parents"],
        "reply_to_deleted_posts": reply_deleted_pairs,
        "parent_graph_specials": parent_graph,
        "deep_chains": {"blocks": [[2000, 24, 5], [2120, 21, 5]], "chain_ids": rel_ids(CHAIN_IDS),
                        "parent_of": chain_parent_pairs,
                        "note": "first 24 chains of length 5 and next 21 of length 5, i.e. depth up to 5"},
        "chains_through_deleted": {"2002": 2001, "2006": 2005, "2007": 2006, "deleted_ids": [2002, 2006, 2007]},
        "forward_reference_chain_2789_to_2798": {str(i): parent[i] for i in range(2790, 2799)},
        "forward_reference_pairs": forward_ref_pairs,
        "forward_reference_count": len(forward_ref_pairs),
        "reply_count_estimate": sum(1 for v in parent.values() if v is not None),
        "visibility_variants": visibility_groups,
        "body_edge_posts": body_edge_ids,
        "body_edge_notes": {
            "crlf": [101, 102, 123, 135, 139],
            "trailing_spaces_tabs": [103, 123, 124, 135],
            "leading_spaces": [104, 126, 140],
            "mixed_case_hashtags": [105, 122, 134],
            "twelve_distinct_hashtags_cap_10": [106],
            "invalid_hashtag_chars": [107, 121],
            "hashtags_and_mentions_in_code": [108, 109, 110, 131, 132, 133, 128],
            "uppercase_mention": [111, 115],
            "mentions_before_punctuation": [111, 112, 114, 127, 134, 136, 137],
            "email_like_at_sign": [113, 138],
            "unknown_handles": [114, 129],
            "inactive_original_handles_dropped": [116, 117],
            "hash_glued_to_word": [118],
            "double_hash": [119],
            "hashtag_length_31_vs_30": [120],
            "unicode_hashtags": [121],
            "mention_canonical_collisions": [112, 127, 136, 137],
            "mention_unknown_but_like_text": [114, 127, 129, 137, 138],
        },
        "tag_column_edge_posts": TAG_EDGE_IDS,
        "tag_column_edge_notes": {
            "spaces_hash_case_dupes": [201],
            "invalid_entries": [202, 205, 206],
            "eleven_plus_entries": [203, 208],
            "duplicates": [204, 209],
            "empty": [207],
            "separator_variants": [210],
        },
        "meta_edge_posts": {str(pid): {"kind": kind, "meta": blob} for pid, kind, blob in META_EDGE_KINDS},
        "post_tz_edges": {"empty_tz": [1901, 1902, 1903, 1907], "unknown_tz": [1904, 1905, 1906, 1908],
                            "utc_control": [1909]},
        "posts_with_revision_rows": sorted(set(r[1] for r in revisions)),
        "revision_posts_equal_latest_body": rev_meta["equal_latest_posts"],
        "revision_posts_differing_latest_body": rev_meta["differing_latest_posts"],
        "revision_posts_note": "both declared lists are the declared revision posts; the derived current revision applies only to differing_latest_posts (and to posts with zero revision rows)",
        "unlisted_visibility_can_only_be_found_by_raw_column": True,
    }

    pair_index = {}
    like_pair_counts = {}
    for row in likes:
        key = (row[1], row[2])
        like_pair_counts[key] = like_pair_counts.get(key, 0) + 1
    duplicate_like_pairs = [[u, p, n] for (u, p), n in sorted(like_pair_counts.items()) if n > 1]
    follow_pair_counts = {}
    for row in follows:
        key = (row[1], row[2])
        follow_pair_counts[key] = follow_pair_counts.get(key, 0) + 1
    duplicate_follow_pairs = [[a, b, n] for (a, b), n in sorted(follow_pair_counts.items()) if n > 1]

    likes_index = {
        "total_rows": len(likes),
        "unique_pairs": len(like_pair_counts),
        "duplicate_pairs_count": len(duplicate_like_pairs),
        "duplicate_pairs": duplicate_like_pairs,
        "extra_rows_beyond_first": sum(n - 1 for n in like_pair_counts.values()),
        "likes_on_deleted_posts": like_meta["rows_on_deleted_posts"],
        "deleted_post_ids_with_likes": like_meta["likes_on_deleted_post_ids"],
        "hand_check_pairs": [[1, 1], [2, 1], [3, 1], [1, 2], [1, 3], [1, 111], [2, 111]],
    }
    follows_index = {
        "total_rows": len(follows),
        "unique_pairs": len(follow_pair_counts),
        "duplicate_pairs_count": len(duplicate_follow_pairs),
        "duplicate_pairs": duplicate_follow_pairs,
        "extra_rows_beyond_first": sum(n - 1 for n in follow_pair_counts.values()),
        "self_follows": 0,
        "hand_check_pairs": [[1, 2], [1, 4], [2, 1], [3, 5], [5, 1], [1, 10], [10, 1]],
    }

    edge = {
        "schema_version": 1,
        "dataset": "quillharbor-legacy-seed",
        "generator": "environment/seed/generate_seed.py",
        "random_seed": 16805,
        "counts": {"members": len(members), "posts": len(posts), "post_revisions": len(revisions),
                   "likes": len(likes), "follows": len(follows)},
        "id_ranges": {"members": [1, N_MEMBERS], "posts": [1, BASE_POSTS], "special_posts": [5001, 5042],
                       "post_revisions": [1, N_REVISIONS], "likes": [1, N_LIKES], "follows": [1, N_FOLLOWS],
                       "dangling_parent_ids": [990001, 990040]},
        "members": {
            "status_counts": status_counts,
            "status_note": "all statuses stored lowercase; status column is the only role of statuses",
            "dst_gap": dst_gap,
            "dst_ambiguous": dst_ambiguous,
            "dst_note": "members 31..36 use joined_at at the exact local wall-clock listed; updated_at = joined_at + minutes, rev random 1..5",
            "handle_variants": handle_variants,
            "handle_collision_groups": {
                "wren_quill": rel_ids([1, 2, 3]),
                "mira_sol_active_suspended": rel_ids([4, 5, 28]),
                "user_10_base_and_literals": rel_ids([10, 13, 17]),
                "quill_and_literals": rel_ids([20, 19, 60, 18]),
                "former_20_literal": [16],
                "suspended_empty_user_21": [21],
            },
            "display_bio_edges": display_bio_edges,
            "tz_edges": member_tz_edges,
            "inactive_member_ids": rel_ids(m[0] for m in members if status_of[m[0]] in INACTIVE_STATUSES),
            "active_member_ids": rel_ids(m[0] for m in members if status_of[m[0]] == "active"),
            "suspended_member_ids": rel_ids(m[0] for m in members if status_of[m[0]] == "suspended"),
            "member_59_active_display_name_former_member": 59,
        },
        "posts": post_edges,
        "likes": likes_index,
        "follows": follows_index,
        "expected_facts": {
            "total_rows": {"members": N_MEMBERS, "posts": N_POSTS, "post_revisions": N_REVISIONS,
                            "likes": N_LIKES, "follows": N_FOLLOWS},
            "cycles": {"5001": [5001, 5002], "5010": [5010, 5011, 5012], "5020": [5020], "5040": [5040, 5041]},
            "self_follows": 0,
            "no_foreign_keys_or_secondary_unique_keys": True,
        },
    }
    return edge


META_EDGE_KINDS = [
    (301, "empty_string", ""),
    (302, "truncated_key", "a:3:{s:6:\"clie"),
    (303, "non_array_scalar", 's:4:"none"'),
    (304, "lang_EN_US_space_hyphen_2digits", php_serialize({"client": "web", "lang": "EN-US ", "crossposts": ["Birdnest"]})),
    (305, "lang_english_invalid", php_serialize({"client": "web", "lang": "english", "crossposts": []})),
    (306, "client_empty", php_serialize({"client": "", "lang": "en", "crossposts": []})),
    (307, "crossposts_dupes_and_over_5", META_EDGE[307]),
    (308, "crossposts_non_strings_and_empty", META_EDGE[308]),
    (309, "client_multibyte_byte_length", META_EDGE[309]),
    (310, "client_whitespace_lang_empty_crossposts_trim", META_EDGE[310]),
    (311, "desktop_pt_br_case", META_EDGE[311]),
    (312, "lang_zh_Hans_three_letters", META_EDGE[312]),
    (313, "crossposts_7_valid_capped_at_5", META_EDGE[313]),
    (314, "truncated_mid_value", META_EDGE[314]),
    (315, "extra_unknown_key", META_EDGE[315]),
    (316, "missing_lang_and_crossposts", META_EDGE[316]),
    (317, "serialized_object_non_array", META_EDGE[317]),
    (318, "mixed_case_untrimmed", META_EDGE[318]),
    (319, "crossposts_spaces_dupes_case", META_EDGE[319]),
    (320, "trailing_garbage", META_EDGE[320]),
    (321, "empty_array", META_EDGE[321]),
    (322, "client_overlong_40", META_EDGE[322]),
    (323, "lang_underscore_invalid", META_EDGE[323]),
    (324, "crossposts_blank_only", META_EDGE[324]),
    (325, "valid_control", META_EDGE[325]),
]


def verify(members, status_of, canonical, posts, times, parent, cohorts, revisions,
           rev_meta, likes, like_meta, follows, follow_meta) -> None:
    def need(cond, msg):
        if not cond:
            raise SystemExit("verify: " + msg)

    need(len(members) == N_MEMBERS, "member count")
    need([m[0] for m in members] == list(range(1, N_MEMBERS + 1)), "member ids")
    from collections import Counter
    sc = Counter(m[4] for m in members)
    need(sc == Counter(TARGET_STATUS_COUNTS), f"member status counts {dict(sc)}")
    need(all(m[4] == m[4].lower() for m in members), "statuses lowercase")
    need(len(posts) == N_POSTS, "post count")
    need([p_[0] for p_ in posts] == ALL_POST_IDS, "post ids")
    need(len(revisions) == N_REVISIONS, "revision count")
    need(len(likes) == N_LIKES, "like count")
    need(len(follows) == N_FOLLOWS, "follow count")

    # canonical handle expectations
    expect = {
        1: "wren_quill", 2: "wren_quill_2", 3: "wren_quill_3",
        4: "mirasol", 5: "mira_sol", 28: "mirasol_28", 29: "former_29",
        10: "user_10", 11: "user_11", 12: "user_12", 21: "user_21",
        13: "user_10_13", 17: "user_10_13_17", 63: "user_10_17",
        14: "former_14", 15: "former_15", 30: "former_30", 61: "former_61", 62: "former_62",
        16: "former_20",
        6: "caf_writer", 27: "crit_noir", 7: "spaced_handle", 8: "padded_handle",
        9: "this_handle_is_really_long_and", 22: "this_handle_is_really_long__22", 64: "wren_quill_64",
        20: "quill", 19: "quill_20", 59: "quill_59", 60: "quill_60", 18: "taro_field", 64: "wren_quill_64", 16: "former_20",
        23: "fine_press", 24: "wren_quill_24", 38: "wren_quill_38", 25: "writerhome", 26: "tabhandle",
    }
    for mid, want in expect.items():
        need(canonical[mid] == want, f"canonical handle of {mid}: {canonical[mid]!r} != {want!r}")
    active_like = [mid for mid in range(1, N_MEMBERS + 1) if status_of[mid] not in INACTIVE_STATUSES]
    need(len(set(canonical[m] for m in active_like)) == len(active_like), "active/suspended canonical handles unique")
    need(all(len(canonical[m]) <= 30 for m in active_like), "active canonical handles <= 30 chars")
    for mid in range(1, N_MEMBERS + 1):
        if status_of[mid] in INACTIVE_STATUSES:
            need(canonical[mid] == f"former_{mid}", f"inactive handle {mid}")

    # member timestamps
    for m in members:
        need(len(m[5]) == 19 and len(m[9]) == 19, f"member {m[0]} timestamp width")
        need(parse_naive(m[9]) >= parse_naive(m[5]), f"member {m[0]} updated before joined")

    # posts
    for row in posts:
        pid = row[0]
        need(1 <= row[1] <= N_MEMBERS, f"post {pid} author")
        par = row[4]
        if par is not None:
            need((par in parent) or (par in cohorts["dangling_parents"]), f"post {pid} parent {par}")
            if par in range(5001, 5043):
                need(par == SPECIAL_GRAPH.get(pid), f"post {pid} points into 5001..5042 illegally")
        need(parse_naive(row[9]) >= parse_naive(row[7]), f"post {pid} updated < created")
        if row[11] is not None:
            need(parse_naive(row[11]) >= parse_naive(row[7]), f"post {pid} deleted < created")
        need(1 <= row[10] <= 5, f"post {pid} rev")
    for pid, par in SPECIAL_GRAPH.items():
        need(parent[pid] == par, f"special graph edge {pid}")
    for pid in [5001, 5002, 5010, 5011, 5012, 5020, 5030, 5040, 5041, 5042]:
        users = [r[0] for r in posts if r[4] == pid]
        allowed = set()
        if pid == 5001:
            allowed = {5002, 5030}
        elif pid == 5002:
            allowed = {5001}
        elif pid == 5010:
            allowed = {5012}
        elif pid == 5011:
            allowed = {5010}
        elif pid == 5012:
            allowed = {5011}
        elif pid == 5020:
            allowed = {5020}
        elif pid == 5040:
            allowed = {5041}
        elif pid == 5020:
            allowed = {5020}
        elif pid == 5041:
            allowed = {5040, 5042}
        need(set(users) == allowed, f"special parent {pid} referenced by {sorted(users)}, expected {sorted(allowed)}")
    need(len(cohorts["deleted_ids"]) == 200, "deleted post count")
    need(len(cohorts["empty_body_posts"]) == 25, "empty body posts")
    need(len(cohorts["deleted_author_posts"]) == 22, "deleted-author posts")
    need(len(cohorts["anonymized_author_posts"]) == 24, "anonymized-author posts")
    need(len(cohorts["dangling_posts"]) == 40, "dangling posts")
    need(len(cohorts["reply_to_deleted_posts"]) == 30, "replies to deleted posts")
    for pid in cohorts["empty_body_posts"]:
        row = next(r for r in posts if r[0] == pid)
        need(row[11] is None and row[2].strip() == "" and row[2] != "", f"empty body tombstone {pid}")
    reply_ratio = sum(1 for r in posts if r[4] is not None) / len(posts)
    need(0.33 <= reply_ratio <= 0.40, f"reply ratio {reply_ratio:.3f}")

    # visibility variants present
    vis = Counter(r[3] for r in posts)
    need(vis["Public "] == 60 and vis["unlisted"] == 25 and vis["FOLLOWERS"] == 20
         and vis["friends"] == 15 and vis[""] == 10, f"visibility counts {dict(vis)}")

    # revisions
    per_post = Counter(r[1] for r in revisions)
    need(len(per_post) == N_REVISION_POSTS, f"revision posts {len(per_post)}")
    need(all(1 <= n <= 5 for n in per_post.values()), "revisions per post 1..5")
    by_id = {r[0]: r for r in posts}
    for rid, pid, rbody, editor, created, tz in revisions:
        need(editor is None or 1 <= editor <= N_MEMBERS, f"revision {rid} editor")
        need(tz == by_id[pid][8], f"revision {rid} tz differs from post tz")
        c = parse_naive(created)
        need(parse_naive(by_id[pid][7]) < c <= parse_naive(by_id[pid][9]), f"revision {rid} timestamp outside post window")
    for pid in rev_meta["equal_latest_posts"]:
        rows = sorted((r for r in revisions if r[1] == pid), key=lambda r: (r[4], r[0]))
        need(rows[-1][2] == by_id[pid][2], f"equal-latest post {pid} latest revision differs")
    for pid in rev_meta["differing_latest_posts"]:
        rows = sorted((r for r in revisions if r[1] == pid), key=lambda r: (r[4], r[0]))
        need(rows[-1][2] != by_id[pid][2], f"differing post {pid} latest revision unexpectedly equal")
    need(len(revisions) == sum(per_post.values()), "revision ids assigned")

    # likes / follows
    need(len(likes) == N_LIKES and [r[0] for r in likes] == list(range(1, N_LIKES + 1)), "like ids")
    need(all(1 <= r[1] <= N_MEMBERS and r[2] in ALL_POST_IDS for r in likes), "like refs")
    seen = Counter((r[1], r[2]) for r in likes)
    dups = [k for k, n in seen.items() if n > 1]
    need(len(dups) == LIKE_DUP_PAIRS, f"duplicate like pairs {len(dups)}")
    del_set = set(cohorts["deleted_ids"])
    need(sum(1 for r in likes if r[2] in del_set) >= 300, "likes on deleted posts")
    need(len(follows) == N_FOLLOWS and [r[0] for r in follows] == list(range(1, N_FOLLOWS + 1)), "follow ids")
    need(all(1 <= r[1] <= N_MEMBERS and 1 <= r[2] <= N_MEMBERS and r[1] != r[2] for r in follows), "follow refs")
    fseen = Counter((r[1], r[2]) for r in follows)
    need(sum(1 for n in fseen.values() if n > 1) == FOLLOW_DUP_PAIRS, "duplicate follow pairs")

    # dangling parents are 40 distinct ids in 990001..990040
    need(sorted(set(r[4] for r in posts if r[4] is not None and r[4] >= 990000)) == cohorts["dangling_parents"], "dangling parent ids")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Generate the deterministic Quillharbor legacy seed.")
    parser.add_argument("--check", action="store_true", help="only verify that the files on disk match a fresh generation")
    parser.add_argument("--write-edge", action="store_true", help="also rewrite edge_cases.json (implied without --check)")
    args = parser.parse_args(argv)

    sql, edge = build_all()
    sql_bytes = sql.encode("utf-8")
    digest = hashlib.sha256(sql_bytes).hexdigest()
    edge_text = json.dumps(edge, indent=1, ensure_ascii=False) + "\n"

    if args.check:
        if not OUT_SQL.exists() or OUT_SQL.read_bytes() != sql_bytes:
            print("legacy.sql does not match a fresh generation")
            return 1
        if not OUT_EDGE.exists() or OUT_EDGE.read_text(encoding="utf-8") != edge_text:
            print("edge_cases.json does not match a fresh generation")
            return 1
        print("OK", digest, len(sql_bytes))
        return 0

    OUT_SQL.write_bytes(sql_bytes)
    OUT_EDGE.write_bytes(edge_text.encode("utf-8"))
    print("wrote", OUT_SQL.name, len(sql_bytes), "bytes", digest)
    print("wrote", OUT_EDGE.name, len(edge_text.encode("utf-8")), "bytes")
    print("counts", json.dumps(edge["counts"], sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
