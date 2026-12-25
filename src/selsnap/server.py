from __future__ import annotations

import base64
import functools
import hashlib
import inspect
import json
import logging
import math
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent

from . import __version__
from .actions import ActionRunner, normalize_ref
from .audit import AuditLogger, sanitize_arguments
from .config import Settings, load_settings
from .elements import (
    element_info_js,
    normalize_selector,
    page_stats_js,
    query_js,
    validate_limit,
    validate_prefer,
)
from .errors import ToolError
from .extract import (
    build_extract_js,
    check_result as check_extract_result,
    validate_limit as validate_extract_limit,
    validate_max_chars as validate_extract_max_chars,
    validate_mode as validate_extract_mode,
)
from .identity import (
    BearerAuthMiddleware,
    build_token_map,
    current_agent,
)
from .js_eval import (
    build_expression as build_js_expression,
    check_readonly,
    parse_result as parse_js_result,
    validate_expression,
    validate_max_chars,
    validate_timeout,
)
from .maintenance import cleanup_orphans
from .performance import (
    detail as performance_detail_view,
    diff_recordings,
    query_items as query_performance_items,
    query_network_timing,
    render_performance_view,
    summary_payload as performance_summary_payload,
)
from .screenshots import capture_screenshot
from .sessions import SessionActor, SessionRegistry
from .snapshot import snapshot_diagnostics, validate_snapshot_mode
from .waits import wait_for as run_wait_for, wait_for_response as run_wait_for_response

log = logging.getLogger(__name__)

mcp = MCPServer("selsnap", version=__version__)

_settings: Settings | None = None
_registry: SessionRegistry | None = None
_audit: AuditLogger | None = None


def _get_settings() -> Settings:
    if _settings is None:
        raise ToolError("server_not_ready", "服务尚未初始化")
    return _settings


def _get_registry() -> SessionRegistry:
    if _registry is None:
        raise ToolError("server_not_ready", "服务尚未初始化")
    return _registry


def _agent() -> str:
    default = _settings.default_agent if _settings else "local"
    return current_agent(default)


def _get_actor(session: str, access: str = "read") -> SessionActor:
    return _get_registry().get(session, _agent(), access)


