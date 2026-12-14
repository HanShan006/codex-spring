#!/usr/bin/env python3
"""Central redaction helpers for events, logs and request details."""

from __future__ import annotations

import base64
import re
from typing import Any

SENSITIVE_KEYS = {
    "authorization",
    "api_key",
    "apikey",
    "token",
    "access_token",
    "refresh_token",
    "secret",
    "password",
    "experimental_bearer_token",
    "proxy_authorization",
}
REDACTED = "[redacted]"
MAX_STRING = 8192

_DATA_IMAGE_RE = re.compile(r"^data:([^;,]+)(;base64)?,(.*)$", re.S)
_LONG_B64_RE = re.compile(r"^[A-Za-z0-9+/=\r\n]{1024,}$")


def _shorten(text: str) -> str:
    if len(text) <= MAX_STRING:
        return text
    return text[:MAX_STRING] + "...[truncated %d chars]" % (len(text) - MAX_STRING)


def redact_string(value: str) -> str:
    if not isinstance(value, str):
        return value
    match = _DATA_IMAGE_RE.match(value)
    if match:
        mime = match.group(1) or "unknown"
        payload = match.group(3) or ""
        try:
            size = len(base64.b64decode(payload)) if match.group(2) else len(payload.encode("utf-8"))
        except Exception:
            size = len(payload)
        return "[image: %s, %d bytes]" % (mime, size)
    if _LONG_B64_RE.match(value):
        return "[base64: %d chars]" % len(value)
    return _shorten(value)


def redact(value: Any, _depth: int = 0) -> Any:
    """Recursively redact a JSON-like value. Never raises on odd input."""
    if _depth > 20:
        return "[depth-limit]"
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            str_key = str(key)
            if str_key.lower() in SENSITIVE_KEYS:
                out[str_key] = REDACTED
            else:
                out[str_key] = redact(item, _depth + 1)
        return out
    if isinstance(value, list):
        return [redact(item, _depth + 1) for item in value[:500]]
    if isinstance(value, tuple):
        return [redact(item, _depth + 1) for item in value[:500]]
    if isinstance(value, str):
        return redact_string(value)
    return value


def mask_key(key: str | None) -> str:
    if not key:
        return ""
    text = str(key)
    if len(text) <= 8:
        return text[:2] + "****" + text[-2:]
    return text[:3] + "****************" + text[-4:]
