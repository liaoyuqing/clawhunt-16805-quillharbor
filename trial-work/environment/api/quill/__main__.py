"""Starter entry point."""
import sys

from . import app


def main():
    server = app.build_server()
    print("quillharbor starter listening on port %d" % server.server_address[1], flush=True)
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
