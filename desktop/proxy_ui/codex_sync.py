#!/usr/bin/env python3
"""Transactional Codex config synchronization."""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import time
from typing import Any, Dict, Optional, Tuple

try:
    import tomllib  # Python 3.11+
except Exception:  # pragma: no cover - fallback for older interpreters
    tomllib = None


DEFAULT_CODEX_DIR = os.path.join(os.path.expanduser("~"), ".codex")


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _assign_line(key: str, value: Any, comment: str = "") -> str:
    return "%s = %s%s" % (key, _toml_value(value), (" " + comment) if comment else "")


def _set_assignment(block: str, key: str, value: Any) -> str:
    pattern = re.compile(r'(?m)^(\s*%s\s*=\s*)(.*?)(\s*(?:#.*)?)$' % re.escape(key))
    replacement = lambda m: m.group(1) + _toml_value(value) + m.group(3)
    if pattern.search(block):
        return pattern.sub(replacement, block, count=1)
    return block.rstrip() + "\n" + _assign_line(key, value) + "\n"


def replace_top_assignments(text: str, values: Dict[str, Any]) -> str:
    for key, value in values.items():
        text = _set_assignment(text, key, value)
    return text


def provider_header(provider_name: str) -> str:
    name = provider_name or "agnes"
    if re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return "[model_providers.%s]" % name
    escaped = name.replace('"', '\\"')
    return '[model_providers."%s"]' % escaped


def find_provider_block(text: str, provider_name: str):
    wanted = provider_name or "agnes"
    pattern = re.compile(
        r'(?ms)^\[model_providers\.(?:"([^"]+)"|([A-Za-z0-9_.-]+))\]\s*$\n?(.*?)(?=^\[|\Z)'
    )
    for match in pattern.finditer(text):
        name = match.group(1) or match.group(2)
        if name == wanted:
            return match
    return None


def upsert_provider_section(text: str, provider_name: str, fields: Dict[str, Any]) -> str:
    header = provider_header(provider_name)
    match = find_provider_block(text, provider_name)
    if match is None:
        block = ""
        for key, value in fields.items():
            block += _assign_line(key, value) + "\n"
        addition = "\n" + header + "\n" + block
        if text and not text.endswith("\n"):
            text += "\n"
        return text + addition

    block = match.group(3) or ""
    for key, value in fields.items():
        block = _set_assignment(block, key, value)
    replacement = header + "\n" + block.rstrip() + "\n\n"
    return text[:match.start()] + replacement + text[match.end():]


def build_config_text(original: str, profile: Dict[str, Any], port: int) -> str:
    # No provider section may retain a real key after migration.  The console
    # is the only holder of upstream credentials.
    text = re.sub(
        r'(?m)^(\s*experimental_bearer_token\s*=\s*)"[^"]*"',
        lambda m: m.group(1) + '"PROXY_MANAGED"',
        original,
    )
    text = replace_top_assignments(text, {
        "model": profile.get("model_codex") or profile.get("model_upstream"),
        "model_provider": profile.get("provider_name") or "agnes",
    })
    provider_fields = {
        "name": profile.get("display_name") or profile.get("name") or "Codex Spring",
        "base_url": "http://127.0.0.1:%d/v1" % int(port),
        "wire_api": profile.get("wire_api") or "responses",
        "experimental_bearer_token": "PROXY_MANAGED",
        "request_max_retries": 4,
        "stream_max_retries": 5,
        "stream_idle_timeout_ms": 300000,
    }
    return upsert_provider_section(text, profile.get("provider_name") or "agnes", provider_fields)


def validate_config_text(text: str) -> bool:
    if tomllib is not None:
        parsed = tomllib.loads(text)
        return isinstance(parsed, dict)
    return bool(re.search(r'(?m)^\s*model\s*=', text)) and bool(re.search(r'(?m)^\s*model_provider\s*=', text))


def _reasoning_levels(profile: Dict[str, Any]):
    levels = profile.get("reasoning_levels") or ["low", "medium", "high", "xhigh"]
    descriptions = {
        "low": "Fast responses",
        "medium": "Balanced speed and reasoning",
        "high": "Deeper reasoning",
        "xhigh": "Deepest reasoning",
    }
    return [{"effort": str(level), "description": descriptions.get(str(level), "Configured by Codex Spring")}
            for level in levels]


