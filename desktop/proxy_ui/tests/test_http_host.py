#!/usr/bin/env python3
"""Tests for the browser HTTP host: auth, rebinding guards, API dispatch."""

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest

PARENT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PARENT not in sys.path:
    sys.path.insert(0, PARENT)

from proxy_ui.api import ConsoleService  # noqa: E402
from proxy_ui.http_host import COOKIE_NAME, ConsoleHTTPServer, Handler  # noqa: E402


class BrowserHostTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = ConsoleService(
            base_dir=self.tmp.name,
            port=15921,
            config_path=os.path.join(self.tmp.name, "config.toml"),
            models_path=os.path.join(self.tmp.name, "models.json"),
        )
        self.token = "test-token-abc123"
        self.httpd = ConsoleHTTPServer(("127.0.0.1", 0), Handler, self.service, self.token)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.host_header = "127.0.0.1:%d" % self.port

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        hdrs.setdefault("Host", self.host_header)
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        result = {
            "status": resp.status,
            "headers": dict(resp.getheaders()),
            "body": data,
        }
        conn.close()
        return result

    def test_root_requires_token(self):
        r = self.request("GET", "/")
        self.assertEqual(401, r["status"])

    def test_token_sets_cookie_and_clean_redirect(self):
        r = self.request("GET", "/?t=" + self.token)
        self.assertEqual(302, r["status"])
        self.assertEqual("/", r["headers"].get("Location"))
        cookie = r["headers"].get("Set-Cookie", "")
        self.assertIn(COOKIE_NAME + "=" + self.token, cookie)
        self.assertIn("HttpOnly", cookie)

    def test_static_served_with_cookie(self):
        r = self.request("GET", "/", headers={"Cookie": COOKIE_NAME + "=" + self.token})
        self.assertEqual(200, r["status"])
        self.assertIn(b"Codex Spring Console", r["body"])
        self.assertEqual("no-store", r["headers"].get("Cache-Control"))
        self.assertEqual("DENY", r["headers"].get("X-Frame-Options"))

    def test_static_requires_cookie(self):
        r = self.request("GET", "/bridge.js")
        self.assertEqual(401, r["status"])

    def test_api_call_requires_auth(self):
        r = self.request("POST", "/api/call", body={"method": "get_state", "params": {}})
        self.assertEqual(401, r["status"])

    def test_api_call_dispatch(self):
        headers = {"Cookie": COOKIE_NAME + "=" + self.token}
        r = self.request("POST", "/api/call", headers=headers,
                         body={"method": "get_state", "params": {}})
        self.assertEqual(200, r["status"])
        data = json.loads(r["body"].decode("utf-8"))
        self.assertTrue(data.get("ok"))
        self.assertIn("status", data.get("data", {}))

    def test_api_call_via_token_header(self):
        headers = {"X-CodexSpring-Token": self.token}
        r = self.request("POST", "/api/call", headers=headers,
                         body={"method": "list_profiles", "params": {}})
        self.assertEqual(200, r["status"])
        data = json.loads(r["body"].decode("utf-8"))
        self.assertTrue(data.get("ok"))

    def test_bad_host_rejected(self):
        headers = {"Host": "evil.example.com", "Cookie": COOKIE_NAME + "=" + self.token}
        r = self.request("POST", "/api/call", headers=headers,
                         body={"method": "get_state", "params": {}})
        self.assertEqual(403, r["status"])

    def test_bad_origin_rejected(self):
        headers = {
            "Cookie": COOKIE_NAME + "=" + self.token,
            "Origin": "http://evil.example.com",
        }
        r = self.request("POST", "/api/call", headers=headers,
                         body={"method": "get_state", "params": {}})
        self.assertEqual(403, r["status"])

    def test_good_origin_allowed(self):
        headers = {
            "Cookie": COOKIE_NAME + "=" + self.token,
            "Origin": "http://" + self.host_header,
        }
        r = self.request("POST", "/api/call", headers=headers,
                         body={"method": "get_state", "params": {}})
        self.assertEqual(200, r["status"])

    def test_bridge_js_supports_both_hosts(self):
        path = os.path.join(self.service.web_dir, "bridge.js")
        with open(path, "r", encoding="utf-8") as f:
            source = f.read()
        self.assertIn("window.pywebview", source)
        self.assertIn("/api/call", source)
        self.assertIn("fetch(", source)


if __name__ == "__main__":
    unittest.main()