def _guarded(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return fn()
    except ToolError as exc:
        return exc.to_payload()
    except Exception as exc:
        log.exception("工具执行失败")
        return ToolError(
            "internal_error",
            f"{type(exc).__name__}: {exc}",
            hint="查看服务端日志",
        ).to_payload()


def _record_audit(
    tool_name: str,
    arguments: dict[str, Any],
    agent: str,
    started: float,
    result: Any,
    error: BaseException | None,
) -> None:
    if _audit is None or not _audit.enabled:
        return
    session_name = arguments.get("session") or arguments.get("name")
    owner = None
    if session_name and _registry is not None:
        try:
            actor = _registry.peek(str(session_name))
            owner = actor.owner if actor else None
        except Exception:
            owner = None

    ok = True
    code = None
    url = None
    doc_id = None
    if error is not None:
        ok = False
        code = getattr(error, "code", None) or type(error).__name__
    elif isinstance(result, CallToolResult):
        ok = not result.is_error
        structured = result.structured_content
        if isinstance(structured, dict):
            code = (structured.get("error") or {}).get("code")
            url = structured.get("url")
            doc_id = structured.get("doc_id")
    elif isinstance(result, dict):
        ok = bool(result.get("ok", True))
        code = (result.get("error") or {}).get("code")
        url = result.get("url")
        doc_id = result.get("doc_id")

    try:
        _audit.record(
            {
                "agent": agent,
                "owner": owner,
                "tool": tool_name,
                "session": session_name,
                "args": sanitize_arguments(tool_name, arguments),
                "ok": ok,
                "error_code": code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "url": url,
                "doc_id": doc_id,
            }
        )
    except Exception:
        log.warning("审计记录失败", exc_info=True)


def _tool(name: str | None = None, *, structured_output: bool | None = None):
    def decorator(fn):
        signature = inspect.signature(fn)
        tool_name = name or fn.__name__

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            started = time.perf_counter()
            agent = _agent()
            try:
                bound = signature.bind_partial(*args, **kwargs)
                arguments = dict(bound.arguments)
            except TypeError:
                arguments = dict(kwargs)
            result: Any = None
            error: BaseException | None = None
            try:
                result = fn(*args, **kwargs)
                return result
            except BaseException as exc:
                error = exc
                raise
            finally:
                _record_audit(tool_name, arguments, agent, started, result, error)

        wrapper.__signature__ = signature
        return mcp.tool(name=name, structured_output=structured_output)(wrapper)

    return decorator


BLOCKED_SCHEMES = {
    "file",
    "javascript",
    "data",
    "about",
    "chrome",
    "view-source",
    "ftp",
    "mailto",
    "tel",
    "blob",
    "ws",
    "wss",
}


def _normalize_url(raw: str) -> str:
    value = (raw or "").strip()
    if not value:
        raise ToolError("invalid_argument", "url 不能为空")
    if value.startswith("//"):
        value = "https:" + value
    parsed = urlparse(value)
    if parsed.scheme.lower() in ("http", "https") and "://" in value:
        pass
    elif parsed.scheme.lower() in BLOCKED_SCHEMES:
        raise ToolError(
            "policy_blocked",
            f"不允许的 URL scheme：{parsed.scheme}",
            hint="只允许 http / https",
        )
    else:
        value = "https://" + value
        parsed = urlparse(value)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ToolError(
            "policy_blocked",
            f"不允许的 URL scheme：{parsed.scheme}",
            hint="只允许 http / https",
        )
    if not parsed.netloc:
        raise ToolError("invalid_argument", f"URL 缺少主机名：{value}")
    if parsed.username or parsed.password:
        raise ToolError("policy_blocked", "URL 中不允许包含用户名或密码")
    return value


def _capture_snapshot(
    actor: SessionActor,
    settings: Settings,
    mode: str | None = "auto",
    prefer: str | None = None,
) -> dict[str, Any]:
    result = actor.backend.snapshot(
        settings.snapshot_max_nodes,
        settings.snapshot_max_chars,
        ref_base=actor.next_ref_base,
        mode=mode,
        prefer=prefer,
    )
    actor.record_snapshot(result)
    return result


def _public_snapshot(result: dict[str, Any]) -> dict[str, Any]:
    payload = {key: value for key, value in result.items() if key != "tree"}
    stats = payload.get("stats") or {}
    payload.setdefault("mode", stats.get("mode"))
    payload["interactive_count"] = int(
        payload.get("interactive_count") or stats.get("interactive_count") or 0
    )
    diagnostics = snapshot_diagnostics(result)
    if diagnostics.get("empty"):
        payload["diagnostics"] = diagnostics
    return payload


def _snapshot_payload(
    session: str,
    actor: SessionActor,
    settings: Settings,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
    mode: str | None = "auto",
    prefer: str | None = None,
) -> dict[str, Any]:
    def op() -> tuple[dict[str, Any], dict[str, Any] | None]:
        result = _capture_snapshot(actor, settings, mode=mode, prefer=prefer)
        wait = None
        if not (result.get("snapshot") or "").strip() and wait_until:
            timeout = (
                settle_timeout
                if settle_timeout is not None
                else settings.settle_timeout
            )
            wait = actor.backend.wait_until(
                wait_until, timeout=timeout, min_nodes=min_nodes
            )
            result = _capture_snapshot(actor, settings, mode=mode, prefer=prefer)
        return result, wait

    result, wait = actor.call(op)
    payload = {"ok": True, "session": session, **_public_snapshot(result)}
    if wait is not None:
        payload["auto_wait"] = wait
    return payload


def _attach_error_snapshot(session: str, exc: ToolError) -> None:
    if exc.code != "stale_ref":
        return
    try:
        settings = _get_settings()
        actor = _get_registry().get(session, _agent(), "read")
    except ToolError:
        return
    try:
        result = actor.call(lambda: _capture_snapshot(actor, settings))
    except Exception:
        return
    exc.details.setdefault("snapshot", result.get("snapshot") or "")
    exc.details.setdefault("doc_id", result.get("doc_id"))
    exc.details.setdefault("url", result.get("url"))


def _resolve_within(path: str, roots: list[str]) -> Path:
    resolved = Path(path).expanduser().resolve()
    for root in roots:
        try:
            base = Path(root).expanduser().resolve()
        except OSError:
            continue
        try:
            resolved.relative_to(base)
            return resolved
        except ValueError:
            continue
    raise ToolError(
        "policy_blocked",
        "路径不在允许的目录内",
        hint="上传/导入文件需放在 --upload-root 或 artifact 目录下",
        details={"path": str(resolved), "roots": roots},
    )


def _validate_upload_paths(paths: list[str]) -> list[str]:
    if not isinstance(paths, list) or not paths:
        raise ToolError("invalid_argument", "paths 必须是非空数组")
    if len(paths) > 10:
        raise ToolError("invalid_argument", "一次最多上传 10 个文件")
    root = _get_settings().upload_root
    result = []
    for item in paths:
        if not isinstance(item, str) or not item.strip():
            raise ToolError("invalid_argument", "paths 中存在空路径")
        target = _resolve_within(item.strip(), [root])
        if not target.is_file():
            raise ToolError("invalid_argument", f"文件不存在：{item}")
        result.append(str(target))
    return result


def _clean_cookie(item: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ToolError("invalid_argument", "cookie 必须是对象")
    name = item.get("name")
    value = item.get("value")
    if not isinstance(name, str) or not name.strip() or len(name) > 256:
        raise ToolError("invalid_argument", "cookie.name 非法")
    if not isinstance(value, str) or len(value) > 4096:
        raise ToolError("invalid_argument", "cookie.value 非法")
    result: dict[str, Any] = {"name": name, "value": value}
    for key in ("domain", "path", "url"):
        raw = item.get(key)
        if raw is not None:
            if not isinstance(raw, str) or len(raw) > 2048:
                raise ToolError("invalid_argument", f"cookie.{key} 非法")
            result[key] = raw
    for key in ("secure", "httpOnly"):
        raw = item.get(key)
        if raw is not None:
            result[key] = bool(raw)
    same_site = item.get("sameSite")
    if same_site is not None:
        if same_site not in ("Strict", "Lax", "None"):
            raise ToolError("invalid_argument", "cookie.sameSite 必须是 Strict/Lax/None")
        result["sameSite"] = same_site
    expires = item.get("expires")
    if expires is not None:
        try:
            result["expires"] = float(expires)
        except (TypeError, ValueError) as exc:
            raise ToolError("invalid_argument", "cookie.expires 必须是数字") from exc
    return result


def _validate_cookies(cookies: Any) -> list[dict[str, Any]]:
    if not isinstance(cookies, list):
        raise ToolError("invalid_argument", "cookies 必须是数组")
    if len(cookies) > 500:
        raise ToolError("invalid_argument", "一次最多导入 500 条 cookie")
    return [_clean_cookie(item) for item in cookies]


def _artifact_file(actor: SessionActor, prefix: str, extension: str) -> Path:
    return _planned_artifact_file(_get_settings(), actor.name, prefix, extension)


def _planned_artifact_file(
    settings: Settings, session: str, prefix: str, extension: str
) -> Path:
    now = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    millis = int((now % 1) * 1000)
    directory = Path(settings.artifact_dir) / session
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{prefix}-{stamp}-{millis:03d}.{extension}"


def _guarded_session(
    session: str, fn: Callable[[], dict[str, Any]]
) -> dict[str, Any]:
    try:
        return fn()
    except ToolError as exc:
        _attach_error_snapshot(session, exc)
        return exc.to_payload()
    except Exception as exc:
        log.exception("工具执行失败")
        return ToolError(
            "internal_error",
            f"{type(exc).__name__}: {exc}",
            hint="查看服务端日志",
        ).to_payload()


def _action(
    session: str, run: Callable[[ActionRunner], dict[str, Any]]
) -> dict[str, Any]:
    try:
        actor = _get_actor(session, "write")

        def execute() -> dict[str, Any]:
            runner = ActionRunner(actor, _get_settings())
            return run(runner)

        result = actor.call(execute)
        return {"ok": True, "session": session, **result}
    except ToolError as exc:
        _attach_error_snapshot(session, exc)
        return exc.to_payload()
    except Exception as exc:
        log.exception("动作执行失败")
        return ToolError(
            "internal_error",
            f"{type(exc).__name__}: {exc}",
            hint="查看服务端日志",
        ).to_payload()


def _observe_navigation(
    actor: SessionActor,
    settings: Settings,
    wait_until: str,
    settle_timeout: float | None,
    min_nodes: int,
) -> dict[str, Any]:
    timeout = (
        settle_timeout if settle_timeout is not None else settings.settle_timeout
    )
    wait = actor.backend.wait_until(
        wait_until, timeout=timeout, min_nodes=min_nodes
    )
    snap = _capture_snapshot(actor, settings)
    challenge = actor.backend.detect_challenge()
    escalated_to = None
    if challenge.get("detected") and actor.auto_escalate and actor.mode != "cdp":
        next_mode = actor.next_mode()
        if next_mode:
            info = actor.escalate_locked(next_mode)
            wait = actor.backend.wait_until(
                wait_until, timeout=timeout, min_nodes=min_nodes
            )
            snap = _capture_snapshot(actor, settings)
            challenge = actor.backend.detect_challenge()
            escalated_to = info["mode"]
    try:
        ready_state = actor.backend.execute_script("(() => document.readyState)()")
    except Exception:
        ready_state = (wait or {}).get("ready_state")
    return {
        **_public_snapshot(snap),
        "ready_state": ready_state,
        "challenge": challenge,
        "escalated_to": escalated_to,
        "wait": wait,
    }


@_tool()
def session_open(
    name: str,
    mode: str = "standard",
    headless: bool | None = None,
    auto_escalate: bool = False,
    profile: str | None = None,
    auto_dialog: str = "off",
    cdp_url: str | None = None,
    target_url_contains: str | None = None,
    target_title_contains: str | None = None,
) -> dict:
    """打开（或复用）一个浏览器会话。

    Args:
        name: 会话名，1-64 位字母、数字、点、下划线或短横线
        mode: standard（默认）、uc（反检测）或 cdp（纯 CDP）
        headless: 是否无头；缺省使用服务配置
        auto_escalate: 导航遇到挑战页时是否自动升级到更强模式
        profile: 可选持久 profile 名；同 profile 串行复用登录态
        auto_dialog: 原生对话框自动处理：off（默认）/ accept / dismiss
        cdp_url: 附加已有 CDP 目标（仅 mode='cdp'，仅本机回环地址），如 http://127.0.0.1:9222 或 ws://127.0.0.1:9222/devtools/page/<id>；不启动新浏览器
        target_url_contains: 可选，按 URL 子串筛选 CDP page 目标
        target_title_contains: 可选，按标题子串筛选 CDP page 目标
    """
    return _guarded(
        lambda: {
            "ok": True,
            **_get_registry().open(
                name,
                mode,
                headless,
                agent=_agent(),
                auto_escalate=auto_escalate,
                profile=profile,
                auto_dialog=auto_dialog,
                cdp_url=cdp_url,
                target_url_contains=target_url_contains,
                target_title_contains=target_title_contains,
            ),
        }
    )


@_tool()
def session_attach(name: str) -> dict:
    """附加到已存在的浏览器会话，返回会话信息（挂起会话会自动恢复）。

    Args:
        name: 会话名
    """
    return _guarded(lambda: {"ok": True, **_get_registry().get(name, _agent(), "read").info(_agent())})


@_tool()
def session_list() -> dict:
    """列出当前 agent 可见的浏览器会话（自己的与被共享的）。"""
    return _guarded(lambda: {"ok": True, "sessions": _get_registry().list(_agent())})


@_tool()
def session_close(name: str) -> dict:
    """关闭浏览器会话并释放浏览器进程（仅 owner）。

    Args:
        name: 会话名
    """
    return _guarded(lambda: {"ok": True, "closed": _get_registry().close(name, _agent())})


@_tool()
def session_share(
    name: str,
    agent: str,
    mode: str = "read",
    ttl: float | None = None,
) -> dict:
    """将会话共享给另一个 agent（仅 owner）。

    Args:
        name: 会话名
        agent: 被授权 agent 名
        mode: read / write / revoke
        ttl: 可选授权有效期（秒），最长 30 天；缺省不过期
    """
    return _guarded(
        lambda: {
            "ok": True,
            **_get_registry().share(
                name, _agent(), agent, mode=mode, ttl=ttl
            ),
        }
    )


@_tool()
def session_escalate(
    session: str,
    mode: str | None = None,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
) -> dict:
    """将会话重启到更强的浏览器模式（standard → uc → cdp），保留 profile。

    Args:
        session: 会话名
        mode: 目标模式；缺省升级到下一档
        wait_until: 升级后等待策略：load / domcontentloaded / networkidle / render / none
        settle_timeout: 覆盖服务端 settle 超时（秒）
        min_nodes: render 等待的最小 body 节点数
    """
    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "write")

        def op() -> dict[str, Any]:
            target = mode or actor.next_mode()
            if target is None:
                raise ToolError(
                    "invalid_mode",
                    "会话已处于最强模式 cdp，无法继续升级",
                )
            info = actor.escalate_locked(target)
            wait = actor.backend.wait_until(
                wait_until,
                timeout=(
                    settle_timeout
                    if settle_timeout is not None
                    else settings.settle_timeout
                ),
                min_nodes=min_nodes,
            )
            snap = _capture_snapshot(actor, settings)
            return {
                "target_mode": info["mode"],
                "browser_version": info["browser_version"],
                "previous_url": info["url"],
                "challenge": actor.backend.detect_challenge(),
                "wait": wait,
                **_public_snapshot(snap),
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def navigate(
    session: str,
    url: str,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
) -> dict:
    """导航到 URL，等待首屏渲染后返回页面快照。

    页面加载超时不会硬失败：返回 `ok: true, partial: true` + 当前快照，
    调用方可继续 snapshot/page_info。

    Args:
        session: 会话名
        url: http/https 地址（无 scheme 时按 https 处理）
        wait_until: load / domcontentloaded / networkidle / render / none；默认 render
        settle_timeout: 覆盖服务端 settle 超时（秒）
        min_nodes: render 等待的最小 body 节点数；SPA 可设 5-20
    """
    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "write")
        target = _normalize_url(url)

        def op() -> dict[str, Any]:
            navigation = actor.backend.navigate(target)
            observed = _observe_navigation(
                actor, settings, wait_until, settle_timeout, min_nodes
            )
            partial = bool(navigation.get("partial")) or bool(
                (observed.get("wait") or {}).get("timed_out")
            )
            return {
                "partial": partial,
                "navigation": navigation,
                **observed,
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def reload(
    session: str,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
) -> dict:
    """刷新当前页面并等待渲染后返回快照。

    Args:
        session: 会话名
        wait_until: load / domcontentloaded / networkidle / render / none
        settle_timeout: 覆盖服务端 settle 超时（秒）
        min_nodes: render 等待的最小 body 节点数
    """
    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "write")

        def op() -> dict[str, Any]:
            actor.backend.reload()
            return _observe_navigation(
                actor, settings, wait_until, settle_timeout, min_nodes
            )

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def back(
    session: str,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
) -> dict:
    """浏览器后退并等待渲染后返回快照。

    Args:
        session: 会话名
        wait_until: load / domcontentloaded / networkidle / render / none
        settle_timeout: 覆盖服务端 settle 超时（秒）
        min_nodes: render 等待的最小 body 节点数
    """
    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "write")

        def op() -> dict[str, Any]:
            actor.backend.go_back()
            return _observe_navigation(
                actor, settings, wait_until, settle_timeout, min_nodes
            )

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def forward(
    session: str,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
) -> dict:
    """浏览器前进并等待渲染后返回快照。

    Args:
        session: 会话名
        wait_until: load / domcontentloaded / networkidle / render / none
        settle_timeout: 覆盖服务端 settle 超时（秒）
        min_nodes: render 等待的最小 body 节点数
    """
    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "write")

        def op() -> dict[str, Any]:
            actor.backend.go_forward()
            return _observe_navigation(
                actor, settings, wait_until, settle_timeout, min_nodes
            )

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def viewport(session: str, width: int, height: int) -> dict:
    """设置浏览器视口尺寸并返回实际 innerWidth/innerHeight。

    Args:
        session: 会话名
        width: 视口宽度（CSS 像素）
        height: 视口高度（CSS 像素）
    """
    if isinstance(width, bool) or not isinstance(width, int) or not 200 <= width <= 10000:
        return ToolError("invalid_argument", "width 必须是 200..10000 的整数").to_payload()
    if isinstance(height, bool) or not isinstance(height, int) or not 200 <= height <= 10000:
        return ToolError("invalid_argument", "height 必须是 200..10000 的整数").to_payload()

    def run() -> dict[str, Any]:
        actor = _get_actor(session, "write")
        result = actor.call(lambda: actor.backend.set_viewport(width, height))
        return {"ok": True, "session": session, **result}

    return _guarded(run)


