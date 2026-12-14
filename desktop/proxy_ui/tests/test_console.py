#!/usr/bin/env python3
"""Unit and integration tests for Codex Spring Console."""

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PARENT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PARENT not in sys.path:
    sys.path.insert(0, PARENT)

import proxy_core  # noqa: E402
from proxy_ui.codex_sync import build_config_text, update_models_document, validate_config_text  # noqa: E402
from proxy_ui.config_store import ConfigStore  # noqa: E402
from proxy_ui.controller import ProxyController  # noqa: E402
from proxy_ui.event_bus import EventBus  # noqa: E402
from proxy_ui.health import is_port_open  # noqa: E402
from proxy_ui.redact import mask_key, redact  # noqa: E402
from proxy_ui.runtime import Runtime  # noqa: E402


class UpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    captured_auth = []
    captured_model = []

    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        UpstreamHandler.captured_auth.append(self.headers.get("Authorization", ""))
        try:
            body = json.loads(raw)
            UpstreamHandler.captured_model.append(body.get("model", ""))
        except Exception:
            pass
        payload = json.dumps({"output": [], "model": "mock-model"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class SlowUpstreamHandler(BaseHTTPRequestHandler):
    """故意延迟的上游，用来制造并发请求交错（暴露 semaphore 竞态）。"""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        time.sleep(0.15)
        payload = json.dumps({"output": [], "model": "mock-model"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class RedactTests(unittest.TestCase):
    def test_redact_key_and_data_url(self):
        value = {
            "Authorization": "Bearer sk-secret-123456",
            "api_key": "sk-secret-123456",
            "image": "data:image/png;base64,aGVsbG8=",
            "nested": [{"token": "abc"}],
        }
        result = redact(value)
        self.assertEqual(result["Authorization"], "[redacted]")
        self.assertEqual(result["api_key"], "[redacted]")
        self.assertIn("[image: image/png", result["image"])
        self.assertEqual(result["nested"][0]["token"], "[redacted]")

    def test_mask_key(self):
        self.assertEqual(mask_key("sk-abcdefghijklmnopqrst"), "sk-****************qrst")


class ConfigStoreTests(unittest.TestCase):
    def test_save_profile_empty_key_keeps_old(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "profiles.json")
            store = ConfigStore(path, os.path.join(tmp, "config.toml"))
            profile = store.get_profile()
            profile["api_key"] = "sk-original-1234"
            store.save_profile(profile)
            store.save_profile({"id": profile["id"], "api_key": "", "name": "renamed"})
            self.assertEqual(store.get_profile()["api_key"], "sk-original-1234")
            self.assertEqual(store.get_profile()["name"], "renamed")
            listed = store.list_profiles()[0]
            self.assertNotIn("sk-original-1234", json.dumps(listed))
            self.assertTrue(listed["has_key"])


class CodexSyncTests(unittest.TestCase):
    def test_config_sync_uses_proxy_managed(self):
        source = '''
model = "old"
model_provider = "old"

[model_providers.old]
name = "old"
base_url = "http://127.0.0.1:9999/v1"
wire_api = "responses"
experimental_bearer_token = "sk-real"

[projects."x"]
trust_level = "trusted"
'''
        profile = {
            "id": "p", "provider_name": "agnes", "model_codex": "agnes-3.0-flash",
            "model_upstream": "agnes-3.0-flash", "display_name": "Agnes Flash",
            "wire_api": "responses", "context_window": 512000, "max_output_tokens": 65536,
        }
        output = build_config_text(source, profile, 15721)
        self.assertTrue(validate_config_text(output))
        self.assertIn('model = "agnes-3.0-flash"', output)
        self.assertIn('model_provider = "agnes"', output)
        self.assertIn('base_url = "http://127.0.0.1:15721/v1"', output)
        self.assertIn('experimental_bearer_token = "PROXY_MANAGED"', output)
        self.assertNotIn("sk-real", output)
        self.assertIn('[projects."x"]', output)

    def test_models_update_preserves_base_instructions(self):
        doc = {"models": [{
            "slug": "agnes-3.0-flash", "display_name": "Old", "base_instructions": "KEEP ME",
            "context_window": 1000,
        }]}
        profile = {"model_codex": "agnes-3.0-flash", "display_name": "New", "context_window": 512000}
        result = update_models_document(doc, profile)
        self.assertEqual(result["models"][0]["base_instructions"], "KEEP ME")
        self.assertEqual(result["models"][0]["context_window"], 512000)
        self.assertEqual(result["models"][0]["display_name"], "New")


class EventBusTests(unittest.TestCase):
    def test_emit_query_and_detail_redact(self):
        with tempfile.TemporaryDirectory() as tmp:
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            bus.emit({"request_id": "req_1", "type": "request.started", "status": "running",
                      "data": {"Authorization": "Bearer sk-secret", "body_bytes": 10}})
            bus.emit({"request_id": "req_1", "type": "request.finished", "status": "success",
                      "duration_ms": 120, "data": {"response_code": 200}})
            events = bus.query("", 50, {})
            self.assertEqual(len(events), 2)
            self.assertNotIn("sk-secret", json.dumps(events))
            detail = bus.get_request_detail("req_1")
            self.assertEqual(detail["summary"]["status"], "success")
            self.assertEqual(detail["summary"]["duration_ms"], 120)


class RuntimeTests(unittest.TestCase):
    def test_effective_headers_replaces_authorization(self):
        bus = EventBus()
        runtime = Runtime.from_profile({
            "id": "p", "provider_name": "agnes", "provider_url": "http://127.0.0.1:1",
            "api_key": "sk-user-key", "model_codex": "m", "model_upstream": "m",
        }, event_bus=bus)
        proxy_core.set_request_context(runtime, "req_test", "POST", "/v1/responses")
        headers = proxy_core.effective_headers({"Authorization": "Bearer sk-codex-login", "Accept": "json"})
        self.assertEqual(headers["Authorization"], "Bearer sk-user-key")
        self.assertEqual(headers["Accept"], "json")


class ControllerIntegrationTests(unittest.TestCase):
    def test_start_relay_events_and_stop(self):
        UpstreamHandler.captured_auth.clear()
        UpstreamHandler.captured_model.clear()
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        proxy_port = free_port()

        with tempfile.TemporaryDirectory() as tmp:
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            store = ConfigStore(os.path.join(tmp, "profiles.json"), os.path.join(tmp, "config.toml"))
            profile = store.get_profile()
            profile.update({
                "id": "integration", "provider_name": "agnes",
                "provider_url": "http://127.0.0.1:%d" % upstream.server_address[1],
                "api_key": "sk-user-key", "model_codex": "gpt-5.2", "model_upstream": "mock-model",
                "upstream_proxy": "", "min_interval": 0, "retries": 1, "max_concurrent": 2,
            })
            store.save_profile(profile)
            controller = ProxyController(store, bus, port=proxy_port)
            started = controller.start("integration")
            self.assertTrue(started.get("started"), started)
            self.assertTrue(is_port_open("127.0.0.1", proxy_port))

            payload = json.dumps({"model": "gpt-5.2", "stream": False}).encode("utf-8")
            req = proxy_core.urllib.request.Request(
                "http://127.0.0.1:%d/v1/responses" % proxy_port,
                data=payload, method="POST",
                headers={"Content-Type": "application/json", "Authorization": "Bearer sk-codex-login"},
            )
            resp = proxy_core.urllib.request.urlopen(req, timeout=5)
            body = resp.read()
            self.assertEqual(resp.status, 200)
            self.assertIn(b"mock-model", body)

            self.assertEqual(UpstreamHandler.captured_auth[-1], "Bearer sk-user-key")
            self.assertEqual(UpstreamHandler.captured_model[-1], "mock-model")
            events = bus.query("", 200, {})
            types = [e["type"] for e in events]
            self.assertIn("request.started", types)
            self.assertIn("upstream.attempt.finished", types)
            self.assertIn("request.finished", types)
            self.assertNotIn("sk-user-key", json.dumps(events))
            self.assertNotIn("sk-codex-login", json.dumps(events))

            stopped = controller.stop()
            self.assertTrue(stopped.get("stopped"))
            self.assertFalse(is_port_open("127.0.0.1", proxy_port))

        upstream.shutdown()
        upstream.server_close()


class ConcurrencyRegressionTests(unittest.TestCase):
    def test_parallel_requests_keep_same_semaphore(self):
        """回归：handle() 每请求 bind_runtime 会重建 semaphore，
        并发下 release 到新对象抛 ValueError → 上游 200 被改成 502。"""
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), SlowUpstreamHandler)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        proxy_port = free_port()

        with tempfile.TemporaryDirectory() as tmp:
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            store = ConfigStore(os.path.join(tmp, "profiles.json"), os.path.join(tmp, "config.toml"))
            profile = store.get_profile()
            profile.update({
                "id": "concurrency", "provider_name": "agnes",
                "provider_url": "http://127.0.0.1:%d" % upstream.server_address[1],
                "api_key": "sk-user-key", "model_codex": "m", "model_upstream": "mock-model",
                "upstream_proxy": "", "min_interval": 0, "retries": 1, "max_concurrent": 4,
            })
            store.save_profile(profile)
            controller = ProxyController(store, bus, port=proxy_port)
            self.assertTrue(controller.start("concurrency").get("started"))

            # 记录 server 绑定后 semaphore 对象；请求期间它不应被任何请求重建
            semaphore_after_bind = proxy_core._rate_slots

            results = []
            results_lock = threading.Lock()

            def fire():
                payload = json.dumps({"model": "m", "stream": False}).encode("utf-8")
                req = proxy_core.urllib.request.Request(
                    "http://127.0.0.1:%d/v1/responses" % proxy_port,
                    data=payload, method="POST",
                    headers={"Content-Type": "application/json"},
                )
                try:
                    resp = proxy_core.urllib.request.urlopen(req, timeout=10)
                    resp.read()
                    status = resp.status
                except proxy_core.urllib.error.HTTPError as e:
                    status = e.code
                with results_lock:
                    results.append(status)

            threads = [threading.Thread(target=fire) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=20)

            self.assertEqual(results, [200] * 8, "并发请求应全部 200，实际: %r" % results)
            self.assertIs(proxy_core._rate_slots, semaphore_after_bind,
                          "请求期间 semaphore 被重建（bind_runtime 泄漏到请求路径）")

            controller.stop()

        upstream.shutdown()
        upstream.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
