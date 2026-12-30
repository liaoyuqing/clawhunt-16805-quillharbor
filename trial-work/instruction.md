# Quillharbor: migrate a legacy social-content community onto a canonical PostgreSQL backend

Quillharbor is a fictional microblogging community for craft writers. Its legacy
PHP/MySQL application is frozen under `environment/legacy/`: a wide `posts` table,
PHP-serialized `meta` blobs, comma-separated tags, local wall-clock timestamps,
duplicate like/follow rows and epoched edits. The business is moving to a canonical
PostgreSQL backend without a maintenance window. You build that backend and its
migration tooling.

## What you get

- `environment/legacy/`: the frozen legacy reference (`schema.sql`, `index.php`,
  `README.md`). It documents how the old application wrote rows; you never run it.
- `environment/seed/legacy.sql`: deterministic synthetic dataset for the MySQL
  `legacy` database. Compose loads it on first boot; the harness reloads it before
  every check group.
- `environment/compose.yaml`: `mysql` 8.0 (`legacy`), `postgres` 16 (`quillharbor`),
  `api` (built from `environment/api`, the directory you edit), and `grader`. The
  network is internal: containers can reach each other by service name and nothing
  else. No internet access is available at run time.
- `environment/api/quill/`: starter skeleton. It boots, answers `GET /healthz`, and
  answers `501 not_implemented` for everything else. Implement the service there;
  you may add modules under `environment/api/quill/`. Installed dependencies are
  listed in `environment/api/requirements.txt`; do not add third-party packages.
- `environment/api/requirements.txt` pins `psycopg[binary]`, `pymysql` and `tzdata`.
  The image is `quillharbor/api:local`; compose mounts your `quill` directory over
  `/app/quill` so edits take effect after `docker compose restart api`.

Do not edit `checks/`, `environment/seed/`, `environment/legacy/`,
`environment/compose.yaml`, `task.toml` or this file. The harness grades the
`environment/api/quill` tree with its own MySQL seed reload, admin reset and
HTTP checks. Everything is synthetic; never embed real data or credentials.

## Running

From the repository root, with Docker and the compose plugin available:

```bash
bash ops/build-images.sh        # one-time, needs network: builds api and grader images
docker compose -f environment/compose.yaml -p quillharbor up -d --wait mysql postgres api
curl -s http://api:8080/healthz # from inside the network, e.g. docker compose exec grader ...
```

`docker compose exec api python -c "..."` is a convenient way to probe the service.
The grader runs as `docker compose exec -T grader python /checks/grade.py`; it is
not part of your deliverable and is not visible to you (the harness mounts it).
Service-to-service URLs and credentials are given by the environment variables in
`environment/compose.yaml` (`PG_*`, `LEGACY_MYSQL_*`, `QH_ADMIN_TOKEN`, `QH_PORT`).

## Legacy source (MySQL database `legacy`)

See `environment/legacy/schema.sql` for the exact DDL. Tables: `members(id,
handle, display_name, bio, status, joined_at, tz, email, rev, updated_at)`,
`posts(id, author_id, body, visibility, parent_id, tags, meta, created_at, tz,
updated_at, rev, deleted_at)`, `post_revisions(id, post_id, body, edited_by,
created_at, tz)`, `likes(id, user_id, post_id, created_at, tz)`, `follows(id,
follower_id, followee_id, created_at, tz)`.

Conventions of the old application (also in `environment/legacy/README.md`):

- Every member/post mutation bumps `rev` and rewrites `updated_at`. Edits insert
  a `post_revisions` row and update `posts.body`. Deletes set `deleted_at`.
- `likes` and `follows` are append-only; the old code never checked duplicates, so
  the same pair can appear several times.
- `posts.tags` is a comma-separated string typed into a web form; `posts.meta` is
  a PHP-serialized array (may be truncated or otherwise malformed).
- All timestamp columns are local wall-clock strings `YYYY-MM-DD HH:MM:SS` in the
  IANA zone named by the row's `tz` column. `tz` may be empty or unknown.
- `members.email` is PII and must never reach PostgreSQL in any form.
- Member `status` is one of `active`, `suspended`, `anonymized`, `deleted`.

## Canonical model

This section is normative. The grader computes expectations from the same rules
with an independent implementation.

### Time

