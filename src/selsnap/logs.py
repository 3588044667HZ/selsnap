from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any

CONSOLE_CAPACITY = 1000
NETWORK_CAPACITY = 2000
MAX_TEXT = 4000
MAX_BODY = 4096
MAX_HEADERS = 16
MAX_HEADER_BYTES = 2048
MASK = "•••"

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "authorization",
        "cookie",
        "session",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
    }
)

SENSITIVE_HEADERS = (
    "cookie",
    "token",
    "authorization",
    "secret",
    "api-key",
    "apikey",
    "session",
)

LEVEL_MAP = {
    "severe": "error",
    "error": "error",
    "warning": "warn",
    "warn": "warn",
    "info": "info",
    "log": "info",
    "debug": "debug",
    "verbose": "debug",
}


def iso_time(value: Any, unit: str = "auto") -> str | None:
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return None
    if unit == "ms" or (unit == "auto" and abs(stamp) > 10_000_000_000):
        stamp /= 1000.0
    try:
        return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def normalize_level(value: Any) -> str:
    text = str(getattr(value, "value", value) or "").lower()
    return LEVEL_MAP.get(text, text or "info")


def mask_sensitive(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return value
    if isinstance(value, dict):
        return {
            key: (
                MASK
                if str(key).lower() in SENSITIVE_KEYS
                else mask_sensitive(item, depth + 1)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [mask_sensitive(item, depth + 1) for item in value]
    return value


def prepare_body(body: Any, max_chars: int = MAX_BODY) -> tuple[str, bool]:
    text = "" if body is None else str(body)
    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = None
        if parsed is not None:
            try:
                text = json.dumps(mask_sensitive(parsed), ensure_ascii=False)
            except (TypeError, ValueError, RecursionError):
                pass
    truncated = len(text) > max_chars
    return text[:max_chars], truncated


def redact_headers(headers: Any) -> dict[str, str]:
    if not headers:
        return {}
    items: list[tuple[Any, Any]] = []
    if hasattr(headers, "items"):
        items = list(headers.items())
    elif isinstance(headers, (list, tuple)):
        for item in headers:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                items.append((item[0], item[1]))
    result: dict[str, str] = {}
    size = 0
    for key, value in items:
        if len(result) >= MAX_HEADERS:
            break
        name = str(key)
        text = str(value)
        lowered = name.lower()
        if any(marker in lowered for marker in SENSITIVE_HEADERS):
            text = MASK
        cost = len(name) + len(text)
        if size + cost > MAX_HEADER_BYTES:
            break
        result[name] = text
        size += cost
    return result


class LogCollector:
    def __init__(self) -> None:
        self._console: deque[dict[str, Any]] = deque(maxlen=CONSOLE_CAPACITY)
        self._network: deque[dict[str, Any]] = deque(maxlen=NETWORK_CAPACITY)
        self._pending: dict[str, dict[str, Any]] = {}
        self._appended: set[str] = set()
        self._lock = threading.Lock()

    def add_console(
        self,
        level: Any,
        text: Any,
        timestamp: Any = None,
        source: Any = None,
        unit: str = "auto",
    ) -> None:
        entry = {
            "time": iso_time(timestamp, unit=unit),
            "level": normalize_level(level),
            "text": str(text or "")[:MAX_TEXT],
        }
        if source:
            entry["source"] = str(source)[:200]
        with self._lock:
            self._console.append(entry)

    def on_request(
        self,
        request_id: str,
        method: str,
        url: str,
        resource_type: str = "",
        wall_time: Any = None,
        timestamp: Any = None,
    ) -> None:
        entry = {
            "time": iso_time(wall_time if wall_time is not None else timestamp),
            "method": str(method or ""),
            "url": str(url or "")[:2000],
            "resource_type": str(resource_type or ""),
            "status": None,
            "mime": None,
            "ms": None,
            "error": None,
            "_started": timestamp,
            "_request_id": str(request_id),
        }
        with self._lock:
            self._pending[request_id] = entry

    def on_response(
        self,
        request_id: str,
        status: Any = None,
        mime: Any = None,
        timestamp: Any = None,
        headers: Any = None,
    ) -> None:
        with self._lock:
            entry = self._pending.get(request_id)
            if entry is None:
                return
            status_value = int(status) if status is not None else None
            entry["status"] = status_value
            entry["mime"] = str(mime)[:160] if mime else None
            if status_value is not None and status_value >= 400 and headers:
                entry["headers"] = redact_headers(headers)
            if entry.get("_started") is not None and timestamp is not None:
                try:
                    entry["ms"] = round(
                        (float(timestamp) - float(entry["_started"])) * 1000, 1
                    )
                except (TypeError, ValueError):
                    entry["ms"] = None
            if request_id not in self._appended:
                self._network.append(entry)
                self._appended.add(request_id)

    def on_body(
        self, request_id: str, body: Any, truncated: bool = False
    ) -> None:
        text, clipped = prepare_body(body)
        with self._lock:
            entry = self._entry_for(request_id)
            if entry is None:
                return
            entry["body"] = text
            entry["body_truncated"] = bool(truncated or clipped)

    def on_finished(self, request_id: str, timestamp: Any = None) -> None:
        with self._lock:
            entry = self._pending.get(request_id)
            if entry is None:
                return
            if entry.get("_started") is not None and timestamp is not None:
                try:
                    entry["ms"] = round(
                        (float(timestamp) - float(entry["_started"])) * 1000, 1
                    )
                except (TypeError, ValueError):
                    pass
            if request_id not in self._appended:
                self._network.append(entry)
                self._appended.add(request_id)
            self._pending.pop(request_id, None)

    def on_failed(
        self,
        request_id: str,
        error: Any = None,
        timestamp: Any = None,
        canceled: bool = False,
    ) -> None:
        with self._lock:
            entry = self._pending.get(request_id)
            if entry is None:
                return
            message = str(error or "failed")
            entry["error"] = f"{message}{' (canceled)' if canceled else ''}"
            if entry.get("_started") is not None and timestamp is not None:
                try:
                    entry["ms"] = round(
                        (float(timestamp) - float(entry["_started"])) * 1000, 1
                    )
                except (TypeError, ValueError):
                    pass
            if request_id not in self._appended:
                self._network.append(entry)
                self._appended.add(request_id)
            self._pending.pop(request_id, None)

    def response_status(self, request_id: str) -> int | None:
        with self._lock:
            entry = self._entry_for(request_id)
            if entry is None:
                return None
            status = entry.get("status")
        try:
            return int(status) if status is not None else None
        except (TypeError, ValueError):
            return None

    def _entry_for(self, request_id: str) -> dict[str, Any] | None:
        entry = self._pending.get(request_id)
        if entry is not None:
            return entry
        for item in reversed(self._network):
            if item.get("_request_id") == request_id:
                return item
        return None

    @staticmethod
    def _clean(entry: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in entry.items() if not key.startswith("_")}

    def console_logs(
        self,
        level: str | None = None,
        text_contains: str | None = None,
        limit: int = 100,
        clear: bool = False,
    ) -> list[dict[str, Any]]:
        levels = {
            normalize_level(item.strip())
            for item in (level or "").split(",")
            if item.strip()
        }
        needle = (text_contains or "").lower()
        with self._lock:
            items = list(self._console)
            if clear:
                self._console.clear()
        if levels:
            items = [item for item in items if item["level"] in levels]
        if needle:
            items = [item for item in items if needle in item["text"].lower()]
        return [dict(item) for item in items[-limit:]]

    def network_logs(
        self,
        url_contains: str | None = None,
        limit: int = 100,
        clear: bool = False,
        include_body: bool = True,
        include_headers: bool = False,
    ) -> list[dict[str, Any]]:
        needle = (url_contains or "").lower()
        with self._lock:
            items = list(self._network)
            if clear:
                self._network.clear()
                self._appended.clear()
                self._pending.clear()
        if needle:
            items = [item for item in items if needle in item["url"].lower()]
        results: list[dict[str, Any]] = []
        for item in items[-limit:]:
            cleaned = self._clean(item)
            if not include_body:
                cleaned.pop("body", None)
                cleaned.pop("body_truncated", None)
            if not include_headers:
                cleaned.pop("headers", None)
            results.append(cleaned)
        return results

    def clear(self) -> None:
        with self._lock:
            self._console.clear()
            self._network.clear()
            self._pending.clear()
            self._appended.clear()

    def clear_network(self) -> None:
        with self._lock:
            self._network.clear()
            self._pending.clear()
            self._appended.clear()


def remote_text(value: Any) -> str:
    if value is None:
        return ""
    raw = getattr(value, "value", None)
    if raw is not None:
        return str(raw)
    unserializable = getattr(value, "unserializable_value", None)
    if unserializable is not None:
        return str(unserializable)
    description = getattr(value, "description", None)
    if description is not None:
        return str(description)
    type_name = getattr(value, "type_", None)
    return str(getattr(type_name, "value", type_name) or "")
