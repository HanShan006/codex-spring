#!/usr/bin/env python3
"""Host Bridge service and pywebview adapter.

The frontend only calls window.CodexSpring.call(method, params).  A SwiftUI
WKWebView host can implement the same dispatch surface later without touching
HTML/CSS/JS.
"""

from __future__ import annotations

import json
import os
import traceback
from typing import Any, Callable, Dict

from .codex_sync import CodexSync
from .config_store import ConfigStore
from .controller import ProxyController
from .event_bus import EventBus
from .health import open_path, test_profile


def ok(data: Any) -> Dict[str, Any]:
    return {"ok": True, "data": data}


def fail(code: str, message: str, **extra: Any) -> Dict[str, Any]:
    error = {"code": code, "message": str(message)}
    error.update(extra)
    return {"ok": False, "error": error}


class ConsoleService:
    def __init__(self, base_dir: str, port: int = 15721, config_path: str = "", models_path: str = ""):
        self.base_dir = base_dir
        self.profiles_path = os.path.join(base_dir, "profiles.json")
        self.events_path = os.path.join(base_dir, "events.jsonl")
        self.web_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
        self.event_bus = EventBus(self.events_path)
        self.store = ConfigStore(self.profiles_path, config_path or "")
        self.controller = ProxyController(self.store, self.event_bus, port=port)
        self.codex_sync = CodexSync(self.event_bus, backup_dir=os.path.join(base_dir, "backups"))
        self.models_path = models_path or ""
        self.config_path = config_path or ""
        self._methods: Dict[str, Callable[[Dict[str, Any]], Any]] = {}
        self._register()

    def _register(self) -> None:
        self._methods.update({
            "get_state": self._get_state,
            "start_proxy": self._start_proxy,
            "stop_proxy": self._stop_proxy,
            "restart_proxy": self._restart_proxy,
            "list_profiles": self._list_profiles,
            "get_profile": self._get_profile,
            "save_profile": self._save_profile,
            "delete_profile": self._delete_profile,
            "activate_profile": self._activate_profile,
            "reveal_api_key": self._reveal_api_key,
            "copy_api_key": self._copy_api_key,
            "test_profile": self._test_profile,
            "apply_profile": self._apply_profile,
            "restore_codex": self._restore_codex,
            "get_events": self._get_events,
            "get_request_detail": self._get_request_detail,
            "clear_events": self._clear_events,
            "export_events": self._export_events,
            "open_config_dir": self._open_config_dir,
            "open_events_file": self._open_events_file,
            "get_config_snippet": self._get_config_snippet,
            "get_paths": self._get_paths,
        })

    def call(self, method: str, params: Dict[str, Any] | None = None) -> Dict[str, Any]:
        params = dict(params or {})
        handler = self._methods.get(method)
        if handler is None:
            return fail("unknown_method", "unknown bridge method: %s" % method)
        try:
            return ok(handler(params))
        except Exception as exc:
            self.event_bus.emit({
                "type": "config.error",
                "level": "error",
                "status": "error",
                "message": "%s failed: %s" % (method, exc),
                "data": {"method": method, "traceback": traceback.format_exc()[-2000:]},
            })
            return fail("bridge_error", str(exc), method=method)

    def _audit(self, action: str, **data: Any) -> None:
        self.event_bus.emit({
            "type": "config." + action,
            "level": "info",
            "status": "success",
            "message": action,
            "data": data,
        })

    # ---- lifecycle ----
    def _get_state(self, params):
        state = self.controller.get_state()
        state["last_event_id"] = self.event_bus.last_id
        return state

    def _start_proxy(self, params):
        profile_id = params.get("profile_id") or None
        result = self.controller.start(profile_id)
        self._audit("start_proxy", profile_id=profile_id, started=bool(result.get("started")))
        if result.get("started") or result.get("already_running"):
            return result
        raise RuntimeError(result.get("error") or "failed to start proxy")

    def _stop_proxy(self, params):
        result = self.controller.stop()
        self._audit("stop_proxy", stopped=bool(result.get("stopped")))
        return result

    def _restart_proxy(self, params):
        result = self.controller.restart(params.get("profile_id") or None)
        self._audit("restart_proxy", started=bool(result.get("started")))
        if result.get("started"):
            return result
        raise RuntimeError(result.get("error") or "failed to restart proxy")

    # ---- profiles ----
    def _list_profiles(self, params):
        return {
            "profiles": self.store.list_profiles(),
            "active_profile_id": self.store.get_active_id(),
        }

    def _get_profile(self, params):
        profile = self.store.get_profile(params.get("profile_id") or None)
        key = profile.pop("api_key", "") or ""
        profile["has_key"] = bool(key)
        profile["masked_key"] = self._mask(key)
        profile["api_key"] = ""
        return profile

    @staticmethod
    def _mask(key: str) -> str:
        if len(key) <= 8:
            return key[:2] + "****" + key[-2:]
        return key[:3] + "****************" + key[-4:]

    def _save_profile(self, params):
        profile = params.get("profile") or params
        saved = self.store.save_profile(profile)
        self._audit("save_profile", profile_id=saved.get("id"))
        return self._get_profile({"profile_id": saved["id"]})

    def _delete_profile(self, params):
        profile_id = params.get("profile_id")
        self.store.delete_profile(profile_id)
        self._audit("delete_profile", profile_id=profile_id)
        return {"profiles": self.store.list_profiles(), "active_profile_id": self.store.get_active_id()}

    def _activate_profile(self, params):
        profile_id = params.get("profile_id")
        self.store.activate_profile(profile_id)
        self._audit("activate_profile", profile_id=profile_id)
        return {"active_profile_id": profile_id}

    def _reveal_api_key(self, params):
        key = self.store.reveal_api_key(params.get("profile_id") or None)
        self._audit("reveal_api_key", profile_id=params.get("profile_id") or None)
        return {"api_key": key}

    def _copy_api_key(self, params):
        return self._reveal_api_key(params)

    def _test_profile(self, params):
        profile_id = params.get("profile_id") or None
        saved = None
        if profile_id:
            try:
                saved = self.store.get_profile(profile_id)
            except KeyError:
                saved = None
        form = params.get("profile") or {}
        if isinstance(form, dict) and form:
            # 用表单当前值测试（含尚未保存的新 API Key），空 Key 回退到已保存的值。
            merged = dict(saved or {})
            for key, value in form.items():
                if key == "api_key" or value is None:
                    continue
                merged[key] = value
            incoming_key = form.get("api_key") or ""
            if incoming_key:
                merged["api_key"] = incoming_key
            profile = merged
        else:
            profile = saved
        if not profile:
            return {"ok": False, "status_code": 0, "duration_ms": 0, "error": "profile not found"}
        result = test_profile(profile)
        self._audit("test_profile", profile_id=profile_id, ok=bool(result.get("ok")),
                    status_code=result.get("status_code"))
        return result

    def _apply_profile(self, params):
        profile_id = params.get("profile_id")
        profile = self.store.get_profile(profile_id)
        self.store.activate_profile(profile_id)
        result = self.codex_sync.apply_profile(
            profile,
            self.controller.port,
            self.controller,
            self.store,
            config_path=self.config_path or None,
            models_path=self.models_path or None,
        )
        # apply_profile() already emits config.applied / config.rolled_back
        return result

    def _restore_codex(self, params):
        result = self.codex_sync.restore_codex(
            config_path=self.config_path or None,
            models_path=self.models_path or None,
            auth_path=params.get("auth_path") or None,
        )
        data = result.get("data") or {}
        self._audit("restore_codex", ok=bool(result.get("ok")),
                    removed=data.get("removed"),
                    logout=data.get("logout"))
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "failed to restore Codex")
        return data

    def _get_config_snippet(self, params):
        profile = self.store.get_profile(params.get("profile_id") or None)
        return {"toml": self.codex_sync.config_snippet(profile, self.controller.port)}

    # ---- events ----
    def _get_events(self, params):
        since_id = str(params.get("since_id") or "")
        limit = int(params.get("limit") or 200)
        filters = dict(params.get("filters") or {})
        kind = filters.get("kind") or "all"
        search = str(filters.get("search") or "")
        query_filters: Dict[str, Any] = {"search": search}
        if kind == "errors":
            query_filters["statuses"] = ["upstream_error", "rate_limited", "stream_incomplete", "error", "cancelled"]
        elif kind == "429":
            query_filters["statuses"] = ["rate_limited"]
            query_filters["types"] = ["retry.429"]
            query_filters.pop("statuses")
        elif kind == "tools":
            query_filters["types"] = ["tool.namespace.flattened", "auto_continue.started"]
        events = self.event_bus.query(since_id, limit, query_filters)
        if kind == "slow":
            events = [e for e in events if (e.get("duration_ms") or 0) >= 5000]
        return {"events": events, "last_id": self.event_bus.last_id, "count": len(events)}

    def _get_request_detail(self, params):
        return self.event_bus.get_request_detail(str(params.get("request_id") or ""))

    def _clear_events(self, params):
        self.event_bus.clear()
        return {"cleared": True}

    def _export_events(self, params):
        path = params.get("path") or os.path.join(self.base_dir, "events-export.jsonl")
        count = self.event_bus.export(path)
        self._audit("export_events", path=path, count=count)
        return {"path": path, "count": count}

    def _open_config_dir(self, params):
        path = os.path.dirname(self.store.path)
        opened = open_path(path)
        return {"opened": opened, "path": path}

    def _open_events_file(self, params):
        opened = open_path(self.events_path)
        return {"opened": opened, "path": self.events_path}

    def _get_paths(self, params):
        return {
            "profiles": self.store.path,
            "events": self.events_path,
            "web": self.web_dir,
            "codex_config": self.config_path or os.path.join(os.path.expanduser("~"), ".codex", "config.toml"),
            "codex_models": self.models_path or os.path.join(os.path.expanduser("~"), ".codex", "models.json"),
        }


class HostApi:
    """pywebview js_api adapter.  Only exposes the universal call() method."""

    def __init__(self, service: ConsoleService):
        self.service = service

    def call(self, method: str, params: Dict[str, Any] | None = None) -> Dict[str, Any]:
        return self.service.call(method, params or {})
