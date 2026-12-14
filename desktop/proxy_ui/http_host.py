#!/usr/bin/env python3
"""Browser host: loopback-only HTTP server for the Codex Spring Console.

Serves the static web/ assets and exposes one JSON endpoint:

    POST /api/call  {"method": "...", "params": {...}}

which dispatches straight into ConsoleService.call().  Same Host Bridge
contract as the pywebview and SwiftUI WKWebView hosts; no business logic here.

Security posture (this console holds plaintext API keys):
  - binds 127.0.0.1 only, never 0.0.0.0
  - startup token; first visit to /?t=<token> sets an HttpOnly cookie and
    redirects to / so the token leaves the address bar
  - Host header must equal 127.0.0.1:<port> or localhost:<port>
    (blocks DNS rebinding)
  - Origin header, when present, must match the same loopback origin
  - no CORS headers, X-Frame-Options: DENY, Cache-Control: no-store
"""

from __future__ import annotations

import argparse
import http.cookies
import json
import os
import pathlib
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from .api import ConsoleService  # noqa: E402

COOKIE_NAME = "cs_console_token"
TOKEN_HEADER = "X-CodexSpring-Token"
MAX_BODY = 2_000_000


class ConsoleHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler_cls, service: ConsoleService, token: str):
        super().__init__(addr, handler_cls)
        self.service = service
        self.token = token
        host, port = self.server_address[0], self.server_address[1]
        hosts = {f"{host}:{port}", f"localhost:{port}"}
        if host == "0.0.0.0":
            hosts |= {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.allowed_hosts = hosts
        self.allowed_origins = {"http://" + h for h in hosts}


class Handler(BaseHTTPRequestHandler):
    server_version = "CodexSpringConsole/1.0"

    @property
    def svc(self) -> ConsoleService:
        return self.server.service

    def log_message(self, fmt, *args):
        pass

    # ---- security ----

    def _host_ok(self) -> bool:
        host = self.headers.get("Host") or ""
        if host not in self.server.allowed_hosts:
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in self.server.allowed_origins:
            return False
        return True

    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie") or ""
        if not raw:
            return ""
        jar = http.cookies.SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            return ""
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel else ""

    def _authorized(self) -> bool:
        if self._cookie_token() == self.server.token:
            return True
        if (self.headers.get(TOKEN_HEADER) or "") == self.server.token:
            return True
        qs = parse_qs(urlparse(self.path).query)
        return (qs.get("t") or [None])[0] == self.server.token

    # ---- response helper ----

    def _send(self, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8",
              extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _serve_static(self, name: str) -> None:
        path = pathlib.Path(self.svc.web_dir) / name
        if not path.is_file():
            return self._send(404, b"not found")
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
        }.get(path.suffix, "application/octet-stream")
        self._send(200, path.read_bytes(), ctype)

    # ---- routes ----

    def do_HEAD(self):
        if not self._host_ok():
            return self._send(403, b"forbidden")
        return self._send(200, b"")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, b"forbidden host")
        parsed = urlparse(self.path)

        if parsed.path == "/favicon.ico":
            return self._send(204, b"")

        if parsed.path == "/":
            qs = parse_qs(parsed.query)
            token = (qs.get("t") or [None])[0]
            if token and token == self.server.token:
                cookie = "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (COOKIE_NAME, self.server.token)
                self.send_response(302)
                self.send_header("Set-Cookie", cookie)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                return
            if not self._authorized():
                return self._send(
                    401,
                    "未授权。请从 run-browser.sh / run-browser.bat 启动，使用控制台打印的本地地址打开。".encode("utf-8"),
                )
            return self._serve_static("index.html")

        name = parsed.path.lstrip("/")
        if name in ("bridge.js", "app.js", "styles.css"):
            if not self._authorized():
                return self._send(401, b"unauthorized")
            return self._serve_static(name)

        return self._send(404, b"not found")

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, b"forbidden host")
        if urlparse(self.path).path != "/api/call":
            return self._send(404, b"not found")
        if not self._authorized():
            return self._send(401, b"unauthorized")

        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return self._send(400, b"invalid body length")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return self._send(400, b"invalid json")

        if not isinstance(payload, dict):
            return self._send(400, b"invalid payload")
        method = payload.get("method") or ""
        params = payload.get("params") or {}
        try:
            result = self.svc.call(method, params)
        except Exception as exc:  # ConsoleService.call already guards; belt and braces
            result = {"ok": False, "error": {"code": "bridge_error", "message": str(exc)}}

        body = json.dumps(result, ensure_ascii=False).encode("utf-8")
        self._send(200, body, "application/json; charset=utf-8")


def build_parser():
    parser = argparse.ArgumentParser(description="Codex Spring Console - browser host")
    parser.add_argument("--port", type=int, default=15721, help="proxy port (same meaning as main.py)")
    parser.add_argument("--admin-port", type=int, default=15722, help="loopback console HTTP port")
    parser.add_argument("--base-dir", default="")
    parser.add_argument("--config", default="", help="optional Codex config.toml override")
    parser.add_argument("--models", default="", help="optional Codex models.json override")
    parser.add_argument("--no-open", action="store_true", help="do not open the default browser")
    return parser


def main():
    import webbrowser

    args = build_parser().parse_args()
    base_dir = args.base_dir or os.path.join(
        os.path.expanduser("~"), ".codex", "agnes-proxy", "proxy_ui")
    os.makedirs(base_dir, exist_ok=True)

    service = ConsoleService(
        base_dir=base_dir,
        port=args.port,
        config_path=args.config,
        models_path=args.models,
    )
    if not (pathlib.Path(service.web_dir) / "index.html").exists():
        raise SystemExit("missing web/index.html: %s" % service.web_dir)

    token = secrets.token_urlsafe(24)
    try:
        httpd = ConsoleHTTPServer(("127.0.0.1", args.admin_port), Handler, service, token)
    except OSError as exc:
        raise SystemExit("cannot bind 127.0.0.1:%d: %s" % (args.admin_port, exc))

    url = "http://127.0.0.1:%d/?t=%s" % (args.admin_port, token)
    print("Codex Spring Console (browser mode)")
    print("  代理端口 : %d" % args.port)
    print("  控制台   : %s" % url)
    print("  仅监听 127.0.0.1，请勿外传此地址或暴露到局域网。")
    print("  按 Ctrl+C 退出（会同时停止代理）。")
    if not args.no_open:
        try:
            webbrowser.open(url)
        except Exception:
            print("  自动打开浏览器失败，请手动复制上面的地址。")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            service.call("stop_proxy", {})
        except Exception:
            pass
        httpd.server_close()


if __name__ == "__main__":
    main()
