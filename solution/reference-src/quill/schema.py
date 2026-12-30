"""Target schema (PostgreSQL 16)."""
import psycopg

DDL = [
    """CREATE TABLE IF NOT EXISTS members (
        id bigint PRIMARY KEY,
        handle text NOT NULL UNIQUE,
        display_name text NOT NULL,
        bio text NOT NULL,
        status text NOT NULL CHECK (status IN ('active','suspended','anonymized','deleted')),
        joined_at timestamptz NOT NULL,
        origin text NOT NULL CHECK (origin IN ('legacy','target')),
        digest text NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS posts (
        id bigint PRIMARY KEY,
        author_id bigint NOT NULL REFERENCES members(id),
        body text NOT NULL,
        visibility text NOT NULL CHECK (visibility IN ('public','followers','private')),
        raw_parent_id bigint,
        effective_parent_id bigint,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        deleted_at timestamptz,
        state text NOT NULL CHECK (state IN ('visible','deleted')),
        client text NOT NULL,
        lang text NOT NULL,
        crossposts jsonb NOT NULL DEFAULT '[]'::jsonb,
        tags jsonb NOT NULL DEFAULT '[]'::jsonb,
        explicit_tags jsonb NOT NULL DEFAULT '[]'::jsonb,
        mentions jsonb NOT NULL DEFAULT '[]'::jsonb,
        version integer NOT NULL,
        revision_count integer NOT NULL DEFAULT 1,
        origin text NOT NULL CHECK (origin IN ('legacy','target')),
        digest text NOT NULL,
        reply_count integer NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS posts_order ON posts (created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS posts_ep ON posts (effective_parent_id)",
    "CREATE INDEX IF NOT EXISTS posts_author ON posts (author_id, created_at DESC, id DESC)",
    """CREATE TABLE IF NOT EXISTS post_revisions (
        post_id bigint NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
        number integer NOT NULL,
        body text NOT NULL,
        created_at timestamptz NOT NULL,
        origin text NOT NULL CHECK (origin IN ('legacy','derived','target')),
        legacy_revision_id bigint,
        PRIMARY KEY (post_id, number))""",
    "CREATE INDEX IF NOT EXISTS post_revisions_legacy ON post_revisions (legacy_revision_id)",
    """CREATE TABLE IF NOT EXISTS likes (
        post_id bigint NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
        user_id bigint NOT NULL,
        created_at timestamptz NOT NULL,
        origin text NOT NULL CHECK (origin IN ('legacy','target')),
        PRIMARY KEY (post_id, user_id))""",
    """CREATE TABLE IF NOT EXISTS follows (
        follower_id bigint NOT NULL,
        followee_id bigint NOT NULL,
        created_at timestamptz NOT NULL,
        origin text NOT NULL CHECK (origin IN ('legacy','target')),
        PRIMARY KEY (follower_id, followee_id))""",
    """CREATE TABLE IF NOT EXISTS idempotency (
        user_id bigint NOT NULL,
        key text NOT NULL,
        post_id bigint NOT NULL,
        created_at timestamptz NOT NULL,
        PRIMARY KEY (user_id, key))""",
        """CREATE TABLE IF NOT EXISTS backfill_progress (
        source text PRIMARY KEY,
        cursor_offset bigint NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS backfill_ops (
        kind text NOT NULL,
        key jsonb NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS migration_state (
        id integer PRIMARY KEY CHECK (id = 1),
        mode text NOT NULL CHECK (mode IN ('dual','target','rollback')),
        reconcile_ok boolean NOT NULL DEFAULT false,
        backfill_complete boolean NOT NULL DEFAULT false)""",
]


def ensure(conn):
    with conn.cursor() as cur:
        for stmt in DDL:
            cur.execute(stmt)
        cur.execute("INSERT INTO migration_state (id, mode, reconcile_ok, backfill_complete) "
                    "VALUES (1, 'dual', false, false) ON CONFLICT (id) DO NOTHING")
    conn.commit()


def reset(conn):
    old = conn.autocommit
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA public CASCADE")
        cur.execute("CREATE SCHEMA public")
    conn.autocommit = old
    ensure(conn)
