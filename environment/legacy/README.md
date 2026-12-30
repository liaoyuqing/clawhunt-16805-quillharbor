# Quillharbor -- the legacy application (frozen)

This directory is a frozen record of the old PHP/MySQL application. Nothing here
runs: the harness never executes `lib.php` or `index.php`, it only loads
`environment/seed/legacy.sql` into the `legacy` MySQL 8 database. Files:

| file | what it is |
| --- | --- |
| `schema.sql` | the exact MySQL 8 DDL (`utf8mb4` / `utf8mb4_0900_bin`, InnoDB) |
| `lib.php` | the old data-access helpers: time handling, `meta` serialization, tag splitting, the writers |
| `index.php` | the old front controller and its route table |

All rows in the seed database are synthetic. Addresses only ever use the
reserved `quillharbor.invalid` domain and are never real people or brands.

## Tables

`members(id, handle, display_name, bio, status, joined_at, tz, email, rev, updated_at)`,
`posts(id, author_id, body, visibility, parent_id, tags, meta, created_at, tz, updated_at, rev, deleted_at)`,
`post_revisions(id, post_id, body, edited_by, created_at, tz)`,
`likes(id, user_id, post_id, created_at, tz)`,
`follows(id, follower_id, followee_id, created_at, tz)`.

There are no foreign keys and no unique keys other than the primary keys: the old
code trusted the browser and never enforced referential or uniqueness rules.

## Conventions of the old application

These are the conventions the canonical backend has to interpret.

### Revisions and `rev`

- Every member or post mutation bumps `rev` and rewrites `updated_at`.
- An edit inserts a row into `post_revisions` and updates `posts.body`;
  `posts.rev` is incremented in the same transaction.
- A delete is soft: `posts.deleted_at` is set (and `rev`/`updated_at` bumped).
  The body is left in place, so a deleted post's last body is still in `posts`.
- `posts.rev` therefore counts edits; `post_revisions` keeps the bodies, and the
  newest revision may or may not equal the current `posts.body`.

### Append-only `likes` and `follows`

- Both tables are append-only. The old code never checked for an existing row
  before inserting, and the schema has no unique key to stop it, so the same
  `(user_id, post_id)` or `(follower_id, followee_id)` pair can appear several
  times. Counters read with `COUNT(*)`, so duplicates inflated the numbers.
- Likes survive the deletion of their post.
- The seed contains no self-follows.

### `posts.tags`

- A free-text form field: a comma separated string such as `craft, Writing,#2024`.
- The old code split on commas, trimmed nothing consistently, kept `#` prefixes,
  case differences, duplicates, non-tag words and empty entries.

### `posts.meta`

- A PHP-serialized array written by the web client, normally
  `a:3:{s:6:"client";s:6:"iphone";s:4:"lang";s:2:"en";s:10:"crossposts";a:1:{i:0;s:8:"Birdnest";}}`
  with keys `client`, `lang` and `crossposts`.
- It can be empty, truncated, or a non-array scalar. String lengths inside the
  serialization count **bytes**, not characters.

### Timestamps and zones

- Every timestamp column is a local wall-clock string `YYYY-MM-DD HH:MM:SS`,
  stored in a VARCHAR, interpreted in the IANA zone named by the row's `tz`
  column (`posts.tz` applies to `posts.created_at`, `updated_at` and
  `deleted_at`; `members.tz` to `joined_at`; revisions, likes and follows carry
  their own `tz`).
- `tz` may be empty or an unknown zone name. Both mean UTC to a reader.
- Local times inside a daylight-saving gap or repeated by a fall-back are stored
  verbatim, exactly as the browser sent them.
- No conversion is ever done by the old code: it prints the string and appends
  the zone label.

### PII

- `members.email` is personal data. It must never reach the canonical
  PostgreSQL database in any form.

### Statuses

- `members.status` is one of `active`, `suspended`, `anonymized`, `deleted`
  (stored lowercase in the seed).
- `anonymized` and `deleted` members keep the handle and bio they were created
  with; the canonical backend replaces both.

