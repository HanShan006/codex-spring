#!/usr/bin/env python3
"""Unit and integration tests for Codex Spring Console."""

import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

PARENT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PARENT not in sys.path:
    sys.path.insert(0, PARENT)

import proxy_core  # noqa: E402
from proxy_ui.api import ConsoleService  # noqa: E402
from proxy_ui.codex_sync import CodexSync, build_config_text, ensure_openai_auth_required, strip_managed_settings, update_models_document, validate_config_text  # noqa: E402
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

    def _new_store(self, tmp):
        return ConfigStore(os.path.join(tmp, "profiles.json"), os.path.join(tmp, "config.toml"))

    def test_new_profile_takes_selected_vendor_preset(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self._new_store(tmp)
            created = store.save_profile({
                "name": "DeepSeek Flash", "vendor_preset": "deepseek_flash",
                "provider_name": "deepseek", "provider_url": "https://api.deepseek.com",
                "wire_api": "responses", "model_codex": "deepseek-flash",
                "model_upstream": "deepseek-flash", "display_name": "DeepSeek Flash",
                "image_mode": "native", "api_key": "sk-ds-1",
            })
            self.assertEqual(created["vendor_preset"], "deepseek_flash")
            self.assertEqual(created["provider_name"], "deepseek")
            self.assertEqual(created["provider_url"], "https://api.deepseek.com")
            self.assertEqual(created["model_codex"], "deepseek-flash")
            self.assertEqual(created["wire_api"], "responses")
            self.assertEqual(created["image_mode"], "native")
            self.assertEqual(created["api_key"], "sk-ds-1")

    def test_builtin_vendor_model_locked_after_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self._new_store(tmp)
            created = store.save_profile({
                "name": "DeepSeek Flash", "vendor_preset": "deepseek_flash",
                "provider_name": "deepseek", "provider_url": "https://api.deepseek.com",
                "wire_api": "responses", "model_codex": "deepseek-flash",
                "model_upstream": "deepseek-flash", "image_mode": "native",
                "api_key": "sk-ds-1", "context_window": 1048576,
            })
            updated = store.save_profile({
                "id": created["id"], "vendor_preset": "agnes", "provider_name": "agnes",
                "provider_url": "https://apihub.agnes-ai.com", "wire_api": "chat",
                "model_codex": "agnes-3.0-flash", "model_upstream": "agnes-3.0-flash",
                "image_mode": "prepass", "name": "改名后的配置", "api_key": "sk-ds-2",
                "context_window": 777000, "max_concurrent": 2,
            })
            self.assertEqual(updated["vendor_preset"], "deepseek_flash")
            self.assertEqual(updated["provider_name"], "deepseek")
            self.assertEqual(updated["provider_url"], "https://api.deepseek.com")
            self.assertEqual(updated["model_codex"], "deepseek-flash")
            self.assertEqual(updated["model_upstream"], "deepseek-flash")
            self.assertEqual(updated["wire_api"], "responses")
            self.assertEqual(updated["image_mode"], "native")
            self.assertEqual(updated["name"], "改名后的配置")
            self.assertEqual(updated["api_key"], "sk-ds-2")
            self.assertEqual(updated["context_window"], 777000)
            self.assertEqual(updated["max_concurrent"], 2)

    def test_agnes_identity_locked_but_image_mode_editable(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self._new_store(tmp)
            profile = store.get_profile()
            updated = store.save_profile({
                "id": profile["id"], "vendor_preset": "deepseek_flash",
                "provider_name": "deepseek", "provider_url": "https://api.deepseek.com",
                "model_codex": "deepseek-flash", "model_upstream": "deepseek-flash",
                "image_mode": "bridge", "api_key": "sk-agnes-new",
            })
            self.assertEqual(updated["vendor_preset"], "agnes")
            self.assertEqual(updated["provider_name"], "agnes")
            self.assertEqual(updated["model_codex"], "agnes-3.0-flash")
            self.assertEqual(updated["image_mode"], "bridge")
            self.assertEqual(updated["api_key"], "sk-agnes-new")

    def test_custom_preset_locked_but_model_editable(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self._new_store(tmp)
            created = store.save_profile({
                "name": "OpenAI 兼容", "vendor_preset": "openai", "provider_name": "openai",
                "provider_url": "https://api.example.com/v1", "model_codex": "model-a",
                "model_upstream": "model-a", "api_key": "sk-a",
            })
            updated = store.save_profile({
                "id": created["id"], "vendor_preset": "deepseek_flash",
                "provider_name": "openai", "provider_url": "https://api.example.com/v1",
                "model_codex": "model-b", "model_upstream": "model-b",
            })
            self.assertEqual(updated["vendor_preset"], "openai")
            self.assertEqual(updated["provider_url"], "https://api.example.com/v1")
            self.assertEqual(updated["model_codex"], "model-b")
            self.assertEqual(updated["model_upstream"], "model-b")

    def test_missing_vendor_preset_inferred(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "profiles.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "active_profile_id": "old_a", "profiles": [
                    {"id": "old_a", "name": "old", "provider_url": "https://api.deepseek.com",
                     "model_codex": "deepseek-v4-pro"},
                    {"id": "old_b", "name": "old2", "provider_url": "https://apihub.agnes-ai.com",
                     "model_codex": "agnes-3.0-flash"},
                    {"id": "old_c", "name": "old3", "provider_url": "https://example.com",
                     "model_codex": "x"},
                ]}, fh)
            store = ConfigStore(path, os.path.join(tmp, "config.toml"))
            presets = {p["id"]: p["vendor_preset"] for p in store.list_profiles()}
            self.assertEqual(presets, {
                "old_a": "deepseek_v4_pro", "old_b": "agnes", "old_c": "custom",
            })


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

    def test_build_config_text_appends_missing_top_keys_outside_sections(self):
        import tomllib
        source = (
            'model_reasoning_effort = "high"\n'
            '\n'
            '[memories]\n'
            'generate_memories = true\n'
            'use_memories = true\n'
        )
        profile = {
            "id": "p", "provider_name": "agnes", "model_codex": "agnes-3.0-flash",
            "model_upstream": "agnes-3.0-flash", "display_name": "Agnes Flash",
            "wire_api": "responses",
        }
        models_path = os.path.join(os.sep, "tmp", "models.json")
        output = build_config_text(source, profile, 15721, models_path=models_path)
        self.assertTrue(validate_config_text(output))
        parsed = tomllib.loads(output)
        # Keys must live at the top level: before this fix they were appended
        # at EOF and landed inside [memories], so Codex ignored them and kept
        # rendering the official ChatGPT model after "Save & Apply".
        self.assertEqual(parsed.get("model"), "agnes-3.0-flash")
        self.assertEqual(parsed.get("model_provider"), "agnes")
        self.assertEqual(parsed.get("model_catalog_json"), os.path.abspath(models_path))
        self.assertNotIn("model", parsed["memories"])
        self.assertNotIn("model_provider", parsed["memories"])
        agnes = parsed["model_providers"]["agnes"]
        self.assertEqual(agnes["base_url"], "http://127.0.0.1:15721/v1")
        self.assertEqual(agnes["experimental_bearer_token"], "PROXY_MANAGED")
        self.assertTrue(agnes["requires_openai_auth"])
        self.assertEqual(parsed["model_reasoning_effort"], "high")

    def test_restore_then_apply_round_trip_sets_agnes_model(self):
        import tomllib
        with tempfile.TemporaryDirectory() as tmp:
            config = os.path.join(tmp, "config.toml")
            models = os.path.join(tmp, "models.json")
            with open(config, "w", encoding="utf-8") as fh:
                fh.write(
                    'model = "agnes-3.0-flash"\n'
                    'model_provider = "agnes"\n'
                    'model_catalog_json = "~/.codex/models.json"\n\n'
                    '[model_providers.agnes]\n'
                    'name = "Agnes"\n'
                    'base_url = "http://127.0.0.1:15721/v1"\n'
                    'wire_api = "responses"\n\n'
                    '[memories]\n'
                    'generate_memories = true\n'
                )
            with open(models, "w", encoding="utf-8") as fh:
                fh.write('{"models": []}\n')
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            sync = CodexSync(bus, backup_dir=os.path.join(tmp, "backups"))
            result = sync.restore_codex(config_path=config, models_path=models, codex_bin="")
            self.assertTrue(result.get("ok"), result)
            with open(config, "r", encoding="utf-8") as fh:
                restored = fh.read()
            self.assertIsNone(tomllib.loads(restored).get("model_provider"))
            profile = {
                "id": "p", "provider_name": "agnes", "model_codex": "agnes-3.0-flash",
                "model_upstream": "agnes-3.0-flash", "display_name": "Agnes Flash",
                "wire_api": "responses",
            }
            applied = build_config_text(restored, profile, 15721, models_path=models)
            parsed = tomllib.loads(applied)
            self.assertEqual(parsed.get("model"), "agnes-3.0-flash")
            self.assertEqual(parsed.get("model_provider"), "agnes")
            self.assertEqual(parsed.get("model_catalog_json"), os.path.abspath(models))
            self.assertNotIn("model", parsed["memories"])
            self.assertTrue(parsed["model_providers"]["agnes"]["requires_openai_auth"])
            self.assertEqual(parsed["memories"]["generate_memories"], True)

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


class RestoreCodexTests(unittest.TestCase):
    CONFIG = (
        'model = "agnes-3.0-flash"\n'
        'model_provider = "agnes"\n'
        'preferred_auth_method = "apikey"\n'
        'forced_login_method = "api"\n'
        '\n'
        '[model_providers.agnes]\n'
        'name = "Agnes"\n'
        'base_url = "http://127.0.0.1:15721/v1"\n'
        'experimental_bearer_token = "sk-secret-123456"\n'
        '\n'
        '[model_providers.custom]\n'
        'base_url = "http://127.0.0.1:15721/v1"\n'
        'experimental_bearer_token = "PROXY_MANAGED"\n'
        'requires_openai_auth = true\n'
    )

    def _prepare(self, tmp):
        config = os.path.join(tmp, "config.toml")
        auth = os.path.join(tmp, "auth.json")
        models = os.path.join(tmp, "models.json")
        with open(config, "w", encoding="utf-8") as fh:
            fh.write(self.CONFIG)
        with open(auth, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "sk-secret-123456"}))
        with open(models, "w", encoding="utf-8") as fh:
            fh.write('{"models": []}\n')
        return config, auth, models

    def test_restore_strips_auth_keys_and_removes_login_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            config, auth, models = self._prepare(tmp)
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            sync = CodexSync(bus, backup_dir=os.path.join(tmp, "backups"))
            result = sync.restore_codex(config_path=config, models_path=models,
                                        auth_path=auth, codex_bin="")
            self.assertTrue(result.get("ok"), result)
            with open(config, "r", encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("forced_login_method", text)
            self.assertNotIn("preferred_auth_method", text)
            self.assertNotIn("experimental_bearer_token", text)
            self.assertNotIn("sk-secret-123456", text)
            # Proxy routing must be gone too: otherwise a fresh login keeps
            # showing the agnes model and routes to a stopped local proxy.
            self.assertNotIn('model_provider = "agnes"', text)
            self.assertNotIn('model = "agnes-3.0-flash"', text)
            self.assertNotIn("127.0.0.1:15721", text)
            self.assertNotIn("[model_providers.agnes]", text)
            self.assertNotIn("[model_providers.custom]", text)
            # auth.json must be REMOVED: "{}" is parsed by Codex as the default
            # ChatGPT auth mode and still reports "Logged in using ChatGPT".
            self.assertFalse(os.path.exists(auth))
            data = result["data"]
            self.assertEqual(data["removed"]["top_keys"], 2)
            self.assertEqual(data["removed"]["provider_tokens"], 2)
            self.assertEqual(data["removed"]["local_providers"], 2)
            self.assertEqual(data["removed"]["model_keys"], 2)
            # No custom provider remains, so the default OpenAI provider applies
            # and Codex asks for login on its own.
            self.assertEqual(data["removed"]["requires_openai_auth_set"], 0)
            self.assertFalse(data["requires_openai_auth"])
            self.assertTrue(data["auth_removed"])
            self.assertTrue(data["logout"]["skipped"])
            self.assertTrue(os.path.exists(data["backups"]["config"]))
            self.assertTrue(os.path.exists(data["backups"]["auth"]))
            with open(data["backups"]["auth"], "r", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["OPENAI_API_KEY"], "sk-secret-123456")
            types = [e["type"] for e in bus.query("", 50, {})]
            self.assertIn("config.restored", types)

    def test_restore_runs_codex_logout(self):
        with tempfile.TemporaryDirectory() as tmp:
            config, auth, models = self._prepare(tmp)
            marker = os.path.join(tmp, "logout-called.txt")
            fake = os.path.join(tmp, "fake-codex")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write(f"#!/bin/sh\nprintf '%s\\n%s\\n' \"$1\" \"$CODEX_HOME\" > '{marker}'\necho 'Successfully logged out'\n")
            os.chmod(fake, 0o755)
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            sync = CodexSync(bus, backup_dir=os.path.join(tmp, "backups"))
            result = sync.restore_codex(config_path=config, models_path=models,
                                        auth_path=auth, codex_bin=fake)
            self.assertTrue(result.get("ok"), result)
            logout = result["data"]["logout"]
            self.assertTrue(logout["ok"], logout)
            self.assertEqual(logout["returncode"], 0)
            with open(marker, "r", encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            self.assertEqual(lines[0], "logout")
            self.assertEqual(os.path.realpath(lines[1]), os.path.realpath(tmp))
            self.assertFalse(os.path.exists(auth))

    def test_restore_missing_codex_bin_still_removes_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            config, auth, models = self._prepare(tmp)
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            sync = CodexSync(bus, backup_dir=os.path.join(tmp, "backups"))
            result = sync.restore_codex(config_path=config, models_path=models,
                                        auth_path=auth, codex_bin=os.path.join(tmp, "no-such-codex"))
            self.assertTrue(result.get("ok"), result)
            logout = result["data"]["logout"]
            self.assertFalse(logout["ok"])
            self.assertTrue(logout["skipped"])
            self.assertEqual(logout["reason"], "codex cli not found")
            self.assertFalse(os.path.exists(auth))
            self.assertTrue(result["data"]["auth_removed"])

    def test_restore_removes_local_provider_and_model_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = os.path.join(tmp, "config.toml")
            models = os.path.join(tmp, "models.json")
            with open(config, "w", encoding="utf-8") as fh:
                fh.write(
                    'model = "m"\n'
                    'model_provider = "agnes"\n'
                    'model_catalog_json = "~/.codex/models.json"\n'
                    'model_reasoning_effort = "high"\n\n'
                    '[model_providers.agnes]\n'
                    'name = "Agnes"\n'
                    'base_url = "http://127.0.0.1:15721/v1"\n'
                    'requires_openai_auth = false\n'
                    'experimental_bearer_token = "PROXY_MANAGED"\n\n'
                    '[desktop]\n'
                    'localeOverride = "zh-CN"\n'
                )
            with open(models, "w", encoding="utf-8") as fh:
                fh.write('{"models": []}\n')
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            sync = CodexSync(bus, backup_dir=os.path.join(tmp, "backups"))
            result = sync.restore_codex(config_path=config, models_path=models, codex_bin="")
            self.assertTrue(result.get("ok"), result)
            with open(config, "r", encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("model_provider", text)
            self.assertNotIn("model_catalog_json", text)
            self.assertNotIn("model =", text.replace("model_reasoning_effort", ""))
            self.assertNotIn("model_providers.agnes", text)
            self.assertNotIn("127.0.0.1:15721", text)
            self.assertNotIn("requires_openai_auth", text)
            self.assertNotIn("experimental_bearer_token", text)
            # Unrelated user settings are preserved.
            self.assertIn('model_reasoning_effort = "high"', text)
            self.assertIn("[desktop]", text)
            self.assertIn('localeOverride = "zh-CN"', text)
            self.assertEqual(result["data"]["removed"]["local_providers"], 1)
            self.assertEqual(result["data"]["removed"]["model_keys"], 3)

    def test_restore_keeps_non_local_provider_and_official_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = os.path.join(tmp, "config.toml")
            models = os.path.join(tmp, "models.json")
            with open(config, "w", encoding="utf-8") as fh:
                fh.write(
                    'model = "gpt-5.2-codex"\n'
                    'model_provider = "openrouter"\n\n'
                    '[model_providers.openrouter]\n'
                    'base_url = "https://openrouter.ai/api/v1"\n'
                    'env_key = "OPENROUTER_API_KEY"\n'
                )
            with open(models, "w", encoding="utf-8") as fh:
                fh.write('{"models": []}\n')
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            sync = CodexSync(bus, backup_dir=os.path.join(tmp, "backups"))
            result = sync.restore_codex(config_path=config, models_path=models, codex_bin="")
            self.assertTrue(result.get("ok"), result)
            with open(config, "r", encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn('model = "gpt-5.2-codex"', text)
            self.assertIn('model_provider = "openrouter"', text)
            self.assertIn("openrouter.ai", text)
            self.assertNotIn("env_key", text)
            self.assertEqual(result["data"]["removed"]["local_providers"], 0)
            self.assertEqual(result["data"]["removed"]["model_keys"], 0)
            self.assertTrue(result["data"]["requires_openai_auth"])

    def test_strip_managed_settings_ignores_non_local_config(self):
        text = 'model = "gpt-5"\nmodel_provider = "openai"\n'
        cleaned, removed = strip_managed_settings(text)
        self.assertEqual(cleaned, text)
        self.assertEqual(removed["local_providers"], 0)
        self.assertEqual(removed["model_keys"], 0)

    def test_ensure_openai_auth_required_sets_flag_on_active_provider(self):
        text = (
            'model = "m"\n'
            'model_provider = "agnes"\n\n'
            '[model_providers.agnes]\n'
            'base_url = "http://127.0.0.1:15721/v1"\n'
            'requires_openai_auth = false\n'
        )
        updated, changed = ensure_openai_auth_required(text)
        self.assertTrue(changed)
        self.assertIn("requires_openai_auth = true", updated)
        self.assertNotIn("requires_openai_auth = false", updated)
        updated2, changed2 = ensure_openai_auth_required('model = "gpt-5"\nmodel_provider = "openai"\n')
        self.assertFalse(changed2)
        self.assertEqual(updated2, 'model = "gpt-5"\nmodel_provider = "openai"\n')

    def test_restore_without_provider_section_leaves_config_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = os.path.join(tmp, "config.toml")
            models = os.path.join(tmp, "models.json")
            with open(config, "w", encoding="utf-8") as fh:
                fh.write('model = "gpt-5"\nmodel_provider = "openai"\n')
            with open(models, "w", encoding="utf-8") as fh:
                fh.write('{"models": []}\n')
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            sync = CodexSync(bus, backup_dir=os.path.join(tmp, "backups"))
            result = sync.restore_codex(config_path=config, models_path=models, codex_bin="")
            self.assertTrue(result.get("ok"), result)
            self.assertFalse(result["data"]["requires_openai_auth"])
            with open(config, "r", encoding="utf-8") as fh:
                self.assertIn('model_provider = "openai"', fh.read())

    def test_console_service_restore_codex(self):
        with tempfile.TemporaryDirectory() as tmp:
            config, auth, models = self._prepare(tmp)
            service = ConsoleService(tmp, port=free_port(), config_path=config, models_path=models)
            response = service.call("restore_codex", {})
            self.assertTrue(response.get("ok"), response)
            # A non-default config dir must never invoke the real codex CLI
            # (which would wipe the user's actual keyring credentials).
            self.assertTrue(response["data"]["logout"]["skipped"])
            self.assertEqual(response["data"]["logout"]["reason"], "non-default codex home")
            self.assertFalse(os.path.exists(auth))
            with open(config, "r", encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("sk-secret-123456", text)
            self.assertNotIn("forced_login_method", text)
            self.assertNotIn("127.0.0.1:15721", text)
            self.assertNotIn("model_provider", text)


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


def _agnes_runtime_for_reset():
    return Runtime.from_profile({
        "id": "reset", "provider_name": "agnes", "provider_url": "https://apihub.agnes-ai.com",
        "api_key": "", "model_codex": "agnes-3.0-flash", "model_upstream": "agnes-3.0-flash",
        "vendor_preset": "agnes", "image_mode": "prepass",
    })


class DeepSeekProviderTests(unittest.TestCase):
    """L1: DeepSeek 原生 Responses 直通（/responses、原生图片、custom 工具、能力目录）。"""

    def tearDown(self):
        proxy_core.bind_runtime(_agnes_runtime_for_reset())

    def _bind(self, preset="deepseek_flash", model="deepseek-flash", image_mode=None, url="https://api.deepseek.com"):
        profile = {
            "id": "ds", "vendor_preset": preset, "provider_name": "deepseek",
            "provider_url": url, "api_key": "sk-ds-key", "model_codex": model,
            "model_upstream": model, "display_name": model,
        }
        if image_mode:
            profile["image_mode"] = image_mode
        rt = Runtime.from_profile(profile)
        proxy_core.bind_runtime(rt)
        return rt

    def test_runtime_style_and_default_image_mode(self):
        flash = Runtime.from_profile({
            "id": "ds", "vendor_preset": "deepseek_flash", "provider_url": "https://api.deepseek.com",
            "api_key": "k", "model_codex": "deepseek-flash", "model_upstream": "deepseek-flash",
        })
        self.assertEqual(flash.provider_style, "deepseek")
        self.assertEqual(flash.image_mode, "native")
        pro = Runtime.from_profile({
            "id": "ds", "vendor_preset": "deepseek_v4_pro", "provider_url": "https://api.deepseek.com",
            "api_key": "k", "model_codex": "deepseek-v4-pro", "model_upstream": "deepseek-v4-pro",
        })
        self.assertEqual(pro.image_mode, "strip")
        # 手工 profile 仅填 deepseek.com URL 也识别为 deepseek 风格
        by_url = Runtime.from_profile({
            "id": "ds", "vendor_preset": "custom", "provider_url": "https://api.deepseek.com",
            "api_key": "k", "model_codex": "deepseek-flash", "model_upstream": "deepseek-flash",
        })
        self.assertEqual(by_url.provider_style, "deepseek")

    def test_upstream_url_strips_v1_and_model_mapping(self):
        self._bind(url="https://api.deepseek.com/v1")
        self.assertEqual(proxy_core._upstream_url("/v1/responses"), "https://api.deepseek.com/responses")
        self.assertEqual(proxy_core._upstream_url("/v1/chat/completions"), "https://api.deepseek.com/chat/completions")
        self.assertEqual(proxy_core.map_model("gpt-5.2"), "deepseek-flash")
        self.assertEqual(proxy_core.map_model("agnes-3.0-flash"), "deepseek-flash")
        self.assertEqual(proxy_core.map_model("deepseek-v4-pro"), "deepseek-v4-pro")
        # Agnes 路径保持原样
        proxy_core.bind_runtime(_agnes_runtime_for_reset())
        self.assertEqual(proxy_core._upstream_url("/v1/responses"), "https://apihub.agnes-ai.com/v1/responses")
        self.assertEqual(proxy_core.map_model("agnes-3.0-flash"), "agnes-3.0-flash")

    def test_sanitize_deepseek_native_keeps_images_and_custom_items(self):
        payload = {"input": [
            {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "看这张图"},
                {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
            ]},
            {"type": "custom_tool_call", "call_id": "c1", "name": "apply_patch", "input": "*** Begin Patch"},
            {"type": "custom_tool_call_output", "call_id": "c1", "output": [
                {"type": "input_text", "text": "done"},
                {"type": "input_image", "image_url": "data:image/png;base64,BBBB"},
            ]},
            {"type": "function_call_output", "call_id": "c2", "output": [
                {"type": "output_text", "text": "tool ok"},
            ]},
            {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "s"}],
             "content": [{"type": "reasoning_text", "text": "先看代码"}],
             "encrypted_content": "cipher",
             "internal_chat_message_metadata_passthrough": {"turn": 1}},
            {"type": "web_search_call", "id": "ws_1", "status": "completed"},
            {"type": "local_shell_call", "id": "sh_1"},
        ]}
        changed, notes, extracted = proxy_core.sanitize_input(
            payload, provider="deepseek", image_mode="native")
        self.assertTrue(changed)
        types = [it.get("type") for it in payload["input"]]
        self.assertEqual(types, ["message", "custom_tool_call", "custom_tool_call_output",
                                 "function_call_output", "reasoning", "web_search_call"])
        img_types = [seg.get("type") for seg in payload["input"][0]["content"]]
        self.assertEqual(img_types, ["input_text", "input_image"])
        self.assertEqual([seg.get("type") for seg in payload["input"][2]["output"]],
                         ["input_text", "input_image"])
        # function_call_output 不被压扁成字符串
        self.assertIsInstance(payload["input"][3]["output"], list)
        reasoning = payload["input"][4]
        self.assertEqual(set(reasoning.keys()), {"type", "id", "content"})
        self.assertEqual(reasoning["content"][0]["text"], "先看代码")
        self.assertNotIn("internal_chat_message_metadata_passthrough", json.dumps(payload))

    def test_sanitize_deepseek_strip_replaces_images_for_text_only_model(self):
        payload = {"input": [
            {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "看图"},
                {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
            ]},
            {"type": "function_call_output", "call_id": "c1", "output": [
                {"type": "input_image", "image_url": "data:image/png;base64,BBBB"},
            ]},
            {"type": "custom_tool_call", "call_id": "c2", "name": "apply_patch", "input": "x"},
        ]}
        changed, notes, _ = proxy_core.sanitize_input(payload, provider="deepseek", image_mode="strip")
        self.assertTrue(changed)
        self.assertNotIn("input_image", json.dumps(payload))
        self.assertEqual(payload["input"][0]["content"][1],
                         {"type": "input_text", "text": proxy_core.IMAGE_OMIT_TEXT})
        self.assertEqual(payload["input"][1]["output"][0]["text"], proxy_core.IMAGE_OMIT_TEXT)
        self.assertEqual(payload["input"][2]["type"], "custom_tool_call")

    def test_flatten_tools_deepseek_keeps_native_tool_types(self):
        tools = [
            {"type": "function", "name": "read", "parameters": {}},
            {"type": "custom", "name": "apply_patch", "description": "patch"},
            {"type": "web_search"},
            {"type": "web_search_preview"},
            {"type": "tool_search", "execution": "client"},
            {"type": "deepseek_web_search"},
            {"type": "namespace", "name": "ns", "tools": [{"type": "function", "name": "sub", "parameters": {}}]},
        ]
        out, ns_map = proxy_core.flatten_tools(tools, provider="deepseek")
        self.assertEqual([t.get("type") for t in out],
                         ["function", "custom", "web_search", "web_search", "tool_search",
                          "deepseek_web_search", "function"])
        self.assertEqual(out[1]["name"], "apply_patch")
        self.assertEqual(out[-1]["name"], "ns__sub")
        self.assertEqual(ns_map, {"ns__sub": "ns"})
        # Agnes 仍把 web_search 改名为 web_search_preview
        agnes_out, _ = proxy_core.flatten_tools([{"type": "web_search"}], provider="agnes")
        self.assertEqual(agnes_out[0]["type"], "web_search_preview")

    def test_rewrite_request_deepseek_native_image_stays_responses(self):
        self._bind(preset="deepseek_flash", model="deepseek-flash", image_mode="native")
        body = json.dumps({
            "model": "gpt-5.2", "instructions": "You are Codex.", "stream": True,
            "input": [{"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "修这个重叠"},
                {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
            ]}],
            "tools": [{"type": "custom", "name": "apply_patch"}],
        }).encode()
        new_body, ns_map, changed, chat_mode = proxy_core.rewrite_request(body, "deepseek-flash")
        out = json.loads(new_body)
        self.assertTrue(changed)
        self.assertFalse(chat_mode)  # 不切 Chat 协议桥
        self.assertEqual(out["model"], "deepseek-flash")
        self.assertNotIn("messages", out)
        self.assertEqual(out["input"][0]["content"][1]["type"], "input_image")
        self.assertEqual(out["tools"][0]["type"], "custom")
        self.assertIn(proxy_core.TURN_RULE_MARK, out["instructions"])

    def test_models_document_deepseek_capabilities(self):
        doc = {"models": [{
            "slug": "agnes-3.0-flash", "display_name": "Agnes", "base_instructions": "KEEP AGNES",
            "priority": 1, "experimental_supported_tools": [], "context_window": 512000,
        }]}
        flash = {
            "vendor_preset": "deepseek_flash", "model_codex": "deepseek-flash",
            "model_upstream": "deepseek-flash", "display_name": "DeepSeek Flash",
            "context_window": 1048576,
        }
        result = update_models_document(doc, flash)
        entry = next(m for m in result["models"] if m["slug"] == "deepseek-flash")
        self.assertEqual(entry["input_modalities"], ["text", "image"])
        self.assertEqual(entry["context_window"], 1048576)
        self.assertEqual([l["effort"] for l in entry["supported_reasoning_levels"]], ["low", "high", "max"])
        self.assertEqual(entry["default_reasoning_level"], "high")
        self.assertEqual(entry["apply_patch_tool_type"], "freeform")
        self.assertEqual(entry["shell_type"], "shell_command")
        self.assertTrue(entry["supports_search_tool"])
        self.assertTrue(entry["supports_image_detail_original"])
        self.assertTrue(entry["supports_reasoning_summaries"])
        # Codex 解析 models.json 的必填字段：缺任意一个都会导致整个目录解析失败、
        # Codex 无法启动（v0.5.2 修复的回归点）
        self.assertEqual(entry["priority"], 2)
        self.assertEqual(entry["experimental_supported_tools"], [])
        # base_instructions 必须继承（Codex 要求 base_instructions 或 model_messages）
        self.assertEqual(entry["base_instructions"], "KEEP AGNES")
        # 原有 Agnes 条目保持不动
        self.assertEqual(result["models"][0]["base_instructions"], "KEEP AGNES")

        pro = {
            "vendor_preset": "deepseek_v4_pro", "model_codex": "deepseek-v4-pro",
            "model_upstream": "deepseek-v4-pro", "display_name": "DeepSeek V4 Pro",
            "context_window": 1048576,
        }
        result2 = update_models_document(result, pro)
        pro_entry = next(m for m in result2["models"] if m["slug"] == "deepseek-v4-pro")
        self.assertEqual(pro_entry["input_modalities"], ["text"])
        self.assertFalse(pro_entry["supports_search_tool"])
        self.assertFalse(pro_entry["supports_image_detail_original"])

    def test_models_document_repairs_legacy_entry_missing_required_fields(self):
        """旧版本生成的不完整条目（缺 priority/experimental_supported_tools/base_instructions）
        在下次同步时必须被补全，否则 Codex 启动解析 models.json 直接报错。"""
        doc = {"models": [
            {"slug": "agnes-3.0-flash", "priority": 1, "experimental_supported_tools": [],
             "base_instructions": "CODEX BASE"},
            {"slug": "deepseek-flash", "display_name": "DeepSeek Flash", "context_window": 1048576},
        ]}
        profile = {"vendor_preset": "deepseek_flash", "model_codex": "deepseek-flash",
                   "model_upstream": "deepseek-flash", "display_name": "DeepSeek Flash"}
        result = update_models_document(doc, profile)
        entry = next(m for m in result["models"] if m["slug"] == "deepseek-flash")
        self.assertIsInstance(entry["priority"], int)
        self.assertEqual(entry["priority"], 2)
        self.assertEqual(entry["experimental_supported_tools"], [])
        self.assertEqual(entry["base_instructions"], "CODEX BASE")
        self.assertEqual(entry["shell_type"], "shell_command")

    def test_relay_stream_accepts_response_incomplete_as_terminal(self):
        """DeepSeek 以 response.incomplete 收尾（达到 max_output_tokens）不是错误。"""
        class FakeResp:
            def __init__(self, raw):
                self.raw = raw

            def read(self, n=4096):
                if self.raw:
                    out, self.raw = self.raw[:n], self.raw[n:]
                    return out
                return b""

            def close(self):
                pass

        rt = Runtime(profile_id="ds_inc", vendor_preset="deepseek_flash", provider_name="deepseek",
                     upstream="https://api.deepseek.com", api_key="k", model_codex="deepseek-flash",
                     model_upstream="deepseek-flash", image_mode="native", min_interval=0.0)
        proxy_core.bind_runtime(rt)
        proxy_core.set_request_context(rt, "req_ds_incomplete", "POST", "/v1/responses")
        handler = proxy_core.Handler.__new__(proxy_core.Handler)
        handler.path = "/v1/responses"
        handler.wfile = io.BytesIO()
        handler.close_connection = False
        events = [
            {"type": "response.created", "response": {"id": "r1", "status": "in_progress", "output": []}},
            {"type": "response.output_text.delta", "delta": "已完成的正文"},
            {"type": "response.output_text.done", "text": "已完成的正文"},
            {"type": "response.incomplete", "response": {"id": "r1", "status": "incomplete", "output": [],
                                                          "incomplete_details": {"reason": "max_output_tokens"}}},
        ]
        raw = b"\n\n".join(b"data: " + json.dumps(e, ensure_ascii=False).encode() for e in events) + b"\n\n"
        body = json.dumps({"model": "deepseek-flash", "input": []}).encode()
        handler._relay_stream_impl(FakeResp(raw), body, {}, {}, time.monotonic(), 0)
        out = handler.wfile.getvalue()
        self.assertIn(b'"type": "response.incomplete"', out)
        self.assertNotIn(b"upstream_stream_incomplete", out)
        self.assertEqual(proxy_core._thread_ctx.status, "success")

    def test_health_models_url_deepseek(self):
        from proxy_ui.health import models_url
        self.assertEqual(models_url("https://api.deepseek.com", "deepseek_flash"),
                         "https://api.deepseek.com/models")
        self.assertEqual(models_url("https://api.deepseek.com/v1", "deepseek_v4_pro"),
                         "https://api.deepseek.com/models")
        self.assertEqual(models_url("https://apihub.agnes-ai.com"), "https://apihub.agnes-ai.com/v1/models")

    def test_console_test_profile_uses_form_key_and_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = ConsoleService(tmp, port=free_port())
            service.call("save_profile", {"profile": {
                "id": "ds_test", "name": "DeepSeek Flash", "vendor_preset": "deepseek_flash",
                "provider_name": "deepseek", "provider_url": "https://api.deepseek.com",
                "model_codex": "deepseek-flash", "model_upstream": "deepseek-flash",
                "api_key": "",
            }})
            captured = {}

            def fake_test(profile):
                captured.update(profile)
                return {"ok": True, "status_code": 200, "duration_ms": 1, "error": ""}

            with mock.patch("proxy_ui.api.test_profile", side_effect=fake_test):
                resp = service.call("test_profile", {
                    "profile_id": "ds_test",
                    "profile": {"api_key": "sk-form-key", "provider_url": "https://api.deepseek.com",
                                "model_codex": "deepseek-flash"},
                })
            self.assertTrue(resp["ok"], resp)
            self.assertEqual(captured.get("api_key"), "sk-form-key")
            # 表单未提交 Key 时回退到已保存的 Key
            captured.clear()
            service.call("save_profile", {"profile": {"id": "ds_test", "api_key": "sk-saved-key"}})
            with mock.patch("proxy_ui.api.test_profile", side_effect=fake_test):
                service.call("test_profile", {"profile_id": "ds_test", "profile": {"api_key": ""}})
            self.assertEqual(captured.get("api_key"), "sk-saved-key")
            # 未保存（id 不存在）也能用表单值测试
            captured.clear()
            with mock.patch("proxy_ui.api.test_profile", side_effect=fake_test):
                resp = service.call("test_profile", {
                    "profile_id": "missing_id",
                    "profile": {"provider_url": "https://api.deepseek.com",
                                "model_codex": "deepseek-flash", "api_key": "sk-unsaved"},
                })
            self.assertTrue(resp["ok"], resp)
            self.assertEqual(captured.get("api_key"), "sk-unsaved")
            self.assertEqual(captured.get("provider_url"), "https://api.deepseek.com")


class DeepSeekRelayTests(unittest.TestCase):
    """端到端：DeepSeek 风格运行时把 /v1/responses 归一成 /responses 并保留原生图片与工具。"""

    class _CaptureHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        captured = []

        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            DeepSeekRelayTests._CaptureHandler.captured.append({
                "path": self.path,
                "auth": self.headers.get("Authorization", ""),
                "body": raw,
            })
            payload = json.dumps({"id": "resp_ds", "object": "response", "status": "completed",
                                  "model": "deepseek-flash", "output": []}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    def test_relay_uses_root_responses_and_keeps_native_image(self):
        DeepSeekRelayTests._CaptureHandler.captured.clear()
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), self._CaptureHandler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        proxy_port = free_port()
        runtime = Runtime.from_profile({
            "id": "ds_it", "vendor_preset": "deepseek_flash", "provider_name": "deepseek",
            "provider_url": "http://127.0.0.1:%d/v1" % upstream.server_address[1],
            "api_key": "sk-ds-test", "model_codex": "deepseek-flash", "model_upstream": "deepseek-flash",
            "image_mode": "native", "upstream_proxy": "", "min_interval": 0, "rpm_limit": 0,
            "max_concurrent": 2, "retries": 1,
        })
        server = proxy_core.make_server(runtime, host="127.0.0.1", port=proxy_port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            opener = proxy_core.urllib.request.build_opener(proxy_core.urllib.request.ProxyHandler({}))
            body = json.dumps({
                "model": "deepseek-flash", "stream": False,
                "input": [{"type": "message", "role": "user", "content": [
                    {"type": "input_text", "text": "看图"},
                    {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
                ]}],
                "tools": [{"type": "custom", "name": "apply_patch"}],
            }).encode()
            req = proxy_core.urllib.request.Request(
                "http://127.0.0.1:%d/v1/responses" % proxy_port, data=body, method="POST",
                headers={"Content-Type": "application/json", "Authorization": "Bearer codex-login"},
            )
            resp = opener.open(req, timeout=5)
            self.assertEqual(resp.status, 200)
            resp.read()
            resp.close()
            self.assertEqual(len(self._CaptureHandler.captured), 1)
            cap = self._CaptureHandler.captured[0]
            self.assertEqual(cap["path"], "/responses")
            self.assertEqual(cap["auth"], "Bearer sk-ds-test")
            sent = json.loads(cap["body"])
            self.assertEqual(sent["model"], "deepseek-flash")
            self.assertEqual(sent["input"][0]["content"][1]["type"], "input_image")
            self.assertEqual(sent["tools"][0]["type"], "custom")
        finally:
            server.shutdown()
            server.server_close()
            upstream.shutdown()
            upstream.server_close()
            proxy_core.bind_runtime(_agnes_runtime_for_reset())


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


class StopPropagationTests(unittest.TestCase):
    """停止后残留 handler 必须立即放弃，不再续跑 / 重试（停了还在发请求的回归）。"""

    def test_stop_signal_interrupts_wait_and_rate_acquire(self):
        rt = Runtime(profile_id="stop", provider_name="agnes", upstream="http://127.0.0.1",
                     api_key="k", model_codex="m", model_upstream="m")
        proxy_core.bind_runtime(rt)
        proxy_core.set_request_context(rt, "req_stop_unit", "POST", "/v1/responses")
        self.assertFalse(proxy_core._is_stopped())
        self.assertFalse(proxy_core._sleep_or_stop(0.01))
        rt.stop_event.set()
        self.assertTrue(proxy_core._is_stopped())
        t0 = time.monotonic()
        self.assertTrue(proxy_core._sleep_or_stop(60))
        self.assertLess(time.monotonic() - t0, 1.0, "停止后等待必须立刻返回")
        with self.assertRaises(proxy_core.ProxyStopped):
            proxy_core._rate_acquire()

    def test_close_all_upstream_responses(self):
        class DummyResp:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        resp = DummyResp()
        proxy_core._track_resp(resp)
        self.assertGreaterEqual(proxy_core.close_all_upstream_responses(), 1)
        self.assertTrue(resp.closed, "stop() 必须能打断在途 resp.read()")

    def test_stop_prevents_empty_turn_auto_continue(self):
        """空回合 + 已停止：绝不再向 Agnes 发续跑请求。"""

        class FakeResp:
            def __init__(self, raw):
                self.raw = raw
                self.closed = False

            def read(self, n=4096):
                if self.raw:
                    out, self.raw = self.raw[:n], self.raw[n:]
                    return out
                return b""

            def close(self):
                self.closed = True

        rt = Runtime(profile_id="stop2", provider_name="agnes", upstream="http://127.0.0.1",
                     api_key="k", model_codex="m", model_upstream="m", min_interval=0.0)
        proxy_core.bind_runtime(rt)
        proxy_core.set_request_context(rt, "req_stop_auto", "POST", "/v1/responses")
        handler = proxy_core.Handler.__new__(proxy_core.Handler)
        handler.path = "/v1/responses"
        handler.wfile = io.BytesIO()
        handler.close_connection = False

        raw = b'data: {"type":"response.completed","response":{"id":"x","status":"completed","output":[]}}'
        body = json.dumps({"model": "m", "input": []}).encode("utf-8")
        rt.stop_event.set()
        with mock.patch.object(proxy_core, "_open_with_ratelimit") as upstream_open:
            handler._relay_stream_impl(FakeResp(raw), body, {}, {}, time.monotonic(), 2)
            upstream_open.assert_not_called()

    def test_controller_stop_sets_runtime_stop_event(self):
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        proxy_port = free_port()
        with tempfile.TemporaryDirectory() as tmp:
            bus = EventBus(os.path.join(tmp, "events.jsonl"))
            store = ConfigStore(os.path.join(tmp, "profiles.json"), os.path.join(tmp, "config.toml"))
            profile = store.get_profile()
            profile.update({
                "id": "stop-ev", "provider_name": "agnes",
                "provider_url": "http://127.0.0.1:%d" % upstream.server_address[1],
                "api_key": "sk-user-key", "model_codex": "m", "model_upstream": "mock-model",
                "upstream_proxy": "", "min_interval": 0, "retries": 1, "max_concurrent": 2,
            })
            store.save_profile(profile)
            controller = ProxyController(store, bus, port=proxy_port)
            self.assertTrue(controller.start("stop-ev").get("started"))
            runtime = controller.server.runtime
            controller.stop()
            self.assertTrue(runtime.stop_event.is_set(), "stop() 必须置位那一代 runtime 的停止信号")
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


class RateLimitRegressionTests(unittest.TestCase):
    """Agnes 免费档 10 RPM：滑动窗口限流 + 429 长退避 + 重试不复用脏 Request。"""

    def _bind(self, **kw):
        params = dict(profile_id="rl", provider_name="agnes", upstream="https://apihub.agnes-ai.com",
                      api_key="k", model_codex="m", model_upstream="m", min_interval=0.0,
                      max_concurrent=1, rpm_limit=0, retries=4)
        params.update(kw)
        rt = Runtime(**params)
        proxy_core.bind_runtime(rt)
        proxy_core.set_request_context(rt, "req_rl", "POST", "/v1/responses")
        return rt

    @staticmethod
    def _reset_rate_state():
        proxy_core._rate_last[0] = 0.0
        proxy_core._rpm_times.clear()
        proxy_core._cooldown_until[0] = 0.0

    def test_retry_rebuilds_clean_request_and_uses_long_429_backoff(self):
        self._bind(retries=4)
        self._reset_rate_state()
        calls = []
        sleeps = []

        class FakeResp:
            status = 200

            def close(self):
                pass

        def fake_open(req, timeout=300):
            calls.append((req.get_method(), req.type, req.selector, req.data, id(req)))
            if len(calls) == 1:
                # 模拟 urllib ProxyHandler 原地改写 Request（type/selector/host）
                req.set_proxy("127.0.0.1:1087", "http")
                raise proxy_core.urllib.error.HTTPError(
                    req.full_url, 429, "rate limited", {"Retry-After": None},
                    io.BytesIO(b'{"error":"rl"}'))
            if len(calls) == 2:
                raise proxy_core.urllib.error.HTTPError(
                    req.full_url, 429, "rate limited", {"Retry-After": None},
                    io.BytesIO(b'{"error":"rl"}'))
            return FakeResp()

        req = proxy_core.urllib.request.Request(
            "https://apihub.agnes-ai.com/v1/responses", data=b'{"x":1}', method="POST",
            headers={"Content-Type": "application/json", "Content-Length": "7"})
        with mock.patch.object(proxy_core, "_opener", mock.Mock(open=fake_open)), \
             mock.patch.object(proxy_core, "_rate_acquire"), \
             mock.patch.object(proxy_core, "_rate_release"), \
             mock.patch.object(proxy_core, "_sleep_or_stop",
                               side_effect=lambda d: sleeps.append(d) or False):
            resp = proxy_core._open_with_ratelimit(req, "upstream /v1/responses")
        self.assertEqual(resp.status, 200)
        self.assertEqual(len(calls), 3)
        for method, rtype, selector, data, _rid in calls:
            self.assertEqual(method, "POST")
            self.assertEqual(rtype, "https", "重试必须保持 HTTPS（未退化成明文绝对 URL）")
            self.assertEqual(selector, "/v1/responses")
            self.assertEqual(data, b'{"x":1}')
        self.assertEqual(len({c[4] for c in calls}), 3, "每次重试必须重建 Request")
        self.assertGreaterEqual(sleeps[0], 10.0, "429 首次退避至少 10s")
        self.assertGreaterEqual(sleeps[1], 20.0, "429 二次退避至少 20s")
        self.assertLessEqual(sleeps[-1], 60.0)

    def test_rpm_sliding_window_blocks_requests_beyond_limit(self):
        self._bind(max_concurrent=1, rpm_limit=2)
        self._reset_rate_state()
        old_window = proxy_core.RATE_RPM_WINDOW
        proxy_core.RATE_RPM_WINDOW = 0.5
        try:
            proxy_core._rate_acquire()
            proxy_core._rate_release()
            proxy_core._rate_acquire()
            proxy_core._rate_release()
            t0 = time.monotonic()
            proxy_core._rate_acquire()
            proxy_core._rate_release()
            self.assertGreaterEqual(time.monotonic() - t0, 0.4, "第 3 个请求必须等待滑动窗口空位")
            self.assertLessEqual(len(proxy_core._rpm_times), 2)
        finally:
            proxy_core.RATE_RPM_WINDOW = old_window
            proxy_core.RATE_RPM_LIMIT = 0

    def test_defaults_match_free_tier_rpm(self):
        default_rt = Runtime(profile_id="d", provider_name="agnes", upstream="https://x",
                             api_key="k", model_codex="m", model_upstream="m")
        self.assertEqual(default_rt.min_interval, 6.5)
        self.assertEqual(default_rt.max_concurrent, 1)
        self.assertEqual(default_rt.rpm_limit, 9)
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(os.path.join(tmp, "profiles.json"), os.path.join(tmp, "config.toml"))
            profile = store.get_profile()
            self.assertEqual(profile["min_interval"], 6.5)
            self.assertEqual(profile["max_concurrent"], 1)
            self.assertEqual(profile["rpm_limit"], 9)


if __name__ == "__main__":
    unittest.main(verbosity=2)
