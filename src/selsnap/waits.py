from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any

from .elements import normalize_selector, validate_kind, validate_ref, wait_js
from .errors import ToolError

if TYPE_CHECKING:
    from .backend import BrowserBackend
    from .sessions import SessionActor

VALID_STATES = ("visible", "attached", "hidden")


def _validate_text(text: str | None) -> str | None:
    if text is None:
        return None
    value = str(text)
    if value == "":
        raise ToolError("invalid_argument", "text 不能为空字符串")
    if len(value) > 2000:
        raise ToolError("invalid_argument", "text 过长（上限 2000 字符）")
    return value


def _validate_url(url: str | None) -> str | None:
    if url is None:
        return None
    value = str(url).strip()
    if not value:
        raise ToolError("invalid_argument", "url 不能为空字符串")
    return value


def _validate_float(
    name: str, value: float | None, default: float, minimum: float, maximum: float
) -> float:
    if value is None:
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ToolError("invalid_argument", f"{name} 必须是数字") from exc
    if parsed < minimum or parsed > maximum:
        raise ToolError(
            "invalid_argument", f"{name} 必须在 {minimum}..{maximum} 之间"
        )
    return parsed


def wait_for(
    actor: "SessionActor",
    backend: "BrowserBackend",
    text: str | None = None,
    selector: str | None = None,
    kind: str = "css",
    ref: str | None = None,
    url: str | None = None,
    state: str = "visible",
    timeout: float = 10.0,
    poll: float = 0.2,
    network_quiet: float | None = None,
) -> dict[str, Any]:
    has_dialog = getattr(backend, "has_dialog", None)
    if has_dialog is not None and has_dialog():
        raise ToolError(
            "dialog_open",
            "页面上有未处理的对话框，无法等待",
            hint="先用 dialog 工具 accept/dismiss 处理对话框",
        )
    text_value = _validate_text(text)
    if selector is not None:
        selector_value, kind_value = normalize_selector(selector, kind)
    else:
        selector_value = None
        kind_value = validate_kind(kind)
    ref_value = validate_ref(ref) if ref is not None else None
    url_value = _validate_url(url)
    state_value = (state or "visible").strip().lower()
    if state_value not in VALID_STATES:
        raise ToolError(
            "invalid_argument", f"未知的 state：{state}", hint="visible / attached / hidden"
        )
    if not any(item is not None for item in (text_value, selector_value, ref_value, url_value)) and network_quiet is None:
        raise ToolError(
            "invalid_argument",
            "wait_for 至少需要一个条件",
            hint="text / selector / ref / url / network_quiet",
        )
    timeout_value = _validate_float("timeout", timeout, 10.0, 0.1, 600.0)
    poll_value = _validate_float("poll", poll, 0.2, 0.05, 2.0)
    network_quiet_value = (
        _validate_float("network_quiet", network_quiet, 0.5, 0.1, 60.0)
        if network_quiet is not None
        else None
    )
    if ref_value is not None and actor.last_doc_id is None:
        raise ToolError(
            "stale_ref",
            "尚无页面快照，ref 不可用",
            hint="先调用 snapshot 或 query 获取 ref",
        )

    expression = wait_js(
        text_value, selector_value, kind_value, state_value, ref_value
    )
    started = time.monotonic()
    deadline = started + timeout_value
    last_resource_count = None
    last_resource_at = started
    last_state: dict[str, Any] = {}
    last_error: str | None = None

    while True:
        elapsed = time.monotonic() - started
        try:
            data = backend.execute_script(expression)
            if isinstance(data, dict):
                last_state = data
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            lowered = last_error.lower()
            if any(
                marker in lowered
                for marker in ("syntaxerror", "not a valid selector", "invalid selector", "xpath")
            ):
                raise ToolError(
                    "invalid_argument",
                    f"selector 无效：{last_error}",
                    hint="检查 CSS/XPath 语法，或切换 kind",
                ) from exc
            data = None

        if isinstance(data, dict):
            doc_id = data.get("doc_id")
            if ref_value is not None and actor.last_doc_id and doc_id != actor.last_doc_id:
                raise ToolError(
                    "stale_ref",
                    "页面已变化：ref 属于旧文档",
                    hint="重新调用 snapshot 获取新 ref",
                    details={"doc_id": doc_id, "expected_doc_id": actor.last_doc_id},
                )
            now = time.monotonic()
            count = int(data.get("resource_count") or 0)
            if last_resource_count is None or count != last_resource_count:
                last_resource_count = count
                last_resource_at = now
            network_ok = True
            if network_quiet_value is not None:
                network_ok = (
                    now - last_resource_at >= network_quiet_value
                    and data.get("ready") == "complete"
                )
            conditions_ok = (
                bool(data.get("text_match", True))
                and bool(data.get("selector_match", True))
                and bool(data.get("ref_match", True))
                and (url_value is None or url_value in str(data.get("url") or ""))
                and network_ok
            )
            if conditions_ok:
                return {
                    "matched": {
                        "text": text_value,
                        "selector": selector_value,
                        "ref": ref_value,
                        "url": url_value,
                        "state": state_value,
                        "network_quiet": network_quiet_value,
                    },
                    "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
                    "state": {
                        key: data.get(key)
                        for key in (
                            "ready",
                            "url",
                            "doc_id",
                            "node_count",
                            "text_len",
                            "resource_count",
                            "selector_count",
                            "selector_visible",
                        )
                    },
                }

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_value, remaining))

    raise ToolError(
        "timeout",
        f"wait_for 在 {timeout_value}s 内未满足条件",
        hint="放宽 timeout、检查 selector/text，或改用 snapshot 观察当前状态",
        details={
            "timeout": timeout_value,
            "conditions": {
                "text": text_value,
                "selector": selector_value,
                "kind": kind_value,
                "ref": ref_value,
                "url": url_value,
                "state": state_value,
                "network_quiet": network_quiet_value,
            },
            "last_state": last_state,
            "last_error": last_error,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        },
    )


