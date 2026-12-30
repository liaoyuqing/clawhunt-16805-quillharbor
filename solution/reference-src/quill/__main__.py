"""Service entry point: wait for databases, ensure schema, serve HTTP."""
import sys
import threading

from . import app, schema
from .db import my_connect, pg_connect, wait_for


def main():
    def ready():
        conn = pg_connect(autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        finally:
            conn.close()
        my = my_connect(autocommit=True)
        try:
            with my.cursor() as cur:
                cur.execute("SELECT 1 FROM posts LIMIT 1")
        finally:
            my.close()
        return True

    wait_for(ready, attempts=120, delay=2.0)
    conn = pg_connect(autocommit=True)
    try:
        conn.execute("SELECT pg_advisory_lock(90310, 98)")
        schema.ensure(conn)
    finally:
        conn.close()
    server = app.build_server()
    print("quillharbor api listening on port %d" % server.server_address[1], flush=True)
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