A legacy timestamp is interpreted in its row's `tz` zone and stored as an instant.
An empty or unknown zone means UTC. For an ambiguous local time (fall-back) use
the earlier instant (the offset in effect before the transition); for a local
time inside a spring-forward gap use the offset in effect before the gap. The
API always returns UTC as `YYYY-MM-DDTHH:MM:SSZ` (seconds precision).

### Members

- `handle`: NFKC, then ASCII lowercase, strip surrounding whitespace, remove every
  character outside `[a-z0-9_]`, truncate to 30 characters. Empty result becomes
  `user_<id>` (and also when the status is `active` or `suspended` and the result
  is empty). Collisions are resolved for `active`/`suspended` members in ascending
  `id` order: keep the candidate for the first member, and for every later member
  whose candidate is already taken append `_<id>` (truncating the base to 30
  characters in total); if that is still taken append `_<k>` with the smallest
  `k >= 2` that is free, again keeping the total length at most 30.
- `anonymized` and `deleted` members get the handle `former_<id>`, the display
  name `Former member` and an empty bio; their original handle takes part in no
  collision, and their stored email is discarded.
- `status`: trimmed and lowercased; anything not in the four known values is
  `active`.
- `display_name`: NFC, whitespace runs collapsed to one space, trimmed; empty
  becomes the canonical handle (or `Former member` for anonymized/deleted).
- `bio`: NFKC, CRLF/CR to LF, trimmed.
- `joined_at`: converted per Time.
- `email`: never stored.

### Posts

- `body`: NFC; CRLF and lone CR become LF; trailing spaces/tabs are removed from
  every line; the whole string is trimmed. A body that is empty after this is a
  tombstone (same as a deleted post).
- `visibility`: trimmed and lowercased; `public` stays `public`, `followers` stays
  `followers`, `unlisted` becomes `public`, `private` stays `private`, anything
  else becomes `private`.
- A post is a **tombstone** when `deleted_at` is not null, or its author has status
  `deleted`, or its canonical body is empty. Tombstones are kept only as structure;
  they never appear in any API response.
- `meta`: PHP-serialize decoding of an array. Keys: `client` (string; trimmed and
  lowercased; empty or absent becomes `unknown`; truncate to 32 characters), `lang`
  (string; trimmed and lowercased; must match `^[a-z]{2,3}(-[a-z0-9]{2,8})*$`,
  otherwise `und`), `crossposts` (list of strings, each trimmed, empties dropped,
  duplicates dropped keeping first occurrence, at most 5). A malformed, truncated
  or non-array meta yields `client=unknown`, `lang=und`, `crossposts=[]`. String
  lengths inside PHP serialization count bytes, not characters.
- `tags`: the union of (a) `posts.tags` split on commas and (b) hashtags in the
  canonical body, in that order. Normalize each candidate with NFKC, lowercase,
  strip a leading `#`, remove characters outside `[a-z0-9_]`; keep only values
  matching `^[a-z][a-z0-9_]{0,29}$`; drop duplicates keeping the first occurrence;
  keep at most 10. Hashtags are only recognised outside fenced code blocks
  (triple backticks) and outside inline code spans (single backticks): a `#` must
  not be preceded by `[A-Za-z0-9_#]` and is followed by 1-30 letters/digits/
  underscores. The post view lists the resulting tags sorted ascending.
- `mentions`: `@name` in the canonical body outside code blocks and inline code
  spans, where `name` is 1-30 `[A-Za-z0-9_]` characters and the `@` is not preceded
  by `[A-Za-z0-9_@]`. The name is lowercased and kept only when it equals the
  canonical handle of a member with status `active` or `suspended`. Deduplicated;
  the post view lists them sorted ascending.
- `effective parent`: build the raw parent graph over all posts, tombstones
  included; a raw parent that is null or missing from the table ends the chain. For
  every cycle in the raw graph, remove the outgoing parent edge of the smallest id
  in that cycle. Then for a non-tombstone post `p`, its effective parent is the
  first ancestor reached by repeatedly following the (possibly removed) parent edge
  while the current node is a tombstone or missing; the first non-tombstone
  ancestor is the effective parent, or null when the chain ends. Tombstones have
  no effective parent.
- `reply_count` of a non-tombstone post: the number of non-tombstone posts whose
  effective parent is that post. `like_count`: the number of distinct users with a
  like on the post.
