#!/usr/bin/env python3
"""Port checks and upstream profile connectivity tests."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional


def is_port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def wait_port(host: str, port: int, timeout: float = 5.0, interval: float = 0.1) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_port_open(host, port, timeout=0.2):
            return True
        time.sleep(interval)
    return False


def find_pid_on_port(port: int) -> int:
    """Best effort PID lookup for the UI status line."""
    system = sys.platform
    try:
        if system == "win32":
            output = subprocess.check_output(["netstat", "-ano"], text=True, stderr=subprocess.DEVNULL)
            needle = ":%d" % int(port)
            for line in output.splitlines():
                if needle in line and "LISTENING" in line:
                    return int(line.split()[-1])
        else:
            output = subprocess.check_output(
                ["lsof", "-nP", "-iTCP:%d" % int(port), "-sTCP:LISTEN", "-t"],
                text=True, stderr=subprocess.DEVNULL)
            pids = [int(x) for x in output.split() if x.isdigit()]
            if pids:
                return pids[0]
    except Exception:
        pass
    return 0


def models_url(provider_url: str, vendor_preset: str = "") -> str:
    base = (provider_url or "").rstrip("/")
    preset = (vendor_preset or "").lower()
    if preset.startswith("deepseek") or "deepseek.com" in base.lower():
        # DeepSeek: https://api.deepseek.com/models（OpenAI 兼容 /v1 别名也去掉）
        if base.endswith("/v1"):
            base = base[:-3]
        return base + "/models"
    if base.endswith("/v1"):
        return base + "/models"
    return base + "/v1/models"


def test_profile(profile: Dict[str, Any], timeout: float = 8.0) -> Dict[str, Any]:
    """Test upstream credentials. Never returns the key or auth headers."""
    started = time.monotonic()
    url = models_url(profile.get("provider_url") or "", profile.get("vendor_preset") or "")
    if not profile.get("provider_url"):
        return {"ok": False, "status_code": 0, "duration_ms": 0, "error": "provider_url is empty"}
    proxy = profile.get("upstream_proxy") or ""
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, method="GET")
    key = profile.get("api_key") or ""
    if key:
        req.add_header("Authorization", "Bearer " + key)
    req.add_header("Accept", "application/json")
    try:
        resp = opener.open(req, timeout=timeout)
        code = resp.status
        body = resp.read(2048)
        resp.close()
        return {
            "ok": 200 <= code < 300,
            "status_code": code,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "error": "" if code < 400 else body[:300].decode("utf-8", "replace"),
        }
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(500).decode("utf-8", "replace")
        except Exception:
            pass
        return {
            "ok": False,
            "status_code": exc.code,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "error": body[:300] or str(exc),
        }
    except Exception as exc:
        return {
            "ok": False,
            "status_code": 0,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "error": str(exc),
        }


def open_path(path: str) -> bool:
    """Open a folder/file with the OS file manager."""
    path = os.path.abspath(path)
    try:
        if sys.platform == "darwin":
            subprocess.run(["open", path], check=False)
        elif sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.run(["xdg-open", path], check=False)
        return True
    except Exception:
        return False
