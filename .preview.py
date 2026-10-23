"""Throwaway: serve the built UI and proxy /api to the live instance."""
from __future__ import annotations

import http.server
import socketserver
import urllib.request
from pathlib import Path

ROOT = Path("src/dvbviewer_timer/static").resolve()
UPSTREAM = "http://192.168.178.75:10015"


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self):
        if self.path.startswith("/api/"):
            try:
                with urllib.request.urlopen(UPSTREAM + self.path, timeout=180) as upstream:
                    body = upstream.read()
                    status = upstream.status
                    kind = upstream.headers.get("Content-Type", "application/json")
            except Exception as exc:  # noqa: BLE001
                self.send_error(502, str(exc))
                return
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, *args):
        pass


with socketserver.ThreadingTCPServer(("127.0.0.1", 8099), Handler) as server:
    print("serving on http://127.0.0.1:8099", flush=True)
    server.serve_forever()