- revisions: the post's `post_revisions` rows ordered by (converted `created_at`,
  `id`) ascending, with canonical bodies; then, when there is no revision yet or
  the last revision's canonical body differs from the canonical post body, one more
  revision with the canonical body and `created_at` equal to the post's converted
  `updated_at`. Revisions are numbered from 1 in that order. `edited` is true iff
  there is more than one revision.
- `version` of a migrated or dual-written post equals the legacy `rev`. In target
  mode an edit or delete increments `version` by one and sets `updated_at` to the
  server's UTC time.
- `created_at`/`updated_at` come from the converted legacy columns.

### Likes, follows, counts

- A like is the pair (post, user); duplicates collapse. A follow is the pair
  (follower, followee); duplicates collapse. Rows referencing unknown members or
  posts still count for the derived numbers only if both sides can be shown; keep
  the pair for counting and skip it when a member/post is missing from the target.
- User stats: `post_count` = non-tombstone posts by the user with no effective
  parent; `reply_count` = non-tombstone posts by the user with an effective parent;
  `follower_count` = distinct followers; `following_count` = distinct followees.
  A user object exists for anonymized/deleted members under `former_<id>`.

## Target PostgreSQL schema (normative)

The grader reads these tables directly (extra columns are allowed; column names are
required). JSON columns hold JSON arrays of strings. Timestamps are timestamptz.

- `members`: id bigint PK, handle text unique, display_name text, bio text, status text,
  joined_at timestamptz, origin text (legacy|target)
- `posts`: id bigint PK, author_id bigint, body text, visibility text,
  raw_parent_id bigint null, effective_parent_id bigint null, created_at timestamptz,
  updated_at timestamptz, deleted_at timestamptz null, state text (visible|deleted),
  client text, lang text, crossposts jsonb, tags jsonb, mentions jsonb, version int,
  revision_count int, reply_count int, origin text
- `post_revisions`: post_id bigint, number int, body text, created_at timestamptz,
  origin text (legacy|derived|target), legacy_revision_id bigint null; PK (post_id, number)
- `likes`: post_id bigint, user_id bigint, created_at timestamptz, origin text;
  PK (post_id, user_id)
- `follows`: follower_id bigint, followee_id bigint, created_at timestamptz, origin text;
  PK (follower_id, followee_id)

`origin` is `legacy` for rows derived from the legacy database and `target` for rows
created through the API in target mode. `state` is `deleted` for tombstones.

## HTTP API (target service, port 8080)

All request and response bodies are UTF-8 JSON. Error responses are
`{"error":{"code":"<code>","message":"<text>"}}` with the status codes below.
Unknown query parameters and unknown JSON keys are ignored.

### Identity

- Writes require `X-User-Id: <member id>`. Missing, non-numeric or unknown ids fail
  with `401` code `unknown_user`.
- A caller whose status is `anonymized` or `deleted` fails with `401` code
  `inactive_user` on every `/api/` request (reads included).
- A caller whose status is `suspended` may read, but every write fails with `403`
  code `account_suspended`.
- Reads accept an anonymous caller. If an `X-User-Id` header is present it is
  validated the same way and used as the viewer; an anonymous caller sees only
  `public` posts. `GET /api/timelines/home` requires a caller (`401`).
- Admin routes under `/api/admin/` require `X-Admin-Token` equal to `QH_ADMIN_TOKEN`;
  otherwise `401` code `admin_unauthorized`. They use no `X-User-Id`.

### Write gate

While the migration mode is `rollback`, every non-GET request under `/api/` except
`/api/admin/*` is rejected with `503` code `rolled_back`. GET requests are unaffected.

### Views

`post view`:

```json
{"id": 12, "author": {"id": 7, "handle": "mira_sol", "display_name": "Mira Sol", "status": "active"},
 "body": "...", "visibility": "public", "parent_id": null,
 "created_at": "2024-03-10T10:30:00Z", "updated_at": "2024-03-10T10:30:00Z",
 "version": 1, "tags": ["craft"], "mentions": ["wren_quill"],
 "client": "iphone", "lang": "en", "crossposts": ["Birdnest"],
 "like_count": 3, "reply_count": 1, "edited": false}
```

`author` is the canonical member object; `parent_id` is the effective parent id or
null. `post view` is returned by every endpoint that returns a post, including
`GET /api/posts/{id}`, timelines and the reply list.

`user view`:

