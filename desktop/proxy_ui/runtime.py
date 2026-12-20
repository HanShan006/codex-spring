#!/usr/bin/env python3
"""Runtime configuration for Codex Spring Console.

A Runtime is a snapshot of one active Profile.  The proxy core binds a Runtime
at request time; switching Profile always creates a new Runtime after the old
server has been stopped.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import threading
import time
from typing import Any, Dict


DEFAULT_FEATURES: Dict[str, bool] = {
    "namespace_flatten": True,
    "reasoning_passthrough": True,
    "tool_choice_fix": True,
    "vision_prepass": True,
    "auto_continue": True,
}

DEFAULT_ALIASES = [
    "gpt-5.2",
    "gpt-5.2-codex",
    "gpt-5.3-codex",
    "gpt-5.4",
    "gpt-5.5",
    "gpt-5.6-terra",
    "gpt-6.2-sol",
]


DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_FLASH = "deepseek-flash"
DEEPSEEK_V4_PRO = "deepseek-v4-pro"
DEEPSEEK_MODELS = (DEEPSEEK_FLASH, DEEPSEEK_V4_PRO)


def detect_provider_style(vendor_preset: str = "", provider_url: str = "") -> str:
    """Resolve the request-compatibility style.

    DeepSeek speaks native Responses (/responses without the /v1 prefix) and
    supports custom apply_patch / web_search tools plus native input_image, so
    it must not inherit Agnes-specific cleaning. Detection accepts both the
    preset id (deepseek / deepseek_flash / deepseek_v4_pro) and a deepseek.com
    provider URL for hand-made profiles.
    """
    preset = (vendor_preset or "").strip().lower()
    url = (provider_url or "").lower()
    if preset.startswith("deepseek") or "deepseek.com" in url:
        return "deepseek"
    return "agnes"


def default_image_mode(style: str, model_upstream: str = "") -> str:
    if style == "deepseek":
        return "native" if "flash" in (model_upstream or "").lower() else "strip"
    return "prepass"


@dataclass
class Runtime:
    profile_id: str
    provider_name: str
    upstream: str
    api_key: str
    model_codex: str
    model_upstream: str
    wire_api: str = "responses"
    vendor_preset: str = "agnes"
    display_name: str = ""
    port: int = 15721
    image_mode: str = "prepass"
    max_concurrent: int = 1
    min_interval: float = 6.5
    rpm_limit: int = 9
    retries: int = 6
    upstream_proxy: str = ""
    features: Dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_FEATURES))
    model_aliases: Dict[str, str] = field(default_factory=dict)
    event_bus: Any = None
    vision_cache: OrderedDict = field(default_factory=OrderedDict)
    cooldown_until: float = 0.0
    stats: Dict[str, int] = field(default_factory=lambda: {
        "requests": 0,
        "mapped_models": 0,
        "flattened_tools": 0,
        "errors": 0,
    })
    started_at: float = field(default_factory=time.time)
    # 一代 runtime 一个停止信号。controller.stop() set 它，让所有在途请求的
    # 自动续跑 / 429 重试 / 限速等待都能被中断，而不是等它们自己耗尽次数。
    stop_event: threading.Event = field(default_factory=threading.Event)

    @classmethod
    def from_profile(cls, profile: Dict[str, Any], event_bus: Any = None, port: int = 15721) -> "Runtime":
        features = dict(DEFAULT_FEATURES)
        features.update(profile.get("features") or {})
        model_upstream = profile.get("model_upstream") or profile.get("model_codex") or ""
        vendor_preset = profile.get("vendor_preset") or "agnes"
        style = detect_provider_style(vendor_preset, profile.get("provider_url") or "")
        image_mode = profile.get("image_mode") or default_image_mode(style, model_upstream)
        aliases = {name: model_upstream for name in DEFAULT_ALIASES}
        for name, target in (profile.get("model_aliases") or {}).items():
            aliases[name] = target
        return cls(
            profile_id=profile.get("id", "default"),
            provider_name=profile.get("provider_name", "agnes"),
            upstream=(profile.get("provider_url") or "").rstrip("/"),
            api_key=profile.get("api_key") or "",
            model_codex=profile.get("model_codex") or model_upstream,
            model_upstream=model_upstream,
            wire_api=profile.get("wire_api", "responses"),
            vendor_preset=vendor_preset,
            display_name=profile.get("display_name") or profile.get("name") or model_upstream,
            port=port,
            image_mode=image_mode,
            max_concurrent=int(profile.get("max_concurrent", 1)),
            min_interval=float(profile.get("min_interval", 6.5)),
            rpm_limit=int(profile.get("rpm_limit", 9)),
            retries=int(profile.get("retries", 6)),
            upstream_proxy=profile.get("upstream_proxy") or "",
            features=features,
            model_aliases=aliases,
            event_bus=event_bus,
            vision_cache=OrderedDict(),
            cooldown_until=0.0,
            stats={
                "requests": 0,
                "mapped_models": 0,
                "flattened_tools": 0,
                "errors": 0,
            },
        )

    @property
    def provider_style(self) -> str:
        return detect_provider_style(self.vendor_preset, self.upstream)

    @property
    def drop_reasoning(self) -> bool:
        return not self.features.get("reasoning_passthrough", True)

    @property
    def keep_bridge_reasoning(self) -> bool:
        return bool(self.features.get("keep_bridge_reasoning", False))

    @property
    def auto_continue_max(self) -> int:
        return 2 if self.features.get("auto_continue", True) else 0

    def public_dict(self) -> Dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "provider_name": self.provider_name,
            "upstream": self.upstream,
            "model_codex": self.model_codex,
            "model_upstream": self.model_upstream,
            "wire_api": self.wire_api,
            "port": self.port,
            "started_at": self.started_at,
        }
