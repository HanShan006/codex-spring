#!/usr/bin/env python3
"""Lifecycle controller for the embedded ThreadingHTTPServer."""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
from typing import Any, Dict, Optional

PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PARENT not in sys.path:
    sys.path.insert(0, PARENT)

import proxy_core  # noqa: E402

from .health import find_pid_on_port, is_port_open, wait_port  # noqa: E402
from .runtime import Runtime  # noqa: E402


class ProxyController:
    def __init__(self, store, event_bus, host: str = "127.0.0.1", port: int = 15721):
        self.store = store
        self.event_bus = event_bus
        self.host = host
        self.port = int(port)
        self.server = None
        self.thread = None
        self.status = "stopped"
        self.current_profile_id: Optional[str] = None
        self.last_error = ""
        self.lock = threading.RLock()

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            pid = 0
            if self.status != "running":
                pid = find_pid_on_port(self.port)
            profile_id = self.current_profile_id or self.store.get_active_id()
            profile = {}
            try:
                raw = self.store.get_profile(profile_id)
                profile = {
                    "id": raw.get("id"),
                    "name": raw.get("name"),
                    "model_codex": raw.get("model_codex"),
                    "provider_name": raw.get("provider_name"),
                }
            except Exception:
                pass
            return {
                "status": self.status,
                "host": self.host,
                "port": self.port,
                "url": "http://%s:%d/v1" % (self.host, self.port),
                "profile_id": profile_id,
                "profile": profile,
                "external_pid": pid,
                "port_open": is_port_open(self.host, self.port),
                "last_error": self.last_error,
                "active_requests": len(getattr(self.server, "active_handlers", ())) if self.server else 0,
            }

    @staticmethod
    def validate_profile(profile: Dict[str, Any]) -> None:
        missing = []
        for key in ("provider_url", "api_key", "model_upstream"):
            if not str(profile.get(key) or "").strip():
                missing.append(key)
        if missing:
            raise ValueError("Profile missing required fields: " + ", ".join(missing))
        if not (profile.get("provider_url") or "").lower().startswith(("http://", "https://")):
            raise ValueError("provider_url must start with http:// or https://")

    def start(self, profile_id: Optional[str] = None) -> Dict[str, Any]:
        with self.lock:
            if self.status == "running" and self.server is not None:
                return {"started": False, "already_running": True, "state": self.get_state()}

            if is_port_open(self.host, self.port):
                pid = find_pid_on_port(self.port)
                self.status = "external_occupied"
                self.last_error = "port %d is occupied by PID %d" % (self.port, pid)
                return {"started": False, "error": self.last_error, "state": self.get_state()}

            target = profile_id or self.store.get_active_id()
            profile = self.store.get_profile(target)
            self.validate_profile(profile)
            self.status = "starting"
            self.last_error = ""
            try:
                runtime = Runtime.from_profile(profile, event_bus=self.event_bus, port=self.port)
                server = proxy_core.make_server(runtime, host=self.host, port=self.port)
                thread = threading.Thread(target=server.serve_forever,
                                          name="codex-spring-proxy", daemon=True)
                thread.start()
                if not wait_port(self.host, self.port, timeout=5.0):
                    raise RuntimeError("proxy did not bind port %d" % self.port)
                self.server = server
                self.thread = thread
                self.current_profile_id = target
                self.status = "running"
                self.event_bus.emit({
                    "type": "lifecycle.started",
                    "level": "info",
                    "status": "running",
                    "provider": runtime.provider_name,
                    "model": runtime.model_codex,
                    "message": "proxy started",
                    "data": {"port": self.port, "profile_id": target},
                })
                return {"started": True, "state": self.get_state()}
            except Exception as exc:
                self.last_error = str(exc)
                self.status = "error"
                try:
                    if 'server' in locals():
                        server.shutdown()
                        server.server_close()
                except Exception:
                    pass
                self.server = None
                self.thread = None
                self.event_bus.emit({
                    "type": "lifecycle.failed",
                    "level": "error",
                    "status": "error",
                    "message": str(exc),
                    "data": {"port": self.port, "profile_id": target},
                })
                return {"started": False, "error": str(exc), "state": self.get_state()}

    def stop(self, quiet: bool = False) -> Dict[str, Any]:
        with self.lock:
            server = self.server
            thread = self.thread
            if server is None:
                self.status = "stopped"
                self.current_profile_id = None
                return {"stopped": True, "already_stopped": True, "state": self.get_state()}

            self.status = "stopping"
            self.event_bus.emit({
                "type": "lifecycle.stopping",
                "level": "info",
                "status": "stopping",
                "message": "proxy stopping",
                "data": {"port": self.port},
            })
            # 顺序很关键：先置停止信号，让在途请求的所有续跑/重试/限速等待
            # 立即放弃；再关闭它们正在读的上游响应，打断 resp.read() 阻塞。
            # 最后才 shutdown 监听端口。只关端口不掐在途线程 = 停了还在发请求。
            runtime = getattr(server, "runtime", None)
            stop_event = getattr(runtime, "stop_event", None)
            if stop_event is not None:
                stop_event.set()
            aborted = proxy_core.close_all_upstream_responses()
            if aborted:
                self.event_bus.emit({
                    "type": "lifecycle.upstream_aborted",
                    "level": "info",
                    "status": "stopping",
                    "message": "aborted %d in-flight upstream responses" % aborted,
                    "data": {"port": self.port, "count": aborted},
                })
            try:
                server.shutdown()
            except Exception:
                pass

            for handler in list(getattr(server, "active_handlers", ())):
                try:
                    handler.close_connection = True
                    conn = getattr(handler, "connection", None)
                    if conn is not None:
                        try:
                            conn.shutdown(socket.SHUT_RDWR)
                        except Exception:
                            pass
                        try:
                            conn.close()
                        except Exception:
                            pass
                except Exception:
                    pass

            if thread is not None:
                thread.join(timeout=5.0)
            # 等在途 handler 真正退出。restart() 会在 stop() 返回后重建
            # _rate_slots，若旧线程仍在跑，稍后 release 会落到新 semaphore
            # 并抛 "released too many times"（跨代 502）。
            deadline = time.monotonic() + 2.0
            active = getattr(server, "active_handlers", None)
            while active and time.monotonic() < deadline:
                time.sleep(0.05)
            try:
                server.server_close()
            except Exception:
                pass
            self.server = None
            self.thread = None
            self.current_profile_id = None
            self.status = "stopped"
            if not quiet:
                self.event_bus.emit({
                    "type": "lifecycle.stopped",
                    "level": "info",
                    "status": "stopped",
                    "message": "proxy stopped",
                    "data": {"port": self.port},
                })
            return {"stopped": True, "state": self.get_state()}

    def restart(self, profile_id: Optional[str] = None) -> Dict[str, Any]:
        with self.lock:
            stopped = self.stop(quiet=True)
            if not stopped.get("stopped"):
                return stopped
            # If an external process grabbed the port during stop, report it.
            if is_port_open(self.host, self.port) and self.server is None:
                pid = find_pid_on_port(self.port)
                self.status = "external_occupied"
                self.last_error = "port %d is occupied by PID %d" % (self.port, pid)
                return {"started": False, "error": self.last_error, "state": self.get_state()}
            return self.start(profile_id)

    def wait_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not getattr(self.server, "active_handlers", None):
                return True
            time.sleep(0.1)
        return False