@_tool()
def snapshot(
    session: str,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
    mode: str = "auto",
    prefer: str | None = None,
) -> dict:
    """返回当前页面快照（稳定 ref + 语义文本）。

    首次结果为空时会自动等待一次渲染并重新采集。mode="auto" 在语义节点为 0 时
    自动回退到 DOM 兜底（收集输入框、按钮、可点击节点与文本块）。

    Args:
        session: 会话名
        wait_until: 空快照时的等待策略，默认 render；none 表示不等待
        settle_timeout: 覆盖服务端 settle 超时（秒）
        min_nodes: render 等待的最小 body 节点数
        mode: auto（默认）/ semantic / dom
        prefer: 可选 interactive；DOM 兜底时优先返回可交互元素
    """
    return _guarded(
        lambda: _snapshot_payload(
            session,
            _get_actor(session, "read"),
            _get_settings(),
            wait_until=wait_until,
            settle_timeout=settle_timeout,
            min_nodes=min_nodes,
            mode=validate_snapshot_mode(mode),
            prefer=prefer,
        )
    )


@_tool()
def page_info(session: str) -> dict:
    """返回当前页面的 URL、标题、doc_id、readyState 与挑战检测结果。

    Args:
        session: 会话名
    """
    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            stats: dict[str, Any] = {}
            try:
                data = actor.backend.execute_script(page_stats_js())
                if isinstance(data, dict):
                    stats = data
            except Exception:
                stats = {}
            return {
                "url": actor.backend.current_url,
                "title": actor.backend.title,
                "doc_id": actor.backend.doc_id(),
                "ready_state": stats.get("ready_state")
                or actor.backend.execute_script("(() => document.readyState)()"),
                "visible_text_len": int(stats.get("visible_text_len") or 0),
                "interactive_count": int(stats.get("interactive_count") or 0),
                "visible_interactive_count": int(
                    stats.get("visible_interactive_count") or 0
                ),
                "node_count": int(stats.get("node_count") or 0),
                "challenge": actor.backend.detect_challenge(),
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def query(
    session: str,
    selector: str,
    kind: str = "css",
    limit: int = 20,
    prefer: str | None = None,
    visible_only: bool = False,
    exact: bool = False,
) -> dict:
    """按 CSS/XPath 查找元素，登记临时 ref 并返回几何信息。

    Args:
        session: 会话名
        selector: CSS 或 XPath 表达式
        kind: css（默认）、xpath 或 text；也可用 text=xxx 简写
        limit: 最多返回 1..50 个匹配
        prefer: 可选 interactive；优先返回可点击元素（按钮/链接/输入框）
        visible_only: 只返回可见元素
        exact: text 查询使用完整文本相等（而非包含）
    """
    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")
        selector_value, kind_value = normalize_selector(selector, kind)
        limit_value = validate_limit(limit)
        prefer_value = validate_prefer(prefer)

        def op() -> dict[str, Any]:
            try:
                data = actor.backend.execute_script(
                    query_js(
                        selector_value,
                        kind_value,
                        limit_value,
                        actor.next_ref_base,
                        prefer=prefer_value,
                        visible_only=bool(visible_only),
                        exact=bool(exact),
                    )
                )
            except Exception as exc:
                message = f"{type(exc).__name__}: {str(exc)[:240]}"
                lowered = message.lower()
                code = "invalid_argument" if any(
                    item in lowered
                    for item in (
                        "syntaxerror",
                        "not a valid selector",
                        "invalid selector",
                        "xpath",
                    )
                ) else "query_failed"
                raise ToolError(
                    code,
                    f"query 失败：{message}",
                    hint="检查 selector/kind，或改用 snapshot",
                ) from exc
            if not isinstance(data, dict):
                raise ToolError("query_failed", "query 返回了非对象结果")
            try:
                url = actor.backend.current_url
            except Exception:
                url = ""
            actor.observe_query(
                data.get("doc_id"), data.get("ref_counter"), url
            )
            return {
                "selector": selector_value,
                "kind": kind_value,
                "limit": limit_value,
                "doc_id": data.get("doc_id"),
                "url": url,
                "matched": int(data.get("matched") or 0),
                "count": int(data.get("count") or 0),
                "visible_count": int(data.get("visible_count") or 0),
                "interactive_count": int(data.get("interactive_count") or 0),
                "prefer": prefer_value,
                "visible_only": bool(visible_only),
                "exact": bool(exact),
                "refs": data.get("refs") or [],
                "truncated": bool(data.get("truncated")),
                "viewport": data.get("viewport") or {},
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded_session(session, run)


@_tool()
def element_info(
    session: str,
    ref: str | None = None,
    selector: str | None = None,
    kind: str = "css",
) -> dict:
    """返回元素几何、computed style、祖先链与遮挡信息。

    Args:
        session: 会话名
        ref: 元素 ref（与 selector 二选一）
        selector: CSS/XPath（与 ref 二选一）
        kind: selector 类型，css / xpath / text；也可用 text=xxx 简写
    """
    if ref is None and selector is None:
        return ToolError(
            "invalid_argument", "ref 与 selector 至少提供一个"
        ).to_payload()
    if ref is not None and selector is not None:
        return ToolError(
            "invalid_argument", "ref 与 selector 不能同时提供"
        ).to_payload()

    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            selector_value = None
            kind_value = None
            if ref is not None:
                ref_value = normalize_ref(ref)
                current = actor.backend.doc_id()
                if actor.last_doc_id and current != actor.last_doc_id:
                    raise ToolError(
                        "stale_ref",
                        "页面已变化：ref 属于旧文档",
                        hint="重新调用 snapshot 或 query 获取新 ref",
                        details={
                            "doc_id": current,
                            "expected_doc_id": actor.last_doc_id,
                        },
                    )
            else:
                selector_value, kind_value = normalize_selector(selector, kind)
                try:
                    q = actor.backend.execute_script(
                        query_js(
                            selector_value,
                            kind_value,
                            1,
                            actor.next_ref_base,
                        )
                    )
                except Exception as exc:
                    message = f"{type(exc).__name__}: {str(exc)[:240]}"
                    lowered = message.lower()
                    code = "invalid_argument" if any(
                        item in lowered
                        for item in (
                            "syntaxerror",
                            "not a valid selector",
                            "invalid selector",
                            "xpath",
                        )
                    ) else "query_failed"
                    raise ToolError(
                        code,
                        f"selector 查找失败：{message}",
                        hint="检查 selector/kind",
                    ) from exc
                if not isinstance(q, dict) or not (q.get("refs") or []):
                    raise ToolError(
                        "not_found",
                        "selector 未匹配到元素",
                        details={"selector": selector_value, "kind": kind_value},
                    )
                try:
                    query_url = actor.backend.current_url
                except Exception:
                    query_url = ""
                actor.observe_query(
                    q.get("doc_id"), q.get("ref_counter"), query_url
                )
                ref_value = str(q["refs"][0].get("ref"))

            data = actor.backend.execute_script(element_info_js(ref_value))
            if not isinstance(data, dict):
                raise ToolError("query_failed", "element_info 返回了非对象结果")
            if not data.get("found"):
                raise ToolError(
                    "stale_ref",
                    "元素已不存在于当前页面",
                    hint="重新调用 snapshot 或 query 获取新 ref",
                    details={"ref": ref_value},
                )
            try:
                url = actor.backend.current_url
            except Exception:
                url = ""
            payload = {
                "ref": ref_value,
                **data,
                "url": url,
            }
            if selector_value is not None:
                payload["selector"] = selector_value
                payload["kind"] = kind_value
            return payload

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded_session(session, run)


@_tool()
def wait_for(
    session: str,
    text: str | None = None,
    selector: str | None = None,
    kind: str = "css",
    ref: str | None = None,
    url: str | None = None,
    state: str = "visible",
    timeout: float = 10.0,
    poll: float = 0.2,
    network_quiet: float | None = None,
) -> dict:
    """等待文本/selector/ref/url/网络空闲条件成立（条件之间是 AND）。

    Args:
        session: 会话名
        text: body.innerText 包含该子串
        selector: CSS/XPath 存在且满足 state
        kind: selector 类型，css / xpath / text；也可用 text=xxx 简写
        ref: 元素 ref 满足 state
        url: 当前 URL 包含该子串
        state: visible（默认）/ attached / hidden
        timeout: 超时秒数
        poll: 轮询间隔秒数
        network_quiet: 已加载/空闲秒数（资源数稳定）
    """
    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            return run_wait_for(
                actor,
                actor.backend,
                text=text,
                selector=selector,
                kind=kind,
                ref=ref,
                url=url,
                state=state,
                timeout=timeout,
                poll=poll,
                network_quiet=network_quiet,
            )

        try:
            call_timeout = max(settings.command_timeout, float(timeout) + 10)
        except (TypeError, ValueError):
            call_timeout = settings.command_timeout
        return {
            "ok": True,
            "session": session,
            **actor.call(op, timeout=call_timeout),
        }

    return _guarded_session(session, run)


@_tool()
def extract(
    session: str,
    mode: str = "text",
    selector: str | None = None,
    kind: str = "css",
    limit: int = 200,
    max_chars: int = 8000,
) -> dict:
    """按 selector/text 提取正文、表格（JSON）或链接列表。

    Args:
        session: 会话名
        mode: text（默认）/ table / links
        selector: 可选 CSS/XPath/text= 定位；缺省为 body
        kind: selector 类型，css / xpath / text
        limit: table 行数或 links 条数上限（1..1000）
        max_chars: text 模式最大字符数（256..100000）
    """
    try:
        mode_value = validate_extract_mode(mode)
        limit_value = validate_extract_limit(limit)
        max_chars_value = validate_extract_max_chars(max_chars)
        if selector is not None:
            selector_value, kind_value = normalize_selector(selector, kind)
        else:
            selector_value = None
            kind_value = "css"
    except ToolError as exc:
        return exc.to_payload()

    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            data = actor.backend.execute_script(
                build_extract_js(
                    mode_value,
                    selector_value,
                    kind_value,
                    limit_value,
                    max_chars_value,
                )
            )
            result = check_extract_result(data)
            try:
                url = actor.backend.current_url
            except Exception:
                url = ""
            return {
                "mode": mode_value,
                "selector": selector_value,
                "kind": kind_value,
                "url": url,
                **result,
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded_session(session, run)


@_tool()
def console_logs(
    session: str,
    level: str | None = None,
    text_contains: str | None = None,
    limit: int = 100,
    clear: bool = False,
) -> dict:
    """返回本会话缓冲的浏览器 console 日志。

    Args:
        session: 会话名
        level: 可选等级过滤（error/warn/info/debug，可逗号分隔）
        text_contains: 文本包含过滤（不区分大小写）
        limit: 最多返回 1..500 条
        clear: 返回后是否清空 console 缓冲
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        return ToolError("invalid_argument", "limit 必须在 1..500 之间").to_payload()

    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            logs = actor.backend.console_logs(
                level=level,
                text_contains=text_contains,
                limit=limit,
                clear=bool(clear),
            )
            return {
                "enabled": actor.backend.logs_enabled,
                "logs": logs,
                "count": len(logs),
                "cleared": bool(clear),
                "hint": None
                if actor.backend.logs_enabled
                else "日志采集未启用或当前后端不可用（--capture-logs）",
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def network_logs(
    session: str,
    url_contains: str | None = None,
    limit: int = 100,
    clear: bool = False,
    include_body: bool = True,
    include_headers: bool = False,
) -> dict:
    """返回本会话缓冲的网络请求概览。

    Args:
        session: 会话名
        url_contains: URL 包含过滤（不区分大小写）
        limit: 最多返回 1..500 条
        clear: 返回后是否清空 network 缓冲
        include_body: 是否附带 4xx/5xx 响应体（CDP 模式采集，已脱敏/截断）
        include_headers: 是否附带 4xx/5xx 响应头（已脱敏/截断）
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        return ToolError("invalid_argument", "limit 必须在 1..500 之间").to_payload()

    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            logs = actor.backend.network_logs(
                url_contains=url_contains,
                limit=limit,
                clear=bool(clear),
                include_body=bool(include_body),
                include_headers=bool(include_headers),
            )
            return {
                "enabled": actor.backend.logs_enabled,
                "logs": logs,
                "count": len(logs),
                "cleared": bool(clear),
                "include_body": bool(include_body),
                "include_headers": bool(include_headers),
                "hint": None
                if actor.backend.logs_enabled
                else "日志采集未启用或当前后端不可用（--capture-logs）",
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def js_eval(
    session: str,
    expression: str,
    await_promise: bool = False,
    timeout: float = 5.0,
    max_chars: int = 8192,
) -> dict:
    """在页面中执行有界 JS 表达式并返回 JSON（受 --js-eval 控制）。

    Args:
        session: 会话名
        expression: JS 表达式，例如 document.querySelector("#x").getBoundingClientRect()
        await_promise: 表达式返回 Promise 时是否等待
        timeout: 脚本超时秒数（0.1..30，CDP 为 best-effort）
        max_chars: 返回 JSON 最大字符数（256..65536）
    """
    settings = _get_settings()
    mode = settings.js_eval_mode
    if mode == "off":
        return ToolError(
            "policy_blocked",
            "js_eval 已禁用",
            hint="启动时使用 --js-eval readonly 或 --js-eval full 开启",
        ).to_payload()
    try:
        expression_value = validate_expression(expression)
        timeout_value = validate_timeout(timeout)
        max_chars_value = validate_max_chars(max_chars)
        if mode == "readonly":
            check_readonly(expression_value)
    except ToolError as exc:
        return exc.to_payload()

    def run() -> dict[str, Any]:
        actor = _get_actor(session, "write")

        def op() -> dict[str, Any]:
            started = time.perf_counter()
            script = build_js_expression(
                expression_value,
                bool(await_promise),
                max_chars_value,
            )
            data = actor.backend.execute_async_script(script, timeout=timeout_value)
            parsed = parse_js_result(data)
            return {
                "mode": mode,
                "await_promise": bool(await_promise),
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                **parsed,
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded_session(session, run)


@_tool()
def wait_for_response(
    session: str,
    url_contains: str | None = None,
    url_regex: str | None = None,
    method: str | None = None,
    status: int | None = None,
    timeout: float = 10.0,
    poll: float = 0.2,
    clear: bool = False,
    include_body: bool = True,
    include_headers: bool = False,
) -> dict:
    """等待匹配的已完成网络响应（可先 clear 再等待新请求）。

    Args:
        session: 会话名
        url_contains: URL 包含过滤
        url_regex: URL 正则过滤（与 url_contains 二选一）
        method: HTTP 方法过滤
        status: 状态码过滤
        timeout: 超时秒数
        poll: 轮询间隔
        clear: 等待前清空 network 缓冲
        include_body: 是否返回 4xx/5xx 响应体（CDP 模式）
        include_headers: 是否返回 4xx/5xx 响应头
    """
    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            return run_wait_for_response(
                actor,
                actor.backend,
                url_contains=url_contains,
                url_regex=url_regex,
                method=method,
                status=status,
                timeout=timeout,
                poll=poll,
                clear=clear,
                include_body=bool(include_body),
                include_headers=bool(include_headers),
            )

        try:
            call_timeout = max(settings.command_timeout, float(timeout) + 10)
        except (TypeError, ValueError):
            call_timeout = settings.command_timeout
        return {
            "ok": True,
            "session": session,
            **actor.call(op, timeout=call_timeout),
        }

    return _guarded_session(session, run)


@_tool()
def performance_record(
    session: str,
    mode: str = "reload",
    duration_ms: float = 1000.0,
    wait_until: str = "load",
) -> dict:
    """录制一段页面性能数据并返回紧凑摘要（P0：PerformanceObserver + 可选 CDP 指标）。

    返回 recording_id、文本 summary、vitals、长任务/资源/偏移/insights 的 token；
    用 performance_items / performance_detail / performance_diff 下钻或对比。
    mode="reload" 会刷新当前页面（先注入采集器再 reload）；mode="collect" 在当前页面观察 duration_ms。

    Args:
        session: 会话名
        mode: reload（刷新并录制）或 collect（在当前页面观察）
        duration_ms: 采集窗口 100..30000 毫秒（reload 模式在页面等待完成后继续观察）
        wait_until: reload 模式等待策略：load / domcontentloaded / networkidle / render / none
    """
    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "write")
        mode_value = (mode or "reload").strip().lower()
        if mode_value not in ("reload", "collect"):
            return ToolError(
                "invalid_argument", f"未知的 mode：{mode}", hint="reload / collect"
            ).to_payload()
        if (
            isinstance(duration_ms, bool)
            or not isinstance(duration_ms, (int, float))
            or not 100 <= float(duration_ms) <= 30000
        ):
            return ToolError(
                "invalid_argument", "duration_ms 必须在 100..30000 之间"
            ).to_payload()
        wait_value = (wait_until or "load").strip().lower()
        if wait_value not in ("load", "domcontentloaded", "networkidle", "render", "none"):
            return ToolError(
                "invalid_argument",
                f"未知的 wait_until：{wait_until}",
                hint="load / domcontentloaded / networkidle / render / none",
            ).to_payload()

        def op() -> dict[str, Any]:
            return actor.backend.performance_record(
                mode=mode_value,
                duration_ms=float(duration_ms),
                wait_until=wait_value,
            )

        call_timeout = max(
            float(settings.command_timeout),
            float(settings.page_load_timeout) + float(duration_ms) / 1000.0 + 20.0,
        )
        rec = actor.call(op, timeout=call_timeout)
        return {"ok": True, "session": session, **performance_summary_payload(rec)}

    return _guarded(run)


@_tool()
def performance_summary(session: str, recording_id: str | None = None) -> dict:
    """返回指定（缺省最新）性能录制的文本摘要与 token 索引。

    Args:
        session: 会话名
        recording_id: 可选 recording_id（如 r1）；缺省使用最新 recording
    """
    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            rec = actor.backend.performance_get(recording_id)
            return performance_summary_payload(rec)

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def performance_items(
    session: str,
    recording_id: str | None = None,
    kind: str = "longtask",
    sort: str = "duration",
    limit: int = 20,
    min_ms: float | None = None,
    url_contains: str | None = None,
    third_party: bool | None = None,
) -> dict:
    """按 token 列出长任务/资源/布局偏移/insights（支持排序、过滤、limit）。

    Args:
        session: 会话名
        recording_id: 可选 recording_id；缺省使用最新 recording
        kind: longtask（默认）/ resource / shift / insight
        sort: duration（默认，耗时/分数降序）或 start（开始时间升序）
        limit: 1..100
        min_ms: 最小耗时（longtask/resource 按 dur_ms；shift 按 score*1000）
        url_contains: 资源 URL 子串过滤（大小写不敏感，仅 resource）
        third_party: 仅返回第三方/非第三方资源（仅 resource）
    """
    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            rec = actor.backend.performance_get(recording_id)
            return query_performance_items(
                rec,
                kind=kind,
                sort=sort,
                limit=limit,
                min_ms=min_ms,
                url_contains=url_contains,
                third_party=third_party,
            )

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def performance_detail(
    session: str,
    ref: str,
    recording_id: str | None = None,
) -> dict:
    """按 token 下钻性能实体（长任务/资源/布局偏移/insight）。

    Args:
        session: 会话名
        ref: token，形如 t12 / n3 / l1 / i2（可带方括号）
        recording_id: 可选 recording_id；缺省使用最新 recording
    """
    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            rec = actor.backend.performance_get(recording_id)
            return performance_detail_view(rec, ref)

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def performance_diff(session: str, before: str, after: str) -> dict:
    """对比两次性能录制，返回指标/长任务/资源/偏移/insights 的 delta 与证据 token。

    Args:
        session: 会话名
        before: 基线 recording_id（如 r1）
        after: 对比 recording_id（如 r2）
    """
    if not str(before or "").strip() or not str(after or "").strip():
        return ToolError(
            "invalid_argument", "before 与 after 必须是 recording_id"
        ).to_payload()

    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            before_rec = actor.backend.performance_get(str(before).strip())
            after_rec = actor.backend.performance_get(str(after).strip())
            return diff_recordings(before_rec, after_rec)

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool(structured_output=False)
def performance_view(
    session: str,
    recording_id: str | None = None,
    style: str = "llm",
) -> CallToolResult:
    """把性能录制渲染为图片（默认 LLM 优化布局）并返回图像 + token 图例/摘要。

    图像只作快速模式识别；精确数值请用 performance_summary / performance_items / performance_detail。

    Args:
        session: 会话名
        recording_id: 可选 recording_id；缺省使用最新 recording
        style: llm（默认：大字号、按耗时排序、直标数值）或 devtools（深色时间线风格）
    """
    style_value = (style or "llm").strip().lower()
    if style_value not in ("llm", "devtools"):
        payload = ToolError(
            "invalid_argument", f"未知的 style：{style}", hint="llm / devtools"
        ).to_payload()
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
            structured_content=payload,
            is_error=True,
        )
    try:
        actor = _get_actor(session, "read")
        rec = actor.call(lambda: actor.backend.performance_get(recording_id))
        data, meta = render_performance_view(rec, style=style_value)
        meta = {"ok": True, "session": session, **meta}
        encoded = base64.b64encode(data).decode("ascii")
        return CallToolResult(
            content=[
                ImageContent(type="image", data=encoded, mimeType="image/png"),
                TextContent(type="text", text=json.dumps(meta, ensure_ascii=False)),
            ],
            structured_content=meta,
        )
    except ToolError as exc:
        payload = exc.to_payload()
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
            structured_content=payload,
            is_error=True,
        )
    except Exception as exc:
        log.exception("性能视图渲染失败")
        payload = ToolError(
            "internal_error",
            f"{type(exc).__name__}: {exc}",
            hint="查看服务端日志",
        ).to_payload()
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
            structured_content=payload,
            is_error=True,
        )


@_tool()
def network_timing(
    session: str,
    recording_id: str | None = None,
    url_contains: str | None = None,
    limit: int = 20,
    sort: str = "duration",
    min_ms: float | None = None,
    third_party: bool | None = None,
) -> dict:
    """返回 recording 中资源的网络时间分解（DNS/connect/TLS/等待 TTFB/下载）。

    Args:
        session: 会话名
        recording_id: 可选 recording_id；缺省使用最新 recording
        url_contains: 资源 URL 子串过滤（大小写不敏感）
        limit: 1..100
        sort: duration（默认）/ start / wait / download
        min_ms: 最小总耗时（dur_ms）
        third_party: 仅返回第三方/非第三方资源
    """
    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            rec = actor.backend.performance_get(recording_id)
            return query_network_timing(
                rec,
                url_contains=url_contains,
                limit=limit,
                sort=sort,
                min_ms=min_ms,
                third_party=third_party,
            )

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded(run)


@_tool()
def coverage(
    session: str,
    kind: str = "js",
    duration_ms: float = 500.0,
    wait_until: str = "load",
) -> dict:
    """测量页面未使用的 JS/CSS 代码（CDP Coverage；会刷新当前页面后采集）。

    Args:
        session: 会话名
        kind: js（默认）或 css
        duration_ms: 页面等待完成后的观察时长 0..30000 毫秒
        wait_until: 刷新后等待策略：load / domcontentloaded / networkidle / render / none
    """
    kind_value = (kind or "js").strip().lower()
    if kind_value not in ("js", "css"):
        return ToolError(
            "invalid_argument", f"未知的 coverage kind：{kind}", hint="js / css"
        ).to_payload()
    if (
        isinstance(duration_ms, bool)
        or not isinstance(duration_ms, (int, float))
        or not 0 <= float(duration_ms) <= 30000
    ):
        return ToolError(
            "invalid_argument", "duration_ms 必须在 0..30000 之间"
        ).to_payload()
    wait_value = (wait_until or "load").strip().lower()
    if wait_value not in ("load", "domcontentloaded", "networkidle", "render", "none"):
        return ToolError(
            "invalid_argument",
            f"未知的 wait_until：{wait_until}",
            hint="load / domcontentloaded / networkidle / render / none",
        ).to_payload()

    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "write")

        def op() -> dict[str, Any]:
            return actor.backend.coverage(
                kind=kind_value,
                duration_ms=float(duration_ms),
                wait_until=wait_value,
            )

        call_timeout = max(
            float(settings.command_timeout),
            float(settings.page_load_timeout) + float(duration_ms) / 1000.0 + 20.0,
        )
        return {"ok": True, "session": session, **actor.call(op, timeout=call_timeout)}

    return _guarded(run)


