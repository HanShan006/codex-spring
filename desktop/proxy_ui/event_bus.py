#!/usr/bin/env python3
"""Thread-safe structured event bus with JSONL persistence."""

from __future__ import annotations

from collections import deque
import json
import os
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional

from .redact import redact

_NUM_RE = re.compile(r"(\d+)$")


def _seq_number(event_id: str) -> int:
    match = _NUM_RE.search(str(event_id or ""))
    return int(match.group(1)) if match else 0


class EventBus:
    def __init__(self, jsonl_path: Optional[str] = None, max_events: int = 2000,
                 max_bytes: int = 10 * 1024 * 1024):
        self.jsonl_path = jsonl_path
        self.max_events = max_events
        self.max_bytes = max_bytes
        self.lock = threading.RLock()
        self.events: deque = deque(maxlen=max_events)
        self.by_id: Dict[str, Dict[str, Any]] = {}
        self.request_index: Dict[str, List[str]] = {}
        self._seq = 0
        if jsonl_path:
            os.makedirs(os.path.dirname(os.path.abspath(jsonl_path)), exist_ok=True)
            self._load_existing()

    def _load_existing(self) -> None:
        if not self.jsonl_path or not os.path.exists(self.jsonl_path):
            return
        try:
            lines = []
            with open(self.jsonl_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        lines.append(json.loads(line))
                    except Exception:
                        continue
            for event in lines[-self.max_events:]:
                number = _seq_number(event.get("id", ""))
                self._seq = max(self._seq, number)
                self._index(event)
        except Exception:
            pass

    def _index(self, event: Dict[str, Any]) -> None:
        event_id = event.get("id")
        if not event_id:
            return
        self.events.append(event)
        self.by_id[event_id] = event
        request_id = event.get("request_id")
        if request_id:
            self.request_index.setdefault(request_id, []).append(event_id)
        while len(self.events) > self.max_events:
            old = self.events.popleft()
            old_id = old.get("id")
            if old_id in self.by_id:
                self.by_id.pop(old_id, None)
            req = old.get("request_id")
            ids = self.request_index.get(req)
            if ids and old_id in ids:
                ids.remove(old_id)
            if not ids:
                self.request_index.pop(req, None)

    def _write_jsonl(self, event: Dict[str, Any]) -> None:
        if not self.jsonl_path:
            return
        try:
            with open(self.jsonl_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
            if os.path.getsize(self.jsonl_path) > self.max_bytes:
                self._rotate()
        except Exception:
            pass

    def _rotate(self) -> None:
        try:
            with open(self.jsonl_path, "r", encoding="utf-8") as fh:
                lines = fh.readlines()
            keep = lines[-(len(lines) // 2 or 1):]
            tmp = self.jsonl_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.writelines(keep)
            os.replace(tmp, self.jsonl_path)
        except Exception:
            pass

    def emit(self, event: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            self._seq += 1
            clean = redact(dict(event))
            clean.setdefault("id", "evt_%06d" % self._seq)
            clean.setdefault("ts", time.time())
            clean.setdefault("level", "info")
            clean.setdefault("status", "")
            clean.setdefault("data", {})
            self._index(clean)
            self._write_jsonl(clean)
            return clean

    def query(self, since_id: str = "", limit: int = 200, filters: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        filters = filters or {}
        since = _seq_number(since_id)
        statuses = filters.get("statuses") or []
        types = filters.get("types") or []
        level = filters.get("level") or ""
        search = str(filters.get("search") or "").lower()
        with self.lock:
            items = [e for e in self.events if _seq_number(e.get("id")) > since]
        if statuses:
            wanted = set(statuses)
            items = [e for e in items if e.get("status") in wanted]
        if types:
            wanted_types = set(types)
            items = [e for e in items if e.get("type") in wanted_types]
        if level:
            items = [e for e in items if e.get("level") == level]
        if search:
            items = [e for e in items if search in json.dumps(e, ensure_ascii=False).lower()]
        return items[:max(0, min(int(limit or 200), 1000))]

    def get_request(self, request_id: str) -> List[Dict[str, Any]]:
        with self.lock:
            ids = list(self.request_index.get(request_id, []))
            return [self.by_id[i] for i in ids if i in self.by_id]

    def get_request_detail(self, request_id: str) -> Dict[str, Any]:
        events = self.get_request(request_id)
        if not events:
            return {"request_id": request_id, "events": [], "summary": {}}
        first = events[0]
        last = events[-1]
        summary = {
            "request_id": request_id,
            "started_ts": first.get("ts"),
            "finished_ts": last.get("ts"),
            "duration_ms": last.get("duration_ms") or 0,
            "status": last.get("status") or first.get("status") or "",
            "provider": last.get("provider") or first.get("provider") or "",
            "model": last.get("model") or first.get("model") or "",
            "path": last.get("path") or first.get("path") or "",
            "method": last.get("method") or first.get("method") or "",
        }
        for event in events:
            data = event.get("data") or {}
            if event.get("type") == "request.started":
                summary["request_summary"] = data
            if event.get("type") == "request.finished":
                summary["response_summary"] = data
        return {"request_id": request_id, "events": events, "summary": summary}

    def clear(self) -> None:
        with self.lock:
            self.events.clear()
            self.by_id.clear()
            self.request_index.clear()
        if self.jsonl_path and os.path.exists(self.jsonl_path):
            try:
                os.remove(self.jsonl_path)
            except Exception:
                pass

    def export(self, path: str, request_ids: Optional[Iterable[str]] = None) -> int:
        if request_ids:
            wanted = set(request_ids)
            with self.lock:
                events = [e for e in self.events if e.get("request_id") in wanted]
        else:
            with self.lock:
                events = list(self.events)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            for event in events:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        return len(events)

    @property
    def last_id(self) -> str:
        with self.lock:
            if not self.events:
                return ""
            return str(self.events[-1].get("id", ""))