def update_models_document(document: Dict[str, Any], profile: Dict[str, Any]) -> Dict[str, Any]:
    document = copy.deepcopy(document)
    models = document.get("models")
    if not isinstance(models, list):
        models = []
    slug = profile.get("model_codex") or profile.get("model_upstream")
    index = next((i for i, m in enumerate(models) if isinstance(m, dict) and m.get("slug") == slug), -1)
    if index >= 0:
        entry = models[index]
    elif models:
        entry = copy.deepcopy(models[0])
    else:
        entry = {}
    context = int(profile.get("context_window") or 512000)
    entry.update({
        "slug": slug,
        "display_name": profile.get("display_name") or profile.get("name") or slug,
        "description": "%s - configured by Codex Spring Console." % (profile.get("display_name") or slug),
        "visibility": "list",
        "supported_in_api": True,
        "context_window": context,
        "max_output_tokens": int(profile.get("max_output_tokens") or 65536),
        "default_reasoning_level": "medium",
        "supported_reasoning_levels": _reasoning_levels(profile),
        "supports_parallel_tool_calls": True,
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
        "auto_compact_token_limit": int(profile.get("auto_compact_token_limit") or min(460000, context * 9 // 10)),
        "effective_context_window_percent": int(profile.get("effective_context_window_percent") or 90),
    })
    if index >= 0:
        models[index] = entry
    else:
        models.append(entry)
    document["models"] = models
    return document


def _atomic_write(path: str, content: str, mode: int = 0o600) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".codex-sync-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def backup_file(path: str, backup_dir: str) -> str:
    os.makedirs(backup_dir, exist_ok=True)
    if not os.path.exists(path):
        return ""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = os.path.basename(path) + ".bak-" + stamp
    dest = os.path.join(backup_dir, name)
    with open(path, "r", encoding="utf-8") as src:
        content = src.read()
    _atomic_write(dest, content, 0o600)
    return dest


class CodexSync:
    def __init__(self, event_bus, backup_dir: Optional[str] = None):
        self.event_bus = event_bus
        self.backup_dir = backup_dir or os.path.join(
            os.path.expanduser("~"), ".codex", "agnes-proxy", "proxy_ui", "backups")

    @staticmethod
    def _paths(config_path: Optional[str], models_path: Optional[str]) -> Tuple[str, str]:
        config_path = config_path or os.path.join(DEFAULT_CODEX_DIR, "config.toml")
        if models_path:
            return config_path, models_path
        models_path = os.path.join(DEFAULT_CODEX_DIR, "models.json")
        try:
            with open(config_path, "r", encoding="utf-8") as fh:
                m = re.search(r'(?m)^\s*model_catalog_json\s*=\s*"([^"]+)"', fh.read())
            if m:
                candidate = os.path.expanduser(m.group(1))
                if os.path.exists(candidate):
                    models_path = candidate
        except Exception:
            pass
        return config_path, models_path

    def apply_profile(self, profile: Dict[str, Any], port: int, controller, store,
                      config_path: Optional[str] = None,
                      models_path: Optional[str] = None) -> Dict[str, Any]:
        config_path, models_path = self._paths(config_path, models_path)
        old_id = store.get_active_id()
        try:
            with open(config_path, "r", encoding="utf-8") as fh:
                old_config = fh.read()
            with open(models_path, "r", encoding="utf-8") as fh:
                old_models = fh.read()
        except Exception as exc:
            return {"ok": False, "error": "cannot read Codex config: %s" % exc}

        backup_file(config_path, self.backup_dir)
        backup_file(models_path, self.backup_dir)

        try:
            new_config = build_config_text(old_config, profile, port)
            if not validate_config_text(new_config):
                raise ValueError("generated config.toml failed validation")
            old_models_doc = json.loads(old_models)
            new_models_doc = update_models_document(old_models_doc, profile)
            new_models = json.dumps(new_models_doc, ensure_ascii=False, indent=2) + "\n"
            json.loads(new_models)

            _atomic_write(config_path, new_config)
            _atomic_write(models_path, new_models, mode=0o644)
            store.activate_profile(profile["id"])

            result = controller.restart(profile["id"])
            if not result.get("started"):
                raise RuntimeError(result.get("error") or "proxy restart failed")

            self.event_bus.emit({
                "type": "config.applied",
                "level": "info",
                "status": "success",
                "message": "Codex config applied",
                "data": {
                    "profile_id": profile["id"],
                    "provider": profile.get("provider_name"),
                    "model": profile.get("model_codex"),
                    "port": port,
                },
            })
            return {"ok": True, "data": {"profile_id": profile["id"], "state": result.get("state")}}
        except Exception as exc:
            rollback_errors = []
            try:
                _atomic_write(config_path, old_config)
                _atomic_write(models_path, old_models, mode=0o644)
            except Exception as rb_exc:
                rollback_errors.append(str(rb_exc))
            try:
                store.activate_profile(old_id)
                controller.restart(old_id)
            except Exception as rb_exc:
                rollback_errors.append(str(rb_exc))
            self.event_bus.emit({
                "type": "config.rolled_back",
                "level": "error",
                "status": "upstream_error",
                "message": "Codex config apply failed; rolled back",
                "data": {"profile_id": profile.get("id"), "error": str(exc),
                         "rollback_errors": rollback_errors},
            })
            return {"ok": False, "error": str(exc), "rollback_errors": rollback_errors}

    @staticmethod
    def config_snippet(profile: Dict[str, Any], port: int) -> str:
        text = '# ~/.codex/config.toml\nmodel = "%s"\nmodel_provider = "%s"\n\n' % (
            profile.get("model_codex") or profile.get("model_upstream"),
            profile.get("provider_name") or "agnes",
        )
        text += provider_header(profile.get("provider_name") or "agnes") + "\n"
        fields = {
            "name": profile.get("display_name") or profile.get("name") or "Codex Spring",
            "base_url": "http://127.0.0.1:%d/v1" % int(port),
            "wire_api": profile.get("wire_api") or "responses",
            "experimental_bearer_token": "PROXY_MANAGED",
            "request_max_retries": 4,
            "stream_max_retries": 5,
            "stream_idle_timeout_ms": 300000,
        }
        for key, value in fields.items():
            text += _assign_line(key, value) + "\n"
        return text