@_tool()
def performance_start(session: str) -> dict:
    """开始交互式性能采集（在当前页面观察，直到 performance_stop）。

    适用于 SPA 路由切换、表单提交等操作序列；需要先 navigation 到目标页面。

    Args:
        session: 会话名
    """
    def run() -> dict[str, Any]:
        actor = _get_actor(session, "write")
        return {
            "ok": True,
            "session": session,
            **actor.call(lambda: actor.backend.performance_start()),
        }

    return _guarded(run)


@_tool()
def performance_stop(session: str) -> dict:
    """停止交互式性能采集并返回 recording 摘要（与 performance_record 同结构）。

    Args:
        session: 会话名
    """
    def run() -> dict[str, Any]:
        actor = _get_actor(session, "write")
        rec = actor.call(lambda: actor.backend.performance_stop())
        return {"ok": True, "session": session, **performance_summary_payload(rec)}

    return _guarded(run)


@_tool()
def performance_trace(
    session: str,
    mode: str = "reload",
    duration_ms: float = 1000.0,
    wait_until: str = "load",
) -> dict:
    """采集 CDP 原始 trace 落 artifact 并返回事件摘要（仅 cdp 模式）。

    Args:
        session: 会话名
        mode: reload（刷新并录制）或 collect（在当前页面观察）
        duration_ms: 采集窗口 100..30000 毫秒（reload 模式在页面等待完成后继续观察）
        wait_until: reload 模式等待策略：load / domcontentloaded / networkidle / render / none
    """
    mode_value = (mode or "reload").strip().lower()
    if mode_value not in ("reload", "collect"):
        return ToolError(
            "invalid_argument", f"未知的 mode：{mode}", hint="reload / collect"
        ).to_payload()
    if (
        isinstance(duration_ms, bool)
        or not isinstance(duration_ms, (int, float))
        or not 100 <= float(duration_ms) <= 30000
    ):
        return ToolError(
            "invalid_argument", "duration_ms 必须在 100..30000 之间"
        ).to_payload()
    wait_value = (wait_until or "load").strip().lower()
    if wait_value not in ("load", "domcontentloaded", "networkidle", "render", "none"):
        return ToolError(
            "invalid_argument",
            f"未知的 wait_until：{wait_until}",
            hint="load / domcontentloaded / networkidle / render / none",
        ).to_payload()

    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "write")
        target = _artifact_file(actor, "trace", "json")

        def op() -> dict[str, Any]:
            return actor.backend.performance_trace(
                str(target),
                mode=mode_value,
                duration_ms=float(duration_ms),
                wait_until=wait_value,
            )

        call_timeout = max(
            float(settings.command_timeout),
            float(settings.page_load_timeout) + float(duration_ms) / 1000.0 + 25.0,
        )
        return {"ok": True, "session": session, **actor.call(op, timeout=call_timeout)}

    return _guarded(run)


