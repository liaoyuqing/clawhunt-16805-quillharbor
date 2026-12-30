"""HTTP entry point for the starter skeleton."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _not_implemented(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self._send(501, {"error": {"code": "not_implemented", "message": "not implemented"}})

    def do_GET(self):
        if self.path.split("?")[0] == "/healthz":
            return self._send(200, {"status": "ok", "write_mode": "dual"})
        return self._not_implemented()

    def do_POST(self):
        return self._not_implemented()

    def do_PATCH(self):
        return self._not_implemented()

    def do_DELETE(self):
        return self._not_implemented()


def build_server():
    return ThreadingHTTPServer(("0.0.0.0", config.PORT), Handler)