def wait_for_response(
    actor: "SessionActor",
    backend: "BrowserBackend",
    url_contains: str | None = None,
    url_regex: str | None = None,
    method: str | None = None,
    status: int | None = None,
    timeout: float = 10.0,
    poll: float = 0.2,
    clear: bool = False,
    include_body: bool = True,
    include_headers: bool = False,
) -> dict[str, Any]:
    if url_contains is not None and url_regex is not None:
        raise ToolError("invalid_argument", "url_contains 与 url_regex 不能同时使用")
    contains = (url_contains or "").strip() or None
    pattern = None
    if url_regex:
        if len(url_regex) > 500:
            raise ToolError("invalid_argument", "url_regex 过长（上限 500 字符）")
        try:
            pattern = re.compile(url_regex)
        except re.error as exc:
            raise ToolError("invalid_argument", f"url_regex 无效：{exc}") from exc
    method_value = (method or "").strip().upper() or None
    if status is not None:
        if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
            raise ToolError("invalid_argument", "status 必须在 100..599 之间")
    timeout_value = _validate_float("timeout", timeout, 10.0, 0.1, 600.0)
    poll_value = _validate_float("poll", poll, 0.2, 0.05, 2.0)
    if clear:
        backend.clear_network_logs()
    started = time.monotonic()
    deadline = started + timeout_value
    last_count = 0
    while True:
        entries = backend.network_logs(
            limit=500,
            include_body=bool(include_body),
            include_headers=bool(include_headers),
        )
        last_count = len(entries)
        for entry in reversed(entries):
            if method_value and str(entry.get("method") or "").upper() != method_value:
                continue
            if status is not None and entry.get("status") != status:
                continue
            url = str(entry.get("url") or "")
            if contains and contains.lower() not in url.lower():
                continue
            if pattern and not pattern.search(url):
                continue
            return {
                "response": entry,
                "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
                "filters": {
                    "url_contains": url_contains,
                    "url_regex": url_regex,
                    "method": method_value,
                    "status": status,
                    "clear": bool(clear),
                    "include_body": bool(include_body),
                    "include_headers": bool(include_headers),
                },
            }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_value, remaining))
    raise ToolError(
        "timeout",
        f"wait_for_response 在 {timeout_value}s 内未匹配到响应",
        hint="检查 URL 过滤条件；可先调用 network_logs 查看已捕获请求",
        details={
            "timeout": timeout_value,
            "url_contains": url_contains,
            "url_regex": url_regex,
            "method": method_value,
            "status": status,
            "network_count": last_count,
        },
    )