```json
{"id": 7, "handle": "mira_sol", "display_name": "Mira Sol", "bio": "...",
 "status": "active", "joined_at": "2019-05-01T12:00:00Z",
 "stats": {"post_count": 4, "reply_count": 2, "follower_count": 10, "following_count": 4}}
```

### Read endpoints

Visibility (viewer is the authenticated caller, if any): a post is readable when it
is not a tombstone and (visibility is `public`, or the viewer is the author, or
visibility is `followers` and the viewer follows the author). `private` posts are
readable only by the author. Any unreadable post or unknown post is `404` code
`not_found`.

- `GET /healthz` → `200 {"status":"ok","write_mode":"dual"|"target"|"rollback"}`.
- `GET /api/users/{handle}` → `200` user view, or `404` when no member has that
  canonical handle. Uses the canonical handle (so anonymized/deleted members are
  found as `former_<id>`).
- `GET /api/posts/{id}` → `200` post view, or `404` when missing, a tombstone or
  not readable.
- `GET /api/posts/{id}/revisions` → `200 {"post_id":id,"items":[{"number":1,"body":"...",
  "created_at":"..."}]}`, readable-gated like the post, numbers ascending.
- `GET /api/posts/{id}/replies` → `200 {"items":[post view],"next_cursor":...}`:
  readable-gated like the post; direct children by effective parent, readable by
  the viewer, ordered by `created_at` ascending then `id` ascending.
- `GET /api/timelines/public` → `200` page of post views: non-tombstone posts with
  no effective parent, `visibility=public`, ordered `created_at` descending then
  `id` descending. Anonymous and any viewer get the same list.
- `GET /api/timelines/home` → `200` page: caller required; non-tombstone posts by
  the caller (any visibility) or by members the caller follows (`public` and
  `followers` only), ordered `created_at` descending then `id` descending.
- `GET /api/users/{handle}/posts` → `200` page of the user's readable non-tombstone
  posts (top-level and replies), descending order. Unknown handle → `404`.
- `GET /api/tags/{tag}/posts` → `200` page of non-tombstone `public` posts carrying
  the normalized tag, descending order. The path tag is normalized with the tag
  rule (NFKC, lowercase, strip a leading `#`, remove characters outside
  `[a-z0-9_]`); a value not matching `^[a-z][a-z0-9_]{0,29}$` → `400` code
  `invalid_tag`.

Pagination (all list endpoints):

- `limit` is optional, default 20. When present it must be a base-10 integer
  between 1 and 50 inclusive, otherwise `400` code `invalid_limit`.
- `cursor` is optional and opaque: it is exactly a `next_cursor` value returned by
  the same endpoint kind (any list endpoint may accept any cursor produced for the
  same ordering). A malformed value → `400` code `invalid_cursor`.
- Response shape: `{"items":[...],"next_cursor":"<opaque>"|null}`. `next_cursor` is
  null exactly when no further item exists; otherwise the next page starting after
  the last returned item's ordering key must not repeat or skip items even when
  many items share one `created_at`. Cursors remain valid while other posts are
  created or deleted.

### Write endpoints

All write responses use the target state. A body that is not valid JSON or not a
JSON object (when a body is required) → `400` code `invalid_request`.

- `POST /api/posts` (caller). Body `{"body":str,"visibility":str?="public",
  "parent_id":int?,"tags":[str]?}`. Canonicalize the body with the post rules; an
  empty or more than 5000-code-point result → `400` code `invalid_body`. A
  `visibility` that is not one of `public`, `followers`, `private` after trim/
  lowercase → `400` code `invalid_visibility` (the legacy remapping does not apply
  to new writes). `parent_id`, when present, must be a readable non-tombstone post
  → otherwise `404` code `not_found`; the new post's effective parent is that
  post. `tags`, when present, must be a list of strings (else `400` code
  `invalid_request`); each entry is normalized like a legacy tag candidate,
  invalid entries are dropped, duplicates dropped, at most 10 kept in order, and
  that list becomes the post's explicit tag list (its hashtags are added by the
  union rule). `mentions` are derived from the body. Success → `201` post view.
  Optional header `Idempotency-Key` (1-128 characters, else `400` code
  `invalid_request`): the first successful create by that caller with that key
  returns `201`; a repeat with the same caller and key must not create another post
  and returns `200` with the post view of the original post (or `404` if it has
  since been deleted). A concurrent repeat creates exactly one post.
