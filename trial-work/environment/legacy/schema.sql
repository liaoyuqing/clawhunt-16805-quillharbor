-- Quillharbor legacy schema (fictional, synthetic data only).
--
-- This is the exact MySQL 8 DDL of the old PHP application. It is frozen
-- reference material: the harness never executes this file. environment/seed/
-- generate_seed.py embeds the same CREATE TABLE statements inline in
-- environment/seed/legacy.sql (keep the two in sync).
--
-- Conventions (see README.md for the full story):
--   * every timestamp column is a LOCAL WALL-CLOCK string 'YYYY-MM-DD HH:MM:SS'
--     interpreted in the IANA zone named by the row's tz column;
--   * rev/updated_at are bumped on every mutation; edits append post_revisions;
--   * likes and follows are append-only and the old code never deduplicated;
--   * posts.tags is a comma separated form string, posts.meta is a
--     PHP-serialized array (possibly truncated or malformed);
--   * members.email is PII and must never be copied to the canonical store.
--
-- PostgreSQL canonicalisation rules are NOT expressed here on purpose: the
-- legacy side is as sloppy as it always was.

SET NAMES utf8mb4;

DROP TABLE IF EXISTS follows, likes, post_revisions, posts, members;

CREATE TABLE members (
    id BIGINT PRIMARY KEY,
    handle VARCHAR(64) NOT NULL,
    display_name VARCHAR(128) NOT NULL,
    bio TEXT NOT NULL,
    status VARCHAR(16) NOT NULL,
    joined_at VARCHAR(32) NOT NULL,
    tz VARCHAR(64) NOT NULL,
    email VARCHAR(255) NOT NULL,
    rev INT NOT NULL DEFAULT 1,
    updated_at VARCHAR(32) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

CREATE TABLE posts (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    author_id BIGINT NOT NULL,
    body MEDIUMTEXT NOT NULL,
    visibility VARCHAR(16) NOT NULL DEFAULT 'public',
    parent_id BIGINT NULL,
    tags VARCHAR(512) NOT NULL DEFAULT '',
    meta TEXT NOT NULL,
    created_at VARCHAR(32) NOT NULL,
    tz VARCHAR(64) NOT NULL,
    updated_at VARCHAR(32) NOT NULL,
    rev INT NOT NULL DEFAULT 1,
    deleted_at VARCHAR(32) NULL,
    KEY posts_author_id (author_id),
    KEY posts_updated_at (updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

CREATE TABLE post_revisions (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    post_id BIGINT NOT NULL,
    body MEDIUMTEXT NOT NULL,
    edited_by BIGINT NULL,
    created_at VARCHAR(32) NOT NULL,
    tz VARCHAR(64) NOT NULL,
    KEY post_revisions_post_id (post_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

CREATE TABLE likes (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    post_id BIGINT NOT NULL,
    created_at VARCHAR(32) NOT NULL,
    tz VARCHAR(64) NOT NULL,
    KEY likes_post_id (post_id),
    KEY likes_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

CREATE TABLE follows (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    follower_id BIGINT NOT NULL,
    followee_id BIGINT NOT NULL,
    created_at VARCHAR(32) NOT NULL,
    tz VARCHAR(64) NOT NULL,
    KEY follows_followee_id (followee_id),
    KEY follows_follower_id (follower_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
