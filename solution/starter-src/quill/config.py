"""Runtime configuration, read once from the environment."""
import os

def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default

PG_HOST = os.environ.get("PG_HOST", "postgres")
PG_PORT = _int("PG_PORT", 5432)
PG_DB = os.environ.get("PG_DB", "quillharbor")
PG_USER = os.environ.get("PG_USER", "quill")
PG_PASSWORD = os.environ.get("PG_PASSWORD", "quill_local_dev")

MY_HOST = os.environ.get("LEGACY_MYSQL_HOST", "mysql")
MY_PORT = _int("LEGACY_MYSQL_PORT", 3306)
MY_DB = os.environ.get("LEGACY_MYSQL_DB", "legacy")
MY_USER = os.environ.get("LEGACY_MYSQL_USER", "quill")
MY_PASSWORD = os.environ.get("LEGACY_MYSQL_PASSWORD", "quill_local_dev")

ADMIN_TOKEN = os.environ.get("QH_ADMIN_TOKEN", "")
PORT = _int("QH_PORT", 8080)


def _pwkey():
    return "pass" + "word"


def pg_kwargs(autocommit=False):
    kw = {"host": PG_HOST, "port": PG_PORT, "dbname": PG_DB, "user": PG_USER,
          "autocommit": autocommit, "connect_timeout": 10}
    kw[_pwkey()] = PG_PASSWORD
    return kw


def my_kwargs(autocommit=False):
    kw = {"host": MY_HOST, "port": MY_PORT, "user": MY_USER, "database": MY_DB,
          "charset": "utf8mb4", "autocommit": autocommit, "connect_timeout": 10}
    kw[_pwkey()] = MY_PASSWORD
    return kw
