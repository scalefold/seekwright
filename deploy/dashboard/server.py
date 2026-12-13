#!/usr/bin/env python3
"""Standalone companion dashboard proxy for Seekwright.

Serves static assets with strict CSP/security headers and proxies
GET /api/data -> ${SEEKWRIGHT_URL}/dashboard/data using the server-side
SEEKWRIGHT_API_KEY bearer token so credentials never reach the browser.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import urllib.error
import urllib.request

STATIC_DIR = Path(__file__).resolve().parent
SEEKWRIGHT_URL = os.environ.get("SEEKWRIGHT_URL", "http://127.0.0.1:8000").rstrip("/")
SEEKWRIGHT_API_KEY = os.environ.get("SEEKWRIGHT_API_KEY", "")
BIND_HOST = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("DASHBOARD_PORT", "8080"))

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'none'; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send(200, "application/json", b'{"status":"ok"}')
            return

        if self.path == "/api/data":
            headers = {"Accept": "application/json"}
            if SEEKWRIGHT_API_KEY:
                headers["Authorization"] = f"Bearer {SEEKWRIGHT_API_KEY}"
            req = urllib.request.Request(f"{SEEKWRIGHT_URL}/dashboard/data", headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    payload = resp.read()
                self._send(200, "application/json", payload)
            except urllib.error.HTTPError as err:
                msg = json.dumps({"error": f"upstream returned HTTP {err.code}"}).encode()
                self._send(502, "application/json", msg)
            except OSError:
                msg = json.dumps({"error": "upstream unreachable"}).encode()
                self._send(502, "application/json", msg)
            return

        if self.path in STATIC_FILES:
            filename, content_type = STATIC_FILES[self.path]
            body = (STATIC_DIR / filename).read_bytes()
            self._send(200, content_type, body)
            return

        self._send(404, "text/plain; charset=utf-8", b"Not Found")

    def log_message(self, fmt: str, *args: object) -> None:
        return


def main() -> None:
    server = ThreadingHTTPServer((BIND_HOST, BIND_PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
