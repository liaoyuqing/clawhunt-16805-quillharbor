"""HTTP, PostgreSQL and MySQL helpers for the Quillharbor grader."""
import json
import os
import time
import urllib.error
import urllib.request

import psycopg
import pymysql
import pymysql.cursors
from psycopg.rows import dict_row

API = os.environ.get("API_BASE", "http://api:8080").rstrip("/")
ADMIN = {"X-Admin-Token": os.environ.get("QH_ADMIN_TOKEN", "admin_local_dev_token"),
         "Content-Type": "application/json"}


def http(method, path, user=None, body=None, headers=None, timeout=30):
    hdrs = {"Content-Type": "application/json"}
    if user is not None:
        hdrs["X-User-Id"] = str(user)
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        data = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(API + path, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as err:
        raw = err.read()
        status = err.code
    except Exception as exc:
        return 0, {"_error": str(exc)}
    try:
        return status, json.loads(raw.decode("utf-8"))
    except Exception:
        return status, {"_raw": raw.decode("utf-8", "replace")[:500]}


def admin(method, path, body=None, timeout=180):
    return http(method, path, body=body if body is not None else {}, headers=ADMIN, timeout=timeout)


def pg():
    return psycopg.connect(host=os.environ.get("PG_HOST", "postgres"),
                           port=int(os.environ.get("PG_PORT", "5432")),
                           dbname=os.environ.get("PG_DB", "quillharbor"),
                           user=os.environ.get("PG_USER", "quill"),
                           password=os.environ.get("PG_PASSWORD", "quill_local_dev"),
                           row_factory=dict_row, autocommit=True, connect_timeout=10)


def my():
    return pymysql.connect(host=os.environ.get("LEGACY_MYSQL_HOST", "mysql"),
                           port=int(os.environ.get("LEGACY_MYSQL_PORT", "3306")),
                           user=os.environ.get("LEGACY_MYSQL_USER", "quill"),
                           password=os.environ.get("LEGACY_MYSQL_PASSWORD", "quill_local_dev"),
                           database=os.environ.get("LEGACY_MYSQL_DB", "legacy"),
                           charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
                           autocommit=True, connect_timeout=10)


def wait_api(timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, body = http("GET", "/healthz", timeout=5)
        if status == 200 and isinstance(body, dict) and body.get("status") == "ok":
            return True
        time.sleep(1.0)
    return False


def wait_ready(timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if wait_api(10):
            status, body = admin("POST", "/api/admin/reset")
            if status == 200:
                return True
            # a skeleton that has not implemented admin yet still answers healthz:
            # the group then fails its own assertions naturally (501) rather than hanging
            return True
        time.sleep(1.0)
    return False


def sql_pg(query, args=None):
    with pg() as conn, conn.cursor() as cur:
        cur.execute(query, args or ())
        return cur.fetchall()


def sql_my(query, args=None):
    with my() as conn, conn.cursor() as cur:
        cur.execute(query, args or ())
        return cur.fetchall()


SEED_DIR = os.environ.get("SEED_DIR", "/seed")


def read_seed_file(name):
    with open(os.path.join(SEED_DIR, name), "r", encoding="utf-8") as fh:
        return fh.read()


def reload_legacy():
    script = read_seed_file("legacy.sql")
    with my() as conn:
        conn.autocommit(True)
        with conn.cursor() as cur:
            statements = [s.strip() for s in script.split(";\n") if s.strip()]
            for stmt in statements:
                cur.execute(stmt)
    return True


def legacy_rows():
    spec = [("members", "SELECT * FROM members ORDER BY id"),
            ("posts", "SELECT * FROM posts ORDER BY id"),
            ("post_revisions", "SELECT * FROM post_revisions ORDER BY id"),
            ("likes", "SELECT * FROM likes ORDER BY id"),
            ("follows", "SELECT * FROM follows ORDER BY id")]
    out = {}
    with my() as conn, conn.cursor() as cur:
        for name, query in spec:
            cur.execute(query)
            out[name] = list(cur.fetchall())
    return out


def run_admin_with_retry(method, path, body=None, timeout=300):
    for _ in range(3):
        status, payload = admin(method, path, body=body, timeout=timeout)
        if status != 0:
            return status, payload
        time.sleep(2.0)
    return status, payload


def mysql_ping():
    try:
        with my() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM members")
            return int(cur.fetchone()["n"]) == 600
    except Exception:
        return False


def pg_ping():
    try:
        with pg() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 AS x")
            return cur.fetchone()["x"] == 1
    except Exception:
        return False


def image_digest(ref):
    import subprocess
    try:
        out = subprocess.run(["docker", "image", "inspect", "--format",
                              "{{.Id}} {{index .RepoDigests 0}}", ref], capture_output=True, text=True)
        return out.stdout.strip()
    except Exception:
        return ""

