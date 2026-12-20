#!/usr/bin/env python3
"""Profile storage and migration helpers."""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import time
from typing import Any, Dict, List, Optional

from .redact import mask_key

DEFAULT_PROFILE_ID = "agnes_flash"
DEFAULT_UPSTREAM = "https://apihub.agnes-ai.com"

# 新建配置档时选定模型厂商（预设）；创建后不可更换：
# - 任何已有配置档都保留原 vendor_preset；
# - 内置预设（Agnes / DeepSeek）还锁定 provider 与模型身份字段，以及预设专属的协议/图片模式。
KNOWN_VENDOR_PRESETS = ("agnes", "deepseek_flash", "deepseek_v4_pro", "openai", "custom")
BUILTIN_VENDOR_PRESETS = ("agnes", "deepseek_flash", "deepseek_v4_pro")
LOCKED_IDENTITY_FIELDS = ("provider_name", "provider_url", "model_codex", "model_upstream")
PRESET_LOCKED_RUNTIME_FIELDS = {
    "deepseek_flash": ("wire_api", "image_mode"),
    "deepseek_v4_pro": ("wire_api", "image_mode"),
}


def infer_vendor_preset(profile: Dict[str, Any]) -> str:
    """Resolve the model-vendor preset for old profiles that predate the field."""
    preset = str(profile.get("vendor_preset") or "").strip().lower()
    if preset in KNOWN_VENDOR_PRESETS:
        return preset
    url = str(profile.get("provider_url") or "").lower()
    model = str(profile.get("model_codex") or profile.get("model_upstream") or "").lower()
    if preset.startswith("deepseek") or "deepseek.com" in url:
        return "deepseek_v4_pro" if "pro" in model else "deepseek_flash"
    if preset == "agnes" or "agnes-ai.com" in url:
        return "agnes"
    return "custom"


def default_profiles_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".codex", "agnes-proxy", "proxy-ui", "profiles.json")


