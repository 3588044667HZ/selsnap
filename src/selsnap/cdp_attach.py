from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .errors import ToolError

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_CDP_PORT = 9222
MAX_FILTER_LEN = 200


@dataclass(frozen=True)
class CdpEndpoint:
    host: str
    port: int
    target_id: str | None = None
    raw: str = ""


def parse_cdp_url(cdp_url: str | None) -> CdpEndpoint:
    value = str(cdp_url or "").strip()
    if not value:
        raise ToolError(
            "invalid_argument",
            "cdp_url 不能为空",
            hint="形如 http://127.0.0.1:9222 或 ws://127.0.0.1:9222/devtools/page/<id>",
        )
    if len(value) > 500:
        raise ToolError("invalid_argument", "cdp_url 过长（上限 500 字符）")
    parsed = urlparse(value)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "ws"):
        raise ToolError(
            "invalid_argument",
            f"不支持的 cdp_url scheme：{parsed.scheme or '(空)'}",
            hint="使用 http://host:port 或 ws://host:port/devtools/page/<id>",
        )
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ToolError(
            "invalid_argument",
            f"cdp_url 缺少主机名：{cdp_url}",
            hint="形如 http://127.0.0.1:9222",
        )
    if host not in LOOPBACK_HOSTS:
        raise ToolError(
            "policy_blocked",
            f"cdp_url 仅允许本机回环地址（127.0.0.1 / localhost / ::1）：{host}",
            hint="请在运行目标应用的机器上使用本地调试端口",
            details={"host": host},
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise ToolError("invalid_argument", f"cdp_url 端口无效：{cdp_url}") from exc
    if port is None:
        if scheme == "ws":
            raise ToolError(
                "invalid_argument",
                "WebSocket cdp_url 必须显式指定端口",
                hint="形如 ws://127.0.0.1:9222/devtools/page/<id>",
            )
        port = DEFAULT_CDP_PORT
    if not 1 <= port <= 65535:
        raise ToolError("invalid_argument", f"cdp_url 端口超出范围：{port}")
    target_id: str | None = None
    if scheme == "ws":
        parts = [part for part in (parsed.path or "").split("/") if part]
        if len(parts) >= 3 and parts[0] == "devtools" and parts[1] == "page":
            target_id = parts[2]
    return CdpEndpoint(host=host, port=port, target_id=target_id, raw=value)


def normalize_target_filter(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolError("invalid_argument", f"{name} 必须是字符串")
    text = value.strip()
    if not text:
        raise ToolError("invalid_argument", f"{name} 不能为空字符串")
    if len(text) > MAX_FILTER_LEN:
        raise ToolError("invalid_argument", f"{name} 过长（上限 {MAX_FILTER_LEN} 字符）")
    return text


def target_info(tab: Any) -> dict[str, Any]:
    target = getattr(tab, "target", tab)
    if isinstance(target, dict):
        type_value = target.get("type")
        url = target.get("url") or ""
        title = target.get("title") or ""
        target_id = target.get("target_id") or target.get("targetId") or target.get("id")
    else:
        type_value = getattr(target, "type_", None) or getattr(target, "type", None)
        url = getattr(target, "url", "") or ""
        title = getattr(target, "title", "") or ""
        target_id = getattr(target, "target_id", None) or getattr(target, "id", None)
    return {
        "target_id": str(target_id) if target_id else None,
        "type": str(type_value) if type_value else None,
        "url": str(url or "")[:500],
        "title": str(title or "")[:200],
    }


def is_devtools_target(info: dict[str, Any]) -> bool:
    url = str(info.get("url") or "").strip().lower()
    title = str(info.get("title") or "").strip().lower()
    return (
        url.startswith("devtools://")
        or url.startswith("chrome-devtools://")
        or title == "devtools"
        or title.startswith("devtools -")
    )


def select_target(
    tabs: list[Any],
    endpoint: CdpEndpoint,
    *,
    target_url_contains: str | None = None,
    target_title_contains: str | None = None,
) -> tuple[Any, dict[str, Any]]:
    url_filter = normalize_target_filter(target_url_contains, "target_url_contains")
    title_filter = normalize_target_filter(target_title_contains, "target_title_contains")
    pairs = [(tab, target_info(tab)) for tab in tabs or []]
    available = [
        info
        for _, info in pairs
        if (info.get("type") or "page") == "page" and not is_devtools_target(info)
    ]
    candidates: list[tuple[Any, dict[str, Any]]] = []
    for tab, info in pairs:
        if (info.get("type") or "page") != "page":
            continue
        if is_devtools_target(info):
            continue
        if endpoint.target_id and info.get("target_id") != endpoint.target_id:
            continue
        if url_filter and url_filter.lower() not in str(info.get("url") or "").lower():
            continue
        if title_filter and title_filter.lower() not in str(info.get("title") or "").lower():
            continue
        candidates.append((tab, info))
    filters = {
        "target_id": endpoint.target_id,
        "target_url_contains": url_filter,
        "target_title_contains": title_filter,
    }
    if not candidates:
        raise ToolError(
            "cdp_target_not_found",
            "未找到匹配的 CDP page 目标",
            hint="确认目标页面已打开；可调整 target_url_contains/target_title_contains；DevTools 页面会被排除",
            details={
                "cdp_url": endpoint.raw,
                "filters": filters,
                "available": available,
            },
        )
    if len(candidates) > 1:
        raise ToolError(
            "cdp_target_ambiguous",
            f"匹配到 {len(candidates)} 个 CDP page 目标，无法确定附加哪个",
            hint="用 target_url_contains / target_title_contains 精确指定，或使用 ws://host:port/devtools/page/<target_id>",
            details={
                "cdp_url": endpoint.raw,
                "filters": filters,
                "candidates": [info for _, info in candidates],
            },
        )
    tab, info = candidates[0]
    return tab, dict(info)