@_tool()
def performance_cold_start(
    session: str,
    executable: str,
    args: list[str] | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    target_url_contains: str | None = None,
    target_title_contains: str | None = None,
    wait_until: str = "load",
    duration_ms: float = 1500.0,
    trace: bool = True,
    keep_open: bool = False,
) -> dict:
    """启动 Electron/Chromium 应用并采集真实冷启动（首次文档 + 启动 trace）。

    由 selsnap 启动应用并自动附加 `--remote-debugging-port`，读取首次文档的
    buffered vitals/navigation/resources 与 CDP metrics；`trace=True` 时通过
    Chromium `--trace-startup` 采集从进程启动开始的 trace 并写入 artifact。
    不是 attach 后的 renderer reload。

    Args:
        session: 新会话名（不能与现有会话重名）
        executable: Electron/Chromium 可执行文件路径（如 LibrePen.exe）
        args: 传给应用的启动参数（如 app 目录）
        cwd: 可选工作目录
        env: 可选额外环境变量（仅字符串键值对；不会回显到结果）
        target_url_contains: 可选，按 URL 子串筛选首个 page 目标
        target_title_contains: 可选，按标题子串筛选首个 page 目标
        wait_until: 首窗等待策略：load（默认）/ domcontentloaded / networkidle / render / none
        duration_ms: 页面就绪后的额外观察窗口 0..30000 毫秒
        trace: 是否采集启动 trace（默认 True；--trace-startup 会带来一定启动开销）
        keep_open: 采集后是否保留会话/应用进程（默认 False，采集完自动关闭并结束进程）
    """
    duration_value = duration_ms
    if (
        isinstance(duration_value, bool)
        or not isinstance(duration_value, (int, float))
        or not 0 <= float(duration_value) <= 30000
    ):
        return ToolError(
            "invalid_argument", "duration_ms 必须在 0..30000 之间"
        ).to_payload()
    wait_value = (wait_until or "load").strip().lower()
    if wait_value not in (
        "load",
        "domcontentloaded",
        "networkidle",
        "render",
        "none",
    ):
        return ToolError(
            "invalid_argument",
            f"未知的 wait_until：{wait_until}",
            hint="load / domcontentloaded / networkidle / render / none",
        ).to_payload()
    if not isinstance(executable, str) or not executable.strip():
        return ToolError("invalid_argument", "executable 不能为空").to_payload()
    if args is not None and (
        not isinstance(args, list) or not all(isinstance(item, str) for item in args)
    ):
        return ToolError("invalid_argument", "args 必须是字符串数组").to_payload()
    if cwd is not None and not isinstance(cwd, str):
        return ToolError("invalid_argument", "cwd 必须是字符串").to_payload()
    if env is not None and (
        not isinstance(env, dict)
        or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in env.items()
        )
    ):
        return ToolError("invalid_argument", "env 必须是字符串键值对").to_payload()
    if not isinstance(trace, bool) or not isinstance(keep_open, bool):
        return ToolError(
            "invalid_argument", "trace 与 keep_open 必须是布尔值"
        ).to_payload()

    def run() -> dict[str, Any]:
        settings = _get_settings()
        registry = _get_registry()
        agent = _agent()
        session_name = registry._validate_name(session)
        if registry.peek(session_name) is not None:
            raise ToolError(
                "invalid_argument",
                f"会话 {session_name} 已存在；冷启动需要新会话名",
                hint="换一个会话名，或先 session_close 现有会话",
            )
        trace_path: Path | None = None
        trace_duration_s = 0
        if trace:
            trace_duration_s = max(
                1,
                min(60, int(math.ceil((float(duration_value) + 1500.0) / 1000.0))),
            )
            trace_path = _planned_artifact_file(
                settings, session_name, "cold-start-trace", "json"
            )
        registry.open(
            session_name,
            "cdp",
            None,
            agent=agent,
            auto_dialog="off",
            target_url_contains=target_url_contains,
            target_title_contains=target_title_contains,
            launch_executable=executable.strip(),
            launch_args=list(args or []),
            launch_cwd=(cwd or "").strip() or None,
            launch_env=dict(env or {}),
            launch_trace_path=str(trace_path) if trace_path is not None else None,
            launch_trace_duration_s=trace_duration_s,
        )
        actor = registry.get(session_name, agent, "write")

        def op() -> dict[str, Any]:
            return actor.backend.performance_cold_start(
                duration_ms=float(duration_value),
                wait_until=wait_value,
            )

        call_timeout = max(
            float(settings.command_timeout),
            float(settings.page_load_timeout) + float(duration_value) / 1000.0 + 35.0,
        )
        try:
            payload = actor.call(op, timeout=call_timeout)
        except BaseException:
            if not keep_open:
                try:
                    registry.close(session_name, agent)
                except Exception:
                    pass
            raise
        rec = payload.get("recording") or {}
        cold_start = payload.get("cold_start") or {}
        result: dict[str, Any] = {
            "ok": True,
            "session": session_name,
            "keep_open": bool(keep_open),
            **performance_summary_payload(rec),
            "cold_start": cold_start,
        }
        if not keep_open:
            try:
                registry.close(session_name, agent)
                result["session_closed"] = True
            except Exception as exc:
                result["session_closed"] = False
                result["close_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        return result

    return _guarded(run)


@_tool()
def download(session: str, ref: str, timeout: float = 30.0) -> dict:
    """点击元素触发下载，等待文件完成并返回路径。

    Args:
        session: 会话名
        ref: 触发下载的元素 ref
        timeout: 等待完成秒数（1..300）
    """
    return _action(session, lambda runner: runner.download(ref, timeout=timeout))


@_tool()
def upload(session: str, ref: str, paths: list[str]) -> dict:
    """将本地文件上传到 file input。

    Args:
        session: 会话名
        ref: file input 的 ref
        paths: 文件路径数组（必须在 --upload-root 下）
    """
    try:
        files = _validate_upload_paths(paths)
        ref_value = normalize_ref(ref)
    except ToolError as exc:
        return exc.to_payload()

    def run() -> dict[str, Any]:
        actor = _get_actor(session, "write")

        def op() -> dict[str, Any]:
            try:
                url = actor.backend.current_url
            except Exception:
                url = ""
            actor.backend.upload_files(ref_value, files)
            return {
                "ref": ref_value,
                "paths": files,
                "count": len(files),
                "url": url,
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded_session(session, run)


@_tool()
def tabs(
    session: str,
    action: str = "list",
    index: int | None = None,
    url: str | None = None,
    window: bool = False,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
) -> dict:
    """标签页管理：list / new / switch / close（含弹窗接管）。

    Args:
        session: 会话名
        action: list / new / switch / close
        index: switch/close 的目标索引（0 起）
        url: new 时打开的 URL
        window: new 时尝试新窗口
        wait_until: new/switch/close 后的等待策略
        settle_timeout: 覆盖服务端 settle 超时（秒）
        min_nodes: render 等待的最小 body 节点数
    """
    action_value = (action or "list").strip().lower()
    if action_value not in ("list", "new", "switch", "close"):
        return ToolError(
            "invalid_argument", f"未知 tabs action：{action}", hint="list / new / switch / close"
        ).to_payload()
    if action_value in ("switch", "close") and index is not None:
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            return ToolError("invalid_argument", "index 必须是非负整数").to_payload()
    target = None
    if action_value == "new" and url is not None:
        try:
            target = _normalize_url(url)
        except ToolError as exc:
            return exc.to_payload()

    def run() -> dict[str, Any]:
        settings = _get_settings()
        access = "read" if action_value == "list" else "write"
        actor = _get_actor(session, access)

        def op() -> dict[str, Any]:
            wait = None
            if action_value == "new":
                actor.backend.tab_new(target, window=bool(window))
            elif action_value == "switch":
                if index is None:
                    raise ToolError("invalid_argument", "switch 需要 index")
                actor.backend.tab_switch(index)
            elif action_value == "close":
                actor.backend.tab_close(index)
            if action_value != "list":
                current_tabs = actor.backend.tab_list()
                if current_tabs and not (action_value == "new" and target is None):
                    wait = actor.backend.wait_until(
                        wait_until,
                        timeout=(
                            settle_timeout
                            if settle_timeout is not None
                            else settings.settle_timeout
                        ),
                        min_nodes=min_nodes,
                    )
                actor.reset_navigation_state()
            current_tabs = actor.backend.tab_list() if action_value != "list" else actor.backend.tab_list()
            active = next(
                (item for item in current_tabs if item.get("active")),
                current_tabs[-1] if current_tabs else None,
            )
            try:
                current_url = actor.backend.current_url
            except Exception:
                current_url = active.get("url") if active else ""
            try:
                doc_id = actor.backend.doc_id()
            except Exception:
                doc_id = None
            return {
                "action": action_value,
                "tabs": current_tabs,
                "count": len(current_tabs),
                "active": active,
                "url": current_url,
                "doc_id": doc_id,
                "wait": wait,
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded_session(session, run)


@_tool("cookies")
def cookie_store(
    session: str,
    action: str = "list",
    path: str | None = None,
    cookies: list[dict[str, Any]] | None = None,
) -> dict:
    """会话 cookie 管理：list / export / import / clear。

    Args:
        session: 会话名
        action: list / export / import / clear
        path: import 时读取的 JSON 文件（需在 upload-root 或 artifact 目录）
        cookies: import 时可直接传入 cookie 数组
    """
    action_value = (action or "list").strip().lower()
    if action_value not in ("list", "export", "import", "clear"):
        return ToolError(
            "invalid_argument",
            f"未知 cookies action：{action}",
            hint="list / export / import / clear",
        ).to_payload()

    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "write")

        def op() -> dict[str, Any]:
            if action_value == "list":
                data = actor.backend.get_all_cookies()
                return {"action": action_value, "cookies": data, "count": len(data)}
            if action_value == "export":
                data = actor.backend.get_all_cookies()
                target = _artifact_file(actor, "cookies", "json")
                payload = json.dumps(data, ensure_ascii=False, indent=2)
                target.write_text(payload, encoding="utf-8")
                digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                return {
                    "action": action_value,
                    "path": str(target.resolve()),
                    "count": len(data),
                    "sha256": digest,
                }
            if action_value == "clear":
                data = actor.backend.get_all_cookies()
                actor.backend.clear_all_cookies()
                return {"action": action_value, "count": len(data)}
            if cookies is not None:
                source = cookies
            elif path:
                file_path = _resolve_within(
                    path, [settings.upload_root, settings.artifact_dir]
                )
                if not file_path.is_file():
                    raise ToolError("invalid_argument", f"cookie 文件不存在：{path}")
                try:
                    source = json.loads(file_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ToolError("invalid_argument", f"cookie 文件解析失败：{exc}") from exc
                if isinstance(source, dict):
                    source = source.get("cookies")
            else:
                raise ToolError("invalid_argument", "import 需要 path 或 cookies")
            cleaned = _validate_cookies(source)
            actor.backend.set_all_cookies(cleaned)
            return {"action": action_value, "count": len(cleaned)}

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded_session(session, run)


@_tool()
def print_to_pdf(
    session: str,
    landscape: bool = False,
    print_background: bool = True,
    paper_width: float = 8.27,
    paper_height: float = 11.69,
    margin: float = 0.4,
    wait_until: str = "render",
    settle_timeout: float | None = None,
) -> dict:
    """将当前页面打印为 PDF 并返回路径/hash。

    Args:
        session: 会话名
        landscape: 横向
        print_background: 打印背景
        paper_width: 纸张宽度（英寸）
        paper_height: 纸张高度（英寸）
        margin: 四周 margin（英寸）
        wait_until: 打印前等待策略
        settle_timeout: 覆盖服务端 settle 超时（秒）
    """
    for name, value, low, high in (
        ("paper_width", paper_width, 1.0, 50.0),
        ("paper_height", paper_height, 1.0, 50.0),
        ("margin", margin, 0.0, 5.0),
    ):
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return ToolError("invalid_argument", f"{name} 必须是数字").to_payload()
        if parsed < low or parsed > high:
            return ToolError(
                "invalid_argument", f"{name} 必须在 {low}..{high} 之间"
            ).to_payload()

    def run() -> dict[str, Any]:
        settings = _get_settings()
        actor = _get_actor(session, "read")

        def op() -> dict[str, Any]:
            wait = actor.backend.wait_until(
                wait_until,
                timeout=(
                    settle_timeout
                    if settle_timeout is not None
                    else settings.settle_timeout
                ),
            )
            target = _artifact_file(actor, "page", "pdf")
            data = actor.backend.print_pdf(
                str(target),
                landscape=bool(landscape),
                print_background=bool(print_background),
                paper_width=float(paper_width),
                paper_height=float(paper_height),
                margin=float(margin),
            )
            try:
                current_url = actor.backend.current_url
            except Exception:
                current_url = ""
            try:
                doc_id = actor.backend.doc_id()
            except Exception:
                doc_id = None
            return {
                "path": str(target.resolve()),
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "url": current_url,
                "doc_id": doc_id,
                "wait": wait,
            }

        return {"ok": True, "session": session, **actor.call(op)}

    return _guarded_session(session, run)


@_tool(structured_output=False)
def screenshot(
    session: str,
    ref: str | None = None,
    full_page: bool = False,
    annotate: bool = False,
    clip: dict[str, float] | None = None,
    format: str = "png",
    quality: int = 85,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
) -> CallToolResult:
    """截图并返回图像内容；可截取视口、整页、元素或 clip 区域。

    Args:
        session: 会话名
        ref: 可选；元素 ref，给出时返回元素截图
        full_page: 是否截取整页（ref 存在时自动整页再裁剪）
        annotate: 是否在截图上叠加 ref 标注气泡
        clip: 可选 {x,y,width,height}，CSS 像素；整页时为文档坐标
        format: png（默认）或 jpeg
        quality: JPEG 质量 1..100
        wait_until: 截图前等待策略，默认 render，避免 SPA 首屏白屏
        settle_timeout: 覆盖服务端 settle 超时（秒）
        min_nodes: render 等待的最小 body 节点数
    """
    try:
        settings = _get_settings()
        actor = _get_actor(session, "read")

        def op() -> tuple[bytes, dict[str, Any]]:
            started = time.perf_counter()
            data, meta = capture_screenshot(
                actor,
                settings,
                ref=ref,
                full_page=full_page,
                annotate=annotate,
                clip=clip,
                image_format=format,
                quality=quality,
                wait_until=wait_until,
                settle_timeout=settle_timeout,
                min_nodes=min_nodes,
            )
            meta["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
            return data, meta

        data, meta = actor.call(op)
        encoded = base64.b64encode(data).decode("ascii")
        return CallToolResult(
            content=[
                ImageContent(
                    type="image",
                    data=encoded,
                    mimeType=str(meta.get("mime_type") or "image/png"),
                ),
                TextContent(
                    type="text", text=json.dumps(meta, ensure_ascii=False)
                ),
            ],
            structured_content=meta,
        )
    except ToolError as exc:
        _attach_error_snapshot(session, exc)
        payload = exc.to_payload()
        return CallToolResult(
            content=[
                TextContent(
                    type="text", text=json.dumps(payload, ensure_ascii=False)
                )
            ],
            structured_content=payload,
            is_error=True,
        )
    except Exception as exc:
        log.exception("截图失败")
        payload = ToolError(
            "internal_error",
            f"{type(exc).__name__}: {exc}",
            hint="查看服务端日志",
        ).to_payload()
        return CallToolResult(
            content=[
                TextContent(
                    type="text", text=json.dumps(payload, ensure_ascii=False)
                )
            ],
            structured_content=payload,
            is_error=True,
        )


@_tool()
def click(
    session: str,
    ref: str,
    button: str = "left",
    count: int = 1,
    full: bool = False,
    settle_timeout: float | None = None,
) -> dict:
    """点击快照中的元素。

    Args:
        session: 会话名
        ref: 快照中的元素引用，如 e12
        button: 鼠标键，left（默认）或 right
        count: 点击次数，1（默认）或 2（双击）
        full: 强制返回动作后的完整快照（默认仅返回 diff）
    """
    return _action(
        session,
        lambda runner: runner.click(
            ref,
            button=button,
            count=count,
            full=full,
            settle_timeout=settle_timeout,
        ),
    )


@_tool("type")
def type_text(
    session: str,
    ref: str,
    text: str,
    clear: bool = True,
    submit: bool = False,
    full: bool = False,
    settle_timeout: float | None = None,
) -> dict:
    """向输入元素输入文本。

    Args:
        session: 会话名
        ref: 快照中的元素引用，如 e12
        text: 要输入的文本
        clear: 输入前清空现有内容（默认 True）
        submit: 输入后按 Enter（默认 False）
        full: 强制返回动作后的完整快照（默认仅返回 diff）
    """
    return _action(
        session,
        lambda runner: runner.type_text(
            ref,
            text,
            clear=clear,
            submit=submit,
            full=full,
            settle_timeout=settle_timeout,
        ),
    )


@_tool()
def fill(
    session: str,
    ref: str,
    value: str,
    verify: bool = True,
    full: bool = False,
    settle_timeout: float | None = None,
) -> dict:
    """填充输入框（React/Vue 受控表单推荐）。

    用原生 setter 赋值并派发 input/change 事件，绕过框架 value tracker；
    返回写入值（密码脱敏）、校验状态与表单错误文本。

    Args:
        session: 会话名
        ref: 输入框 / textarea / contenteditable 的 ref
        value: 要写入的值（整体替换）
        verify: 是否校验 el.value 与写入值一致（默认 True）
        full: 强制返回动作后的完整快照（默认仅返回 diff）
    """
    return _action(
        session,
        lambda runner: runner.fill(
            ref,
            value,
            verify=verify,
            full=full,
            settle_timeout=settle_timeout,
        ),
    )


@_tool()
def form_state(session: str) -> dict:
    """返回当前页面所有表单字段的值/有效性/错误提示。

    用于调试登录、注册等受控表单；密码值脱敏。

    Args:
        session: 会话名
    """
    def run() -> dict[str, Any]:
        actor = _get_actor(session, "read")
        return {
            "ok": True,
            "session": session,
            **actor.call(lambda: actor.backend.form_state()),
        }

    return _guarded_session(session, run)


@_tool("select")
def select_option(
    session: str,
    ref: str,
    option: str,
    full: bool = False,
    settle_timeout: float | None = None,
) -> dict:
    """选择原生下拉框中的选项。

    Args:
        session: 会话名
        ref: 快照中的下拉框引用
        option: 选项的 value 或可见文本（大小写不敏感）
        full: 强制返回动作后的完整快照（默认仅返回 diff）
    """
    return _action(
        session,
        lambda runner: runner.select(
            ref, option, full=full, settle_timeout=settle_timeout
        ),
    )


@_tool()
def press(
    session: str,
    keys: str,
    ref: str | None = None,
    full: bool = False,
    settle_timeout: float | None = None,
) -> dict:
    """向当前焦点或指定元素发送按键。

    Args:
        session: 会话名
        keys: 按键或组合，如 Enter、Tab、Control+a、Shift+Tab
        ref: 可选；给出时先聚焦该元素
        full: 强制返回动作后的完整快照（默认仅返回 diff）
    """
    return _action(
        session,
        lambda runner: runner.press(
            keys, ref=ref, full=full, settle_timeout=settle_timeout
        ),
    )


@_tool()
def hover(
    session: str,
    ref: str,
    full: bool = False,
    settle_timeout: float | None = None,
) -> dict:
    """将鼠标悬停到元素上。

    Args:
        session: 会话名
        ref: 快照中的元素引用
        full: 强制返回动作后的完整快照（默认仅返回 diff）
    """
    return _action(
        session,
        lambda runner: runner.hover(
            ref, full=full, settle_timeout=settle_timeout
        ),
    )


@_tool()
def scroll(
    session: str,
    ref: str | None = None,
    dy: int = 600,
    full: bool = False,
    settle_timeout: float | None = None,
) -> dict:
    """滚动页面；给出 ref 时将该元素滚动到视口中央。

    Args:
        session: 会话名
        ref: 可选；为目标元素引用
        dy: 无 ref 时的垂直滚动像素（正数向下）
        full: 强制返回动作后的完整快照（默认仅返回 diff）
    """
    return _action(
        session,
        lambda runner: runner.scroll(
            ref=ref, dy=dy, full=full, settle_timeout=settle_timeout
        ),
    )


@_tool()
def click_at(
    session: str,
    x: float,
    y: float,
    button: str = "left",
    count: int = 1,
    full: bool = False,
    settle_timeout: float | None = None,
) -> dict:
    """按视口坐标点击（用于 canvas 或没有 ref 的区域）。

    Args:
        session: 会话名
        x: 视口内 x 坐标（CSS 像素）
        y: 视口内 y 坐标（CSS 像素）
        button: 鼠标键，left / right
        count: 点击次数，1 / 2
        full: 强制返回动作后的完整快照（默认仅返回 diff）
    """
    return _action(
        session,
        lambda runner: runner.click_at(
            x,
            y,
            button=button,
            count=count,
            full=full,
            settle_timeout=settle_timeout,
        ),
    )


@_tool()
def dialog(
    session: str,
    action: str = "accept",
    text: str | None = None,
    full: bool = False,
    settle_timeout: float | None = None,
) -> dict:
    """处理原生 alert/confirm/prompt 对话框。

    Args:
        session: 会话名
        action: accept（确认）或 dismiss（取消）
        text: prompt 对话框要输入的文本
        full: 强制返回动作后的完整快照（默认仅返回 diff）
    """
    return _action(
        session,
        lambda runner: runner.dialog(
            action, text=text, full=full, settle_timeout=settle_timeout
        ),
    )


@_tool()
def version() -> dict:
    """返回服务名称与版本号。"""
    return {"ok": True, "name": "selsnap", "version": __version__}


@_tool()
def health() -> dict:
    """启动自检：返回版本、配置摘要与当前可见会话数。"""
    settings = _get_settings()
    registry = _get_registry()
    sessions = registry.list(_agent())
    return {
        "ok": True,
        "name": "selsnap",
        "version": __version__,
        "sessions": len(sessions),
        "browser": settings.browser_path or "(auto)",
        "headless": settings.headless,
        "capture_logs": settings.capture_logs,
        "js_eval": settings.js_eval_mode,
        "snapshot_max_nodes": settings.snapshot_max_nodes,
        "snapshot_max_chars": settings.snapshot_max_chars,
        "pool_size": settings.pool_size,
    }


def _build_app(settings: Settings):
    app = mcp.streamable_http_app(
        streamable_http_path=settings.path,
        host=settings.host,
    )
    token_map = build_token_map(
        settings.token, settings.tokens_json, settings.default_agent
    )
    app.add_middleware(
        BearerAuthMiddleware,
        token_map=token_map,
        default_agent=settings.default_agent,
    )
    return app, token_map


def main(argv: list[str] | None = None) -> None:
    global _settings, _registry, _audit

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    _settings = load_settings(argv)
    try:
        _audit = AuditLogger(_settings.audit_dir, _settings.audit_enabled)
        app, token_map = _build_app(_settings)
    except ValueError as exc:
        raise SystemExit(f"配置错误：{exc}") from exc

    cleanup_orphans(_settings.profile_root)
    if _settings.js_eval_mode != "off":
        log.info(
            "js_eval 已启用（%s）；readonly 只是静态误操作防护，不是安全边界",
            _settings.js_eval_mode,
        )
    if not _settings.browser_path:
        log.warning("未找到项目内 Chrome，SeleniumBase 将自动发现浏览器（可能不稳定）")
    _registry = SessionRegistry(_settings)
    log.info(
        "selsnap 启动：http://%s:%s%s（pool=%s, headless=%s, auth=%s）",
        _settings.host,
        _settings.port,
        _settings.path,
        _settings.pool_size,
        _settings.headless,
        "on" if token_map else "off",
    )
    try:
        uvicorn.run(
            app,
            host=_settings.host,
            port=_settings.port,
            log_level="info",
        )
    finally:
        _registry.close_all()


if __name__ == "__main__":
    main()
