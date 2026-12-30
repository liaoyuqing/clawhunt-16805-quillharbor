# Quillharbor architecture

## Runtime topology

Four containers on an internal bridge network:

- `mysql` (mysql:8.0) holds the frozen legacy database `legacy`.
- `postgres` (postgres:16) holds the target database `quillharbor`.
- `api` (python:3.11-slim + psycopg/PyMySQL/tzdata) is the service under test;
  `environment/api/quill` is bind-mounted read-only at `/app/quill`.
- `grader` (python:3.11-slim + same drivers) mounts `checks/`, `seed/` and
  `evidence/` and drives HTTP + direct SQL assertions. It is not visible to the
  solver in the evaluation harness.

## Code map (reference solution, solution/reference-src/quill)

| Module | Role |
| --- | --- |
| `canon.py` | pure canonicalisation: text, time, PHP-serialized meta, tags, mentions |
| `model.py` | builds canonical member/post/like/follow records from legacy rows; effective-parent graph with cycle breaking |
| `schema.py` | target DDL and admin reset |
| `store.py` | views, visibility, cursors, pagination |
| `writes.py` | target mutations with dual-write into MySQL in dual mode |
| `legacy.py` | the MySQL statements used by dual mode |
| `backfill.py` | full-snapshot diff, batch application, complete verdict |
| `reconcile.py` | canonical comparison and mismatch report |
| `app.py` | HTTP routing, identity, write gate, admin routes |
| `replies.py`, `revisions.py` | listing helpers |
| `config.py`, `db.py`, `errors.py` | environment, drivers, ApiError |

## Migration state machine

`dual -> target` (needs complete backfill + ok reconcile), `dual -> rollback`,
`target -> rollback`, `rollback -> dual`; every other transition is 409
`invalid_transition`. In `rollback` every non-GET `/api/` request except admin
returns 503 `rolled_back`. `backfill` and `reconcile` are refused in `rollback`.

## Data model

`members`, `posts`, `post_revisions`, `likes`, `follows`, `idempotency`,
`backfill_ops`, `migration_state`. `origin` on members/posts/likes/follows marks
whether a row came from legacy or was created in target mode; backfill never
edits or removes target-origin rows. Revisions carry their own origin
(`legacy`, `derived`, `target`) and legacy revision id.