def _now_slug() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".profiles-", suffix=".json", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def _read_codex_bootstrap(config_path: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {}
    try:
        with open(config_path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except Exception:
        return info

    def top(key: str) -> str:
        m = re.search(r'(?m)^\s*%s\s*=\s*"([^"]*)"' % re.escape(key), text)
        return m.group(1) if m else ""

    info["model_codex"] = top("model")
    provider = top("model_provider") or "agnes"
    info["provider_name"] = provider
    header_pattern = re.compile(
        r'(?ms)^\[model_providers\.(?:"([^"]+)"|([A-Za-z0-9_.-]+))\]\s*$(.*?)(?=^\[|\Z)'
    )
    for match in header_pattern.finditer(text):
        name = match.group(1) or match.group(2)
        if name != provider:
            continue
        block = match.group(3) or ""
        for key in ("base_url", "wire_api", "experimental_bearer_token"):
            m = re.search(r'(?m)^\s*%s\s*=\s*"([^"]*)"' % re.escape(key), block)
            if m:
                info[key] = m.group(1)
    return info


def default_profile(config_path: Optional[str] = None) -> Dict[str, Any]:
    bootstrap = _read_codex_bootstrap(config_path or os.path.join(os.path.expanduser("~"), ".codex", "config.toml"))
    key = bootstrap.get("experimental_bearer_token") or ""
    if key.upper() == "PROXY_MANAGED":
        key = ""
    model = bootstrap.get("model_codex") or "agnes-3.0-flash"
    return {
        "id": DEFAULT_PROFILE_ID,
        "name": "Agnes Flash",
        "vendor_preset": "agnes",
        "provider_name": bootstrap.get("provider_name") or "agnes",
        "provider_url": DEFAULT_UPSTREAM,
        "api_key": key,
        "wire_api": bootstrap.get("wire_api") or "responses",
        "model_codex": model,
        "model_upstream": model,
        "display_name": "Agnes 3.0 Flash",
        "context_window": 512000,
        "max_output_tokens": 65536,
        "reasoning_levels": ["low", "medium", "high", "xhigh"],
        "image_mode": "prepass",
        "max_concurrent": 1,
        "min_interval": 6.5,
        "rpm_limit": 9,
        "retries": 6,
        "upstream_proxy": os.environ.get("AGNES_PROXY", "http://127.0.0.1:1087"),
        "features": {
            "namespace_flatten": True,
            "reasoning_passthrough": True,
            "tool_choice_fix": True,
            "vision_prepass": True,
            "auto_continue": True,
        },
    }


class ConfigStore:
    def __init__(self, path: Optional[str] = None, config_path: Optional[str] = None):
        self.path = path or default_profiles_path()
        self.config_path = config_path or os.path.join(os.path.expanduser("~"), ".codex", "config.toml")
        self.data = self._load()

    def _load(self) -> Dict[str, Any]:
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict) and isinstance(data.get("profiles"), list) and data["profiles"]:
                    return self._normalize(data)
            except Exception:
                pass
        data = {
            "version": 1,
            "active_profile_id": DEFAULT_PROFILE_ID,
            "profiles": [default_profile(self.config_path)],
        }
        _atomic_write_json(self.path, data)
        return data

    @staticmethod
    def _normalize(data: Dict[str, Any]) -> Dict[str, Any]:
        data.setdefault("version", 1)
        profiles = data.get("profiles") or []
        for profile in profiles:
            profile.setdefault("id", DEFAULT_PROFILE_ID)
            profile.setdefault("features", {})
            profile.setdefault("api_key", "")
            profile["vendor_preset"] = infer_vendor_preset(profile)
        if not any(p.get("id") == data.get("active_profile_id") for p in profiles):
            data["active_profile_id"] = profiles[0]["id"]
        return data

    def save(self) -> None:
        self.data = self._normalize(self.data)
        _atomic_write_json(self.path, self.data)

    def list_profiles(self) -> List[Dict[str, Any]]:
        result = []
        for profile in self.data["profiles"]:
            item = copy.deepcopy(profile)
            key = item.pop("api_key", "") or ""
            item["has_key"] = bool(key)
            item["masked_key"] = mask_key(key)
            item["api_key"] = ""
            item["is_active"] = item["id"] == self.data.get("active_profile_id")
            result.append(item)
        return result

    def get_active_id(self) -> str:
        return str(self.data.get("active_profile_id") or self.data["profiles"][0]["id"])

    def get_profile(self, profile_id: Optional[str] = None) -> Dict[str, Any]:
        target = profile_id or self.get_active_id()
        for profile in self.data["profiles"]:
            if profile.get("id") == target:
                return copy.deepcopy(profile)
        raise KeyError("profile not found: %s" % target)

    @staticmethod
    def _make_id(name: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "_", (name or "profile").lower()).strip("_") or "profile"
        return "%s_%s" % (base, _now_slug())

    @staticmethod
    def _locked_fields(profile: Dict[str, Any]) -> set:
        preset = infer_vendor_preset(profile)
        locked = {"vendor_preset"}
        if preset in BUILTIN_VENDOR_PRESETS:
            locked.update(LOCKED_IDENTITY_FIELDS)
        locked.update(PRESET_LOCKED_RUNTIME_FIELDS.get(preset, ()))
        return locked

    def save_profile(self, incoming: Dict[str, Any]) -> Dict[str, Any]:
        incoming = dict(incoming or {})
        profile_id = incoming.get("id") or self._make_id(incoming.get("name", "profile"))
        existing = None
        for p in self.data["profiles"]:
            if p.get("id") == profile_id:
                existing = p
                break

        if existing is None:
            profile = dict(incoming)
            profile["id"] = profile_id
            profile["vendor_preset"] = infer_vendor_preset(profile)
        else:
            profile = copy.deepcopy(existing)
            locked = self._locked_fields(existing)
            for key, value in incoming.items():
                if key == "api_key" or key in locked:
                    continue
                profile[key] = value
            profile["vendor_preset"] = existing.get("vendor_preset") or infer_vendor_preset(existing)

        incoming_key = incoming.get("api_key") or ""
        if incoming_key:
            profile["api_key"] = incoming_key
        elif existing is None:
            profile["api_key"] = ""

        profile.setdefault("features", {})
        if existing is None:
            self.data["profiles"].append(profile)
        else:
            index = self.data["profiles"].index(existing)
            self.data["profiles"][index] = profile
        self.save()
        return self.get_profile(profile_id)

    def delete_profile(self, profile_id: str) -> None:
        if len(self.data["profiles"]) <= 1:
            raise ValueError("cannot delete the last profile")
        self.data["profiles"] = [p for p in self.data["profiles"] if p.get("id") != profile_id]
        if self.get_active_id() == profile_id:
            self.data["active_profile_id"] = self.data["profiles"][0]["id"]
        self.save()

    def activate_profile(self, profile_id: str) -> None:
        self.get_profile(profile_id)
        self.data["active_profile_id"] = profile_id
        self.save()

    def reveal_api_key(self, profile_id: str) -> str:
        return self.get_profile(profile_id).get("api_key") or ""

    def set_api_key(self, profile_id: str, key: str) -> None:
        profile = self.get_profile(profile_id)
        profile["api_key"] = key
        self.save_profile(profile)
