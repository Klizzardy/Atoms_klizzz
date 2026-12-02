"""Local stand-in for nginx's `location /atoms/ { proxy_pass .../; }`.

Run: python scripts/dev_subpath_proxy.py [listen_port] [upstream]
Then open http://127.0.0.1:5003/atoms/
"""

from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 5003
UPSTREAM = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:5000"
PREFIX = "/atoms"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _proxy(self):
        if not self.path.startswith(PREFIX):
            self.send_error(404)
            return
        rest = self.path[len(PREFIX):] or "/"
        if not rest.startswith("/"):
            rest = "/" + rest
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in ("host", "content-length", "connection",
                                 "accept-encoding")
        }
        headers["Accept-Encoding"] = "identity"
        try:
            r = requests.request(self.command, UPSTREAM + rest, headers=headers,
                                 data=body, allow_redirects=False, timeout=120)
        except requests.RequestException as exc:
            self.send_error(502, str(exc))
            return
        self.send_response(r.status_code)
        for k, v in r.headers.items():
            if k.lower() in ("transfer-encoding", "connection", "content-length",
                             "content-encoding"):
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(r.content)))
        self.end_headers()
        self.wfile.write(r.content)

    do_GET = do_POST = do_DELETE = do_PUT = _proxy

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print(f"proxy http://127.0.0.1:{PORT}{PREFIX}/ -> {UPSTREAM}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
