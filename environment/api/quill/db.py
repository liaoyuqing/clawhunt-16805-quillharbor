"""Connection helpers for PostgreSQL (target) and MySQL (legacy)."""
import time
import psycopg
from psycopg.rows import dict_row
import pymysql
import pymysql.cursors

from . import config

def pg_connect(autocommit=False):
    return psycopg.connect(row_factory=dict_row, **config.pg_kwargs(autocommit))

def my_connect(autocommit=False):
    return pymysql.connect(cursorclass=pymysql.cursors.DictCursor,
                           **config.my_kwargs(autocommit))

def wait_for(predicate, attempts=60, delay=1.0):
    last = None
    for _ in range(attempts):
        try:
            if predicate():
                return True
        except Exception as exc:  # database not ready yet
            last = exc
        time.sleep(delay)
    if last is not None:
        raise last
    return False