- `PATCH /api/posts/{id}` (author only). Body `{"body":str,"expected_version":int?}`.
  Not the author → `403` code `forbidden`; unreadable/missing/tombstone → `404`;
  invalid body → `400` code `invalid_body`. When `expected_version` is present and
  differs from the post's current `version` → `409` code `version_conflict`.
  Success: body replaced, a revision appended (the previous revision list stays
  intact), `version` incremented by one, `updated_at` set to now, tags and mentions
  recomputed from the new body and the explicit tag list. `200` post view. An
  edit may target a post with the same body (still a new revision). Concurrent
  edits with the same `expected_version` produce one success and `409` for the rest.
- `DELETE /api/posts/{id}` (author only). Not the author → `403`; missing → `404`.
  Success: the post becomes a tombstone (body no longer returned anywhere, its
  revisions/replies endpoints answer `404`, its likes remain but count nowhere),
  children are re-parented by the effective-parent rule, and reply counts are
  updated. Deleting an already deleted post by its author → `200` idempotently.
  Response `200 {"deleted":true,"post_id":id}`.
- `POST /api/posts/{id}/likes` (caller). The post must be readable (else `404`).
  First like → `201 {"post_id":id,"liked":true,"like_count":n}`; a repeat → `200`
  with the same shape and the same count. `like_count` is the post's distinct-like
  count after the operation. Concurrent likes by one user create exactly one like.
- `DELETE /api/posts/{id}/likes` (caller). Unreadable post → `404`. Removes the
  caller's like if present; `200 {"post_id":id,"liked":false,"like_count":n}`
  either way.
- `POST /api/users/{handle}/follow` (caller). Unknown handle → `404`; following
  yourself → `400` code `self_follow`. First follow → `201
  {"following":true,"follower_count":n}`; repeat → `200` same shape. `follower_count`
  is the target's distinct follower count after the operation.
- `DELETE /api/users/{handle}/follow` (caller). Unknown handle → `404`; following
  yourself → `400` code `self_follow`. Removes the edge if present; `200
  {"following":false,"follower_count":n}` either way.

## Migration control

Migration state is persisted in PostgreSQL (it survives api restarts) and starts
as `mode=dual`, empty target, no progress. Admin routes:

- `POST /api/admin/reset` (body ignored) → `200 {"ok":true}`. Drops every target
  object, recreates the schema, clears all target data, progress and mode (`dual`).
  The service must serve requests immediately afterwards. The harness calls it
  before every check group.
- `POST /api/admin/migration/backfill` body `{"batch":N}` (optional; default 500;
  must be an integer 1..5000, else `400` code `invalid_request`) → `200
  {"ok":true,"complete":bool,"processed":{"members":n,"posts":n,"likes":n,"follows":n},
  "remaining":{"members":n,"posts":n,"likes":n,"follows":n}}`. Copies at most `N`
  legacy rows per source table in this invocation and returns. Progress is
  checkpointed in PostgreSQL; calling it again resumes. `complete` is true only
  when a full scan of every source table found nothing left to create, update or
  remove (so after a completed run a further call with a small batch keeps
  `complete=true` and changes nothing). When `complete` is true every `remaining`
  value is 0. Refused with `409` code `rolled_back` while mode is `rollback`.
  Concurrent invocations must not corrupt data.
- `POST /api/admin/migration/reconcile` body `{}` → `200 {"ok":bool,
  "checked":{"members":n,"posts":n,"likes":n,"follows":n},"mismatches":[
  {"entity":"member"|"post"|"like"|"follow","key":"<string>","field":"<string>"}]}`.
  Compares every legacy-origin target record with the canonical image of the
  legacy rows: members, posts (all fields, bodies, timestamps, effective parent,
  reply count, like count, tags, mentions, client/lang/crossposts), revisions
  (including the derived current revision), likes and follows. `key` is the member
  or post id for members/posts and `"<user>:<post>"` / `"<follower>:<followee>"`
  for pairs; `field` names the first differing field, or `missing` / `unexpected`
  / `duplicate`. Rows that exist only in the target because they were created in
  `target` mode are ignored. `mismatches` is capped at 50 entries; `ok` is true
  iff there is none. Refused with `409` code `rolled_back` while mode is `rollback`.
