# Quillharbor target service — implementation notes

## Layout

- `environment/api/quill/canon.py` — pure canonicalisation rules (no I/O):
  NFKC/NFC text rules, wall-clock to UTC conversion (`fold=0` gives the
  pre-transition offset for both fall-back ambiguity and spring-forward gaps),
  a byte-length-aware PHP `serialize` unserializer, tag/mention extraction that
  skips fenced code blocks and inline code spans, handle collision resolution.
- `environment/api/quill/store.py` — PostgreSQL schema, MySQL legacy reader,
  the canonical "expected image" builder, post-graph derivation (effective
  parent, cycle breaking, reply counts), diffing for resumable backfill and the
  reconcile report, migration state (`mode`, `backfill_complete`,
  `reconcile_ok`) and admin operations.
- `environment/api/quill/app.py` — stdlib `ThreadingHTTPServer` routing,
  identity/write-gate checks, views, pagination, writes and dual-write.

## Model

- Target tables: `members`, `posts`, `post_revisions`, `likes`, `follows`,
  `qh_state` (migration state), `qh_idempotency`. Every target row carries an
  `origin` (`legacy` for rows that mirror MySQL, `target` for rows born in
  target mode). Backfill and reconcile only look at `origin='legacy'` rows for
  the legacy comparison, so target-origin records are never modified or removed.
- Posts store both the raw `parent_id` and the derived `effective_parent_id`,
  `tombstone`, `reply_count`, `like_count`, `tags` and `mentions`. The graph is
  derived from the whole canonical image after every batch; a cycle drops the
  outgoing edge of its smallest id.
- Revisions are numbered per post. A derived "current" revision is appended when
  the last legacy revision body differs from the canonical post body; it is
  tagged `kind='derived'` so a dual-mode edit can replace it with the real
  legacy revision.
- `members.email` is never selected, stored or returned.

## Backfill

`POST /api/admin/migration/backfill` loads the legacy tables, rebuilds the
expected canonical image (merged with target-origin rows), diffs it against the
current legacy-origin target rows, then applies at most `batch` operations per
source table inside one transaction under a PostgreSQL advisory lock.
`processed`/`remaining` are per-table operation counts; `complete` is true when
nothing is left to create, update or remove. The lock serialises concurrent
backfills and API writes.

## Dual write

While mode is `dual` every accepted write is mirrored to MySQL first (posts,
edits + revision rows, deletes, likes, follows) and the PostgreSQL row then
follows the legacy state; target-origin rows use `origin='target'` for rows
created in `target` mode. No MySQL statement runs in `target` mode.

## Mode control

`dual→target` requires `backfill_complete` and `reconcile_ok` from the latest
reconcile with no backfill since. `rollback` refuses writes (`503 rolled_back`)
and refuses backfill/reconcile (`409 rolled_back`).
