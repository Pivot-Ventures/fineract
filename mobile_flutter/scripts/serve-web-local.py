#!/usr/bin/env python3
"""Serve the built member portal like production, for local testing (dev only, never deploy).

    /member/...       -> mobile_flutter/build/web (SPA: unknown paths fall back to index.html)
    /mobile/api/...   -> the member gateway (default http://127.0.0.1:8700, e.g. tests.demo)

    python3 scripts/serve-web-local.py [--port 8080] [--gateway http://127.0.0.1:8700]
Then open http://localhost:8080/member/
"""
import argparse
import http.server
import os
import urllib.error
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build", "web")
CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")


class Handler(http.server.SimpleHTTPRequestHandler):
    gateway = "http://127.0.0.1:8700"

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def end_headers(self):
        if not self.path.startswith("/mobile/api/"):
            self.send_header("Content-Security-Policy", CSP)
        super().end_headers()

    def _proxy(self):
        url = self.gateway + self.path[len("/mobile/api"):]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length", "connection")}
        req = urllib.request.Request(url, data=body, headers=headers, method=self.command)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                status, rh, data = r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            status, rh, data = e.code, e.headers, e.read()
        except OSError as e:
            status, rh, data = 502, {}, ('{"message":"Gateway not reachable: %s"}' % e).encode()
        self.send_response(status)
        for k, v in (rh.items() if hasattr(rh, "items") else []):
            if k.lower() not in ("transfer-encoding", "connection", "content-length", "server", "date"):
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _static(self):
        if self.path in ("/", "/member"):
            self.send_response(302)
            self.send_header("Location", "/member/")
            self.end_headers()
            return
        if not self.path.startswith("/member/"):
            self.send_error(404)
            return
        rel = self.path[len("/member"):].split("?", 1)[0]
        if not os.path.isfile(os.path.join(ROOT, rel.lstrip("/"))):
            if "." in rel.rsplit("/", 1)[-1]:  # a missing file, not an app route
                self.send_error(404)
                return
            rel = "/index.html"
        self.path = rel
        super().do_HEAD() if self.command == "HEAD" else super().do_GET()

    def do_GET(self):
        self._proxy() if self.path.startswith("/mobile/api/") else self._static()

    def do_POST(self):
        self._proxy() if self.path.startswith("/mobile/api/") else self.send_error(405)

    do_PUT = do_DELETE = do_POST

    def do_HEAD(self):
        self._static()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--gateway", default="http://127.0.0.1:8700")
    a = ap.parse_args()
    Handler.gateway = a.gateway.rstrip("/")
    Handler.extensions_map[".wasm"] = "application/wasm"
    Handler.extensions_map[".mjs"] = "text/javascript"
    print(f"member portal: http://localhost:{a.port}/member/  (API -> {Handler.gateway})")
    http.server.ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