- `POST /api/admin/migration/mode` body `{"mode":"dual"|"target"|"rollback"}` →
  `200 {"ok":true,"mode":"..."}`. Allowed transitions: `dual→target` (only when
  the last backfill reported `complete=true` and the most recent reconcile
  reported `ok=true`; otherwise `409` code `not_ready`), `dual→rollback`,
  `target→rollback`, `rollback→dual`. Setting the current mode again is a `200`
  no-op. Any other transition → `409` code `invalid_transition`. Invalid mode →
  `400` code `invalid_request`.
- `GET /api/admin/migration/status` → `200 {"mode":"...","backfill_complete":bool,
  "reconcile_ok":bool}`.

`reconcile_ok` is true only if the most recent reconcile said `ok=true` and no
backfill call has happened since; every backfill call (successful or not) clears
it. `backfill_complete` reflects the last completed full-scan verdict until a
backfill discovers a change.

### What backfill must produce

After repeated backfill calls until `complete=true`, the target must be the exact
canonical image of the legacy database described above: anonymized/deleted member
treatment, no emails, tombstones and effective parents, deduplicated likes and
follows with no legacy-origin pair absent from the legacy set, all revisions, tags,
mentions and derived counts. Legacy data can change while the migration is running
(the old application keeps writing): a changed row must be re-copied and a
removed like/follow pair must disappear from the legacy-origin target set on a
later backfill, even when `rev` did not change. Target-origin records (created by
API writes while mode is `target`) must never be modified or removed by backfill,
and backfill must leave counts that include them intact.

`rollback` is the emergency position: API writes are refused and legacy is
authoritative again. After `rollback→dual`, a backfill must bring every
legacy-origin record back to the legacy content (discarding target-mode edits and
target-mode revisions of legacy-origin posts) while keeping target-origin posts,
likes and follows. `set-mode target` then requires another complete backfill and a
reconcile with `ok=true`.

## Dual-write behaviour

While mode is `dual`, every accepted write must be applied to MySQL `legacy` as
well as to PostgreSQL, so that the legacy application and a later backfill agree:

- A created post is inserted into `legacy.posts` first (auto-increment id) and the
  target row uses that same id. Legacy values: canonical body, canonical
  visibility, `parent_id` = the effective parent, `tags` = the explicit tag list
  joined with commas, `meta` = PHP-serialized `{"client":"api","lang":"und",
  "crossposts":[]}`, `created_at`/`updated_at` = now in UTC, `tz=UTC`, `rev=1`,
  `deleted_at` null. The target view shows `client=api`, `lang=und`,
  `crossposts=[]`, `version=1`.
- An edit in `dual` mode updates the legacy row (body, `updated_at`, `rev+1`) and
  inserts a legacy `post_revisions` row (body, `edited_by`=author, `created_at`=now,
  `tz=UTC`); the target row follows the legacy state (`version`=new rev).
- A delete in `dual` mode sets legacy `deleted_at` and `updated_at` and bumps
  `rev`; the target row follows.
- A like in `dual` mode inserts a legacy `likes` row only when the like is new;
  removing a like deletes every legacy row for that pair. Unlikes/unfollows are
  idempotent and must not create rows.
- A follow in `dual` mode inserts a legacy `follows` row only when the edge is new;
  unfollow deletes every legacy row for that pair.
- While mode is `target`, no MySQL row may be created, changed or deleted by the
  API; new post ids continue above the highest existing post id. Likes, follows,
  replies and edits made in `target` mode exist only in PostgreSQL; a reconcile
  in `target` mode still returns `ok=true` as long as legacy-origin records match
  legacy.

MySQL writes must keep the legacy schema valid (no such thing as a unique key on
likes/follows) and use the connection settings from `LEGACY_MYSQL_*`. The `api`
service is multi-threaded: concurrent requests are real. Use PostgreSQL
uniqueness/constraints and short transactions or advisory locks so concurrent
duplicate writes collapse as specified.

## Deliverable and acceptance

Your edited `environment/api/quill/` tree plus the repository`docs/` you add is the
deliverable; the grader drives the live stack. It checks, against the real MySQL
and PostgreSQL containers: (1) canonical migration parity for members, posts,
revisions, tags, mentions, meta, timestamps and privacy; (2) visibility, timelines,
replies and cursor pagination; (3) read/write API semantics and dual-write effects
in the legacy database; (4) concurrency and idempotency; (5) incremental, resumable
backfill, reconcile drift detection, mode gating, rollback and cut-over behaviour.

Keep responses deterministic (ordering keys are total), never leak tombstones or
emails, and make `healthz` fast (the compose healthcheck calls it).

