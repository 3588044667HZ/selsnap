from __future__ import annotations

import logging
import queue
import re
import threading
import time
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .backend import BrowserBackend
from .cdp_attach import normalize_target_filter, parse_cdp_url
from .config import MODE_ORDER, VALID_MODES, Settings
from .errors import ToolError
from .identity import AGENT_RE

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
GRANT_MODES = ("read", "write", "revoke")
MAX_SHARE_TTL = 30 * 24 * 3600


def profile_owner_path(settings: Settings, profile: str) -> Path:
    return Path(settings.profile_root) / f"{profile}.owner"


def claim_profile_owner(settings: Settings, profile: str, agent: str) -> None:
    path = profile_owner_path(settings, profile)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as handle:
            handle.write(agent)
        return
    except FileExistsError:
        pass
    except OSError as exc:
        raise ToolError(
            "browser_launch_failed",
            f"无法写入 profile 归属文件：{path}",
            details={"error": str(exc)},
        ) from exc
    try:
        owner = path.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if not owner:
        try:
            path.write_text(agent, encoding="utf-8")
        except OSError:
            return
        return
    if owner != agent:
        raise ToolError(
            "forbidden",
            f"profile {profile} 归属其他 agent",
            hint="profile 默认对创建它的 agent 私有；需要管理员删除 .owner 文件后再切换",
            details={"profile": profile, "owner": owner},
        )


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


class SessionActor:
    def __init__(
        self,
        name: str,
        mode: str,
        headless: bool,
        settings: Settings,
        owner: str = "local",
        auto_escalate: bool = False,
        profile: str | None = None,
        auto_dialog: str = "off",
        cdp_url: str | None = None,
        target_url_contains: str | None = None,
        target_title_contains: str | None = None,
        launch_executable: str | None = None,
        launch_args: list[str] | None = None,
        launch_cwd: str | None = None,
        launch_env: dict[str, str] | None = None,
        launch_trace_path: str | None = None,
        launch_trace_duration_s: int = 0,
    ) -> None:
        self.name = name
        self.mode = mode
        self.headless = headless
        self.settings = settings
        self.owner = owner
        self.auto_escalate = bool(auto_escalate)
        self.auto_dialog = str(auto_dialog or "off")
        self.profile_name = profile or name
        self.profile_dir = str(Path(settings.profile_root) / self.profile_name)
        self.download_dir = str(Path(settings.download_dir) / name)
        self.cdp_url = (cdp_url or "").strip() or None
        self.target_url_contains = target_url_contains
        self.target_title_contains = target_title_contains
        self.launch_executable = (launch_executable or "").strip() or None
        self.launch_args = [str(item) for item in (launch_args or [])]
        self.launch_cwd = launch_cwd
        self.launch_env = {str(k): str(v) for k, v in (launch_env or {}).items()}
        self.launch_trace_path = launch_trace_path
        self.launch_trace_duration_s = max(0, int(launch_trace_duration_s or 0))
        self.backend = self._new_backend(mode)
        self.browser_version = ""
        self.created_at = utc_now()
        self.last_doc_id: str | None = None
        self.last_tree: dict[str, Any] | None = None
        self.last_snapshot_text = ""
        self.last_url = ""
        self.ref_counter = 0
        self.last_used = time.monotonic()
        self._grants: dict[str, dict[str, Any]] = {}
        self._acl_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(
            target=self._run, name=f"selsnap-{name}", daemon=True
        )
        self._closed = False
        self._suspended = False
        self._resume_hook: Callable[[], None] | None = None

    def _new_backend(self, mode: str) -> BrowserBackend:
        if self.cdp_url:
            return BrowserBackend(
                mode=mode,
                browser_path=self.settings.browser_path,
                headless=self.headless,
                page_load_timeout=self.settings.page_load_timeout,
                profile_dir=self.profile_dir,
                download_dir=self.download_dir,
                capture_logs=self.settings.capture_logs,
                restore_session=self.settings.restore_session,
                auto_dialog=self.auto_dialog,
                cdp_url=self.cdp_url,
                target_url_contains=self.target_url_contains,
                target_title_contains=self.target_title_contains,
            )
        if self.launch_executable:
            return BrowserBackend(
                mode=mode,
                browser_path=self.settings.browser_path,
                headless=self.headless,
                page_load_timeout=self.settings.page_load_timeout,
                profile_dir=self.profile_dir,
                download_dir=self.download_dir,
                capture_logs=self.settings.capture_logs,
                restore_session=self.settings.restore_session,
                auto_dialog=self.auto_dialog,
                target_url_contains=self.target_url_contains,
                target_title_contains=self.target_title_contains,
                launch_executable=self.launch_executable,
                launch_args=self.launch_args,
                launch_cwd=self.launch_cwd,
                launch_env=self.launch_env,
                launch_trace_path=self.launch_trace_path,
                launch_trace_duration_s=self.launch_trace_duration_s,
            )
        return BrowserBackend(
            mode=mode,
            browser_path=self.settings.browser_path,
            headless=self.headless,
            page_load_timeout=self.settings.page_load_timeout,
            profile_dir=self.profile_dir,
            download_dir=self.download_dir,
            capture_logs=self.settings.capture_logs,
            restore_session=self.settings.restore_session,
            auto_dialog=self.auto_dialog,
        )

    @property
    def suspended(self) -> bool:
        return self._suspended

    @property
    def closed(self) -> bool:
        return self._closed

    def start(self) -> None:
        with self._lifecycle_lock:
            self._thread.start()
            self.browser_version = self._submit(
                self.backend.open, self.settings.command_timeout
            )
            self.last_used = time.monotonic()

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                break
            future, fn = item
            if future.cancelled():
                continue
            try:
                result = fn()
            except BaseException as exc:
                if not future.done():
                    future.set_exception(exc)
            else:
                if not future.done():
                    future.set_result(result)

    def _submit(self, fn: Callable[[], Any], timeout: float) -> Any:
        future: Future = Future()
        self._queue.put((future, fn))
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            raise ToolError(
                "timeout",
                f"会话 {self.name} 操作超时（{timeout}s）",
                hint="浏览器可能仍在加载；稍后重试或提高 command_timeout",
            ) from exc

    def call(self, fn: Callable[[], Any], timeout: float | None = None) -> Any:
        for _ in range(2):
            if self._suspended:
                if self._resume_hook is None:
                    raise ToolError(
                        "session_suspended",
                        f"会话 {self.name} 已因空闲挂起",
                        hint="调用 session_attach 以恢复会话",
                    )
                self._resume_hook()
            with self._lifecycle_lock:
                if self._closed:
                    raise ToolError("session_closed", f"会话 {self.name} 已关闭")
                if self._suspended:
                    continue
                try:
                    return self._submit(fn, timeout or self.settings.command_timeout)
                finally:
                    try:
                        self.backend.poll_logs()
                    except Exception:
                        log.debug("采集会话日志失败", exc_info=True)
                    self.last_used = time.monotonic()
        raise ToolError(
            "session_suspended",
            f"会话 {self.name} 已因空闲挂起",
            hint="稍后重试，或调用 session_attach 恢复会话",
        )

    def can_read(self, agent: str) -> bool:
        return self._access(agent, "read")

    def can_write(self, agent: str) -> bool:
        return self._access(agent, "write")

    def _access(self, agent: str, required: str) -> bool:
        if agent == self.owner:
            return True
        with self._acl_lock:
            grant = self._grants.get(agent)
        if not grant:
            return False
        expires = grant.get("expires_at")
        if expires is not None and expires <= time.time():
            with self._acl_lock:
                self._grants.pop(agent, None)
            return False
        return grant.get("mode") == "write" or required == "read"

    def require_access(self, agent: str, required: str) -> None:
        if self._access(agent, required):
            return
        raise ToolError(
            "forbidden",
            f"agent {agent} 无权{required}访问会话 {self.name}",
            hint="会话默认私有；由 owner 调用 session_share 授权",
            details={"owner": self.owner, "required": required},
        )

    def share(self, agent: str, mode: str, ttl: float | None = None) -> dict[str, Any]:
        if not AGENT_RE.match(agent or ""):
            raise ToolError(
                "invalid_argument",
                "agent 名必须是 1-64 位字母、数字、点、下划线或短横线",
            )
        if mode not in GRANT_MODES:
            raise ToolError(
                "invalid_argument", f"未知共享模式：{mode}", hint="read / write / revoke"
            )
        if agent == self.owner:
            raise ToolError("invalid_argument", "owner 已拥有全部权限，无需共享")
        with self._acl_lock:
            if mode == "revoke":
                existed = self._grants.pop(agent, None) is not None
                return {"agent": agent, "mode": "revoke", "revoked": existed}
            if ttl is not None:
                if ttl <= 0 or ttl > MAX_SHARE_TTL:
                    raise ToolError(
                        "invalid_argument",
                        f"ttl 必须在 (0, {MAX_SHARE_TTL}] 秒之间",
                    )
            now = time.time()
            entry = {
                "mode": mode,
                "created_at": now,
                "expires_at": (now + ttl) if ttl else None,
            }
            self._grants[agent] = entry
            return {
                "agent": agent,
                "mode": mode,
                "expires_at": _iso(entry["expires_at"]),
            }

    def grants(self) -> list[dict[str, Any]]:
        now = time.time()
        result: list[dict[str, Any]] = []
        with self._acl_lock:
            for agent, entry in list(self._grants.items()):
                expires = entry.get("expires_at")
                if expires is not None and expires <= now:
                    self._grants.pop(agent, None)
                    continue
                result.append(
                    {
                        "agent": agent,
                        "mode": entry.get("mode"),
                        "expires_at": _iso(expires),
                    }
                )
        return sorted(result, key=lambda item: item["agent"])

    def info(self, agent: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "mode": self.mode,
            "headless": self.headless,
            "browser_version": self.browser_version,
            "created_at": self.created_at,
            "closed": self._closed,
            "suspended": self._suspended,
            "owner": self.owner,
            "auto_escalate": self.auto_escalate,
            "auto_dialog": self.auto_dialog,
            "profile": self.profile_name,
            "download_dir": self.download_dir,
            "attached": bool(self.cdp_url),
            "launched": bool(self.launch_executable),
            "cdp_url": self.cdp_url,
            "target": getattr(self.backend, "cdp_target", None),
            "launch": getattr(self.backend, "launch_info", None),
        }
        if agent is None or agent == self.owner:
            payload["shared_with"] = self.grants()
        return payload

    def record_snapshot(self, result: dict[str, Any]) -> None:
        # 只在 actor 线程内调用，避免跨线程读写快照状态
        self.last_doc_id = result.get("doc_id")
        self.last_tree = result.get("tree")
        self.last_snapshot_text = result.get("snapshot") or ""
        self.last_url = result.get("url") or ""
        stats = result.get("stats") or {}
        self.observe_ref_counter(stats.get("ref_counter"))

    def observe_ref_counter(self, counter: Any) -> None:
        if isinstance(counter, int) and counter > self.ref_counter:
            self.ref_counter = counter

    def reset_navigation_state(self) -> None:
        self.last_doc_id = None
        self.last_tree = None
        self.last_snapshot_text = ""
        self.last_url = ""

    def observe_query(self, doc_id: str | None, ref_counter: Any, url: str = "") -> None:
        # query 也能登记临时 ref；文档变化时作废旧快照对比基线
        self.observe_ref_counter(ref_counter)
        if doc_id and doc_id != self.last_doc_id:
            self.last_doc_id = doc_id
            self.last_tree = None
            self.last_snapshot_text = ""
            if url:
                self.last_url = url

    @property
    def next_ref_base(self) -> int:
        # 新文档从上一文档的最大 ref 继续（refFor 会先自增，故直接用 ref_counter）
        return self.ref_counter

    def next_mode(self) -> str | None:
        try:
            index = MODE_ORDER.index(self.mode)
        except ValueError:
            return None
        if index + 1 >= len(MODE_ORDER):
            return None
        return MODE_ORDER[index + 1]

    def escalate_locked(self, target: str) -> dict[str, Any]:
        # 必须在 actor 线程内调用
        if self._closed:
            raise ToolError("session_closed", f"会话 {self.name} 已关闭")
        if self._suspended:
            raise ToolError("session_suspended", f"会话 {self.name} 已挂起")
        if target not in VALID_MODES:
            raise ToolError(
                "invalid_mode", f"未知模式：{target}", hint="standard / uc / cdp"
            )
        if target == self.mode:
            raise ToolError("invalid_argument", f"会话已处于 {target} 模式")
        try:
            url = self.backend.current_url
        except Exception:
            url = self.last_url
        self.backend.quit()
        self.backend = self._new_backend(target)
        self.mode = target
        try:
            self.browser_version = self.backend.open()
            if url and url != "about:blank":
                self.backend.navigate(url)
        except Exception:
            self.last_doc_id = None
            self.last_tree = None
            raise
        self.last_doc_id = None
        self.last_tree = None
        self.last_snapshot_text = ""
        self.last_url = url or ""
        self.last_used = time.monotonic()
        return {
            "mode": target,
            "browser_version": self.browser_version,
            "url": url,
        }

    def suspend(self, if_idle_for: float | None = None) -> bool:
        if self.cdp_url or self.launch_executable:
            return False
        with self._lifecycle_lock:
            if self._closed or self._suspended:
                return False
            if (
                if_idle_for is not None
                and time.monotonic() - self.last_used < if_idle_for
            ):
                return False
            try:
                self.last_url = self.backend.current_url or self.last_url
            except Exception:
                pass
            try:
                self._submit(self.backend.quit, 15.0)
            except Exception:
                log.warning("挂起会话 %s 时关闭浏览器失败", self.name, exc_info=True)
            self._suspended = True
            self.last_doc_id = None
            self.last_tree = None
            log.info("会话 %s 因空闲挂起（profile 保留：%s）", self.name, self.profile_dir)
            return True

    def resume(self) -> bool:
        with self._lifecycle_lock:
            if self._closed or not self._suspended:
                return False
            try:
                self.browser_version = self._submit(
                    self.backend.open, self.settings.command_timeout
                )
                if self.last_url and self.last_url != "about:blank":
                    self.backend.navigate(self.last_url)
                try:
                    snap = self.backend.snapshot(
                        self.settings.snapshot_max_nodes,
                        self.settings.snapshot_max_chars,
                        ref_base=self.next_ref_base,
                    )
                    self.record_snapshot(snap)
                except ToolError:
                    log.warning("恢复会话 %s 后快照失败", self.name, exc_info=True)
            except Exception:
                try:
                    self._submit(self.backend.quit, 15.0)
                except Exception:
                    pass
                raise
            self._suspended = False
            self.last_used = time.monotonic()
            log.info("会话 %s 已恢复", self.name)
            return True

    def close(self) -> None:
        with self._lifecycle_lock:
            if self._closed:
                return
            try:
                self._submit(self.backend.quit, 15.0)
            except Exception:
                log.warning("关闭会话 %s 时 backend.quit 失败", self.name, exc_info=True)
            self._closed = True
            self._queue.put(None)
            self._thread.join(timeout=10)


@dataclass
class SessionRegistry:
    settings: Settings

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, SessionActor] = {}
        self._pool = threading.BoundedSemaphore(self.settings.pool_size)
        self._closed = False
        self._permit_held: dict[str, bool] = {}
        self._profile_owners: dict[str, str] = {}
        self._lifecycle_locks: dict[str, threading.Lock] = {}
        self._stop = threading.Event()
        self._sweeper: threading.Thread | None = None
        if self.settings.idle_timeout > 0:
            self._sweeper = threading.Thread(
                target=self._idle_loop, name="selsnap-idle", daemon=True
            )
            self._sweeper.start()

    def _validate_name(self, name: str) -> str:
        cleaned = (name or "").strip()
        if not NAME_RE.match(cleaned):
            raise ToolError(
                "invalid_argument",
                "会话名必须是 1-64 位字母、数字、点、下划线或短横线",
            )
        return cleaned

    def _actor_lock(self, name: str) -> threading.Lock:
        with self._lock:
            return self._lifecycle_locks.setdefault(name, threading.Lock())

    def open(
        self,
        name: str,
        mode: str = "standard",
        headless: bool | None = None,
        agent: str = "local",
        auto_escalate: bool = False,
        profile: str | None = None,
        auto_dialog: str = "off",
        cdp_url: str | None = None,
        target_url_contains: str | None = None,
        target_title_contains: str | None = None,
        launch_executable: str | None = None,
        launch_args: list[str] | None = None,
        launch_cwd: str | None = None,
        launch_env: dict[str, str] | None = None,
        launch_trace_path: str | None = None,
        launch_trace_duration_s: int = 0,
    ) -> dict[str, Any]:
        name = self._validate_name(name)
        profile_name = (profile or name).strip()
        if not NAME_RE.match(profile_name):
            raise ToolError(
                "invalid_argument",
                "profile 名必须是 1-64 位字母、数字、点、下划线或短横线",
            )
        if launch_executable is not None and not isinstance(launch_executable, str):
            raise ToolError("invalid_argument", "launch_executable 必须是字符串")
        launch_exe = (
            (launch_executable or "").strip() or None
            if isinstance(launch_executable, str)
            else None
        )
        launch_requested = bool(
            launch_executable is not None
            or launch_args is not None
            or launch_cwd is not None
            or launch_env is not None
            or launch_trace_path is not None
            or launch_trace_duration_s
        )
        if launch_requested:
            if mode != "cdp":
                raise ToolError(
                    "invalid_argument",
                    "启动应用冷启动需要 mode=\"cdp\"",
                    hint='mode="cdp"',
                )
            if cdp_url is not None:
                raise ToolError(
                    "invalid_argument",
                    "cdp_url 与 launch_executable 不能同时使用",
                    hint="附加已有目标用 cdp_url；冷启动用 launch_executable",
                )
            if not launch_exe:
                raise ToolError(
                    "invalid_argument",
                    "launch_executable 不能为空",
                    hint="传入 Electron/Chromium 可执行文件路径",
                )
            if launch_args is not None and (
                not isinstance(launch_args, list)
                or not all(isinstance(item, str) for item in launch_args)
            ):
                raise ToolError("invalid_argument", "launch_args 必须是字符串数组")
            if launch_cwd is not None and not isinstance(launch_cwd, str):
                raise ToolError("invalid_argument", "launch_cwd 必须是字符串")
            if launch_env is not None and (
                not isinstance(launch_env, dict)
                or not all(
                    isinstance(key, str) and isinstance(value, str)
                    for key, value in launch_env.items()
                )
            ):
                raise ToolError("invalid_argument", "launch_env 必须是字符串键值对")
            if launch_trace_path is not None and not isinstance(launch_trace_path, str):
                raise ToolError("invalid_argument", "launch_trace_path 必须是字符串")
            if isinstance(launch_trace_duration_s, bool) or not isinstance(
                launch_trace_duration_s, int
            ) or not 0 <= launch_trace_duration_s <= 60:
                raise ToolError(
                    "invalid_argument", "launch_trace_duration_s 必须是 0..60 的整数"
                )
        if cdp_url is not None:
            if mode != "cdp":
                raise ToolError(
                    "invalid_argument",
                    "附加已有 CDP 目标需要 mode=\"cdp\"",
                    hint='mode="cdp"',
                )
            endpoint = parse_cdp_url(cdp_url)
            cdp_url_value: str | None = endpoint.raw
            url_filter = normalize_target_filter(
                target_url_contains, "target_url_contains"
            )
            title_filter = normalize_target_filter(
                target_title_contains, "target_title_contains"
            )
        elif launch_requested:
            cdp_url_value = None
            url_filter = normalize_target_filter(
                target_url_contains, "target_url_contains"
            )
            title_filter = normalize_target_filter(
                target_title_contains, "target_title_contains"
            )
        else:
            if target_url_contains is not None or target_title_contains is not None:
                raise ToolError(
                    "invalid_argument",
                    "target_url_contains / target_title_contains 需与 cdp_url 一起使用",
                )
            cdp_url_value = None
            url_filter = None
            title_filter = None
        if mode not in VALID_MODES:
            raise ToolError(
                "invalid_mode",
                f"未知模式：{mode}",
                hint="可用模式：standard / uc / cdp",
            )
        auto_dialog = (auto_dialog or "off").strip().lower()
        if auto_dialog not in ("off", "accept", "dismiss"):
            raise ToolError(
                "invalid_argument",
                f"未知 auto_dialog：{auto_dialog}",
                hint="off / accept / dismiss",
            )
        if not AGENT_RE.match(agent or ""):
            raise ToolError("invalid_argument", "无效的 agent 名")
        if self._closed:
            raise ToolError("server_closed", "服务已关闭")
        headless = self.settings.headless if headless is None else bool(headless)

        with self._lock:
            existing = self._sessions.get(name)
        if existing is not None:
            if launch_exe is not None:
                raise ToolError(
                    "invalid_argument",
                    f"会话 {name} 已存在；冷启动需要新会话名",
                    hint="换一个 session 名，或先 session_close 现有会话",
                )
            return self._reuse_existing(
                existing, name, profile, profile_name, agent, cdp_url_value
            )

        if cdp_url_value is not None:
            actor: SessionActor | None = None
            with self._lock:
                existing = self._sessions.get(name)
                if existing is not None:
                    return self._reuse_existing(
                        existing, name, profile, profile_name, agent, cdp_url_value
                    )
                actor = SessionActor(
                    name,
                    mode,
                    headless,
                    self.settings,
                    owner=agent,
                    auto_escalate=auto_escalate,
                    profile=profile_name,
                    auto_dialog=auto_dialog,
                    cdp_url=cdp_url_value,
                    target_url_contains=url_filter,
                    target_title_contains=title_filter,
                )
                self._sessions[name] = actor
                actor._resume_hook = lambda: self._ensure_active(name, actor)

            try:
                actor.start()
            except Exception as exc:
                with self._lock:
                    self._sessions.pop(name, None)
                actor.close()
                if isinstance(exc, ToolError):
                    raise
                raise ToolError(
                    "cdp_attach_failed",
                    f"会话 {name} 附加 CDP 目标失败：{type(exc).__name__}: {exc}",
                ) from exc

            info = actor.info(agent)
            info["reused"] = False
            return info

        if launch_exe is not None:
            if not self._pool.acquire(timeout=30):
                raise ToolError(
                    "resource_busy",
                    f"浏览器并发已达上限（{self.settings.pool_size}）",
                    hint="关闭空闲会话后重试",
                )
            permit_owned = True
            started = False
            try:
                with self._lock:
                    existing = self._sessions.get(name)
                    if existing is not None:
                        self._pool.release()
                        permit_owned = False
                        raise ToolError(
                            "invalid_argument",
                            f"会话 {name} 已存在；冷启动需要新会话名",
                            hint="换一个 session 名，或先 session_close 现有会话",
                        )
                    actor = SessionActor(
                        name,
                        mode,
                        headless,
                        self.settings,
                        owner=agent,
                        auto_escalate=auto_escalate,
                        profile=profile_name,
                        auto_dialog=auto_dialog,
                        target_url_contains=url_filter,
                        target_title_contains=title_filter,
                        launch_executable=launch_exe,
                        launch_args=list(launch_args or []),
                        launch_cwd=(launch_cwd or "").strip() or None,
                        launch_env=dict(launch_env or {}),
                        launch_trace_path=launch_trace_path,
                        launch_trace_duration_s=int(launch_trace_duration_s or 0),
                    )
                    self._sessions[name] = actor
                    self._permit_held[name] = True
                    actor._resume_hook = lambda: self._ensure_active(name, actor)

                try:
                    actor.start()
                except Exception as exc:
                    with self._lock:
                        self._sessions.pop(name, None)
                        self._permit_held.pop(name, None)
                    actor.close()
                    if isinstance(exc, ToolError):
                        raise
                    raise ToolError(
                        "cdp_launch_failed",
                        f"会话 {name} 冷启动失败：{type(exc).__name__}: {exc}",
                    ) from exc

                started = True
                info = actor.info(agent)
                info["reused"] = False
                return info
            finally:
                if not started and permit_owned:
                    self._pool.release()

        if not self._pool.acquire(timeout=30):
            raise ToolError(
                "resource_busy",
                f"浏览器并发已达上限（{self.settings.pool_size}）",
                hint="关闭空闲会话后重试",
            )
        permit_owned = True

        actor: SessionActor | None = None
        started = False
        try:
            with self._lock:
                existing = self._sessions.get(name)
                if existing is not None:
                    self._pool.release()
                    permit_owned = False
                    return self._reuse_existing(
                        existing, name, profile, profile_name, agent, cdp_url_value
                    )
                owner_session = self._profile_owners.get(profile_name)
                if owner_session is not None and owner_session != name:
                    raise ToolError(
                        "profile_busy",
                        f"profile {profile_name} 已被会话 {owner_session} 占用",
                        hint="同一 profile 不能被两个会话同时使用",
                        details={
                            "profile": profile_name,
                            "session": owner_session,
                        },
                    )
                claim_profile_owner(self.settings, profile_name, agent)
                actor = SessionActor(
                    name,
                    mode,
                    headless,
                    self.settings,
                    owner=agent,
                    auto_escalate=auto_escalate,
                    profile=profile_name,
                    auto_dialog=auto_dialog,
                )
                self._sessions[name] = actor
                self._permit_held[name] = True
                self._profile_owners[profile_name] = name
                actor._resume_hook = lambda: self._ensure_active(name, actor)

            try:
                actor.start()
            except Exception as exc:
                with self._lock:
                    self._sessions.pop(name, None)
                    self._permit_held.pop(name, None)
                    if self._profile_owners.get(actor.profile_name) == name:
                        self._profile_owners.pop(actor.profile_name, None)
                actor.close()
                if isinstance(exc, ToolError):
                    raise
                raise ToolError(
                    "browser_launch_failed",
                    f"会话 {name} 启动失败：{type(exc).__name__}: {exc}",
                ) from exc

            started = True
            info = actor.info(agent)
            info["reused"] = False
            return info
        finally:
            if not started and permit_owned:
                self._pool.release()

    def _reuse_existing(
        self,
        existing: SessionActor,
        name: str,
        profile: str | None,
        profile_name: str,
        agent: str,
        cdp_url_value: str | None,
    ) -> dict[str, Any]:
        if cdp_url_value is not None:
            if not existing.cdp_url:
                raise ToolError(
                    "invalid_argument",
                    f"会话 {name} 不是附加会话，不能以 cdp_url 复用",
                    hint="换一个会话名，或先关闭现有会话",
                )
            if existing.cdp_url != cdp_url_value:
                raise ToolError(
                    "invalid_argument",
                    f"会话 {name} 已附加到其他 CDP 目标：{existing.cdp_url}",
                    details={"cdp_url": existing.cdp_url},
                )
        if (
            not existing.cdp_url
            and profile is not None
            and profile_name != existing.profile_name
        ):
            raise ToolError(
                "invalid_argument",
                f"会话 {name} 已使用 profile {existing.profile_name}",
            )
        existing.require_access(agent, "write")
        self._ensure_active(name, existing)
        info = existing.info(agent)
        info["reused"] = True
        return info

    def _ensure_active(self, name: str, actor: SessionActor) -> None:
        if not actor.suspended:
            return
        lock = self._actor_lock(name)
        with lock:
            if not actor.suspended:
                return
            if not self._pool.acquire(timeout=30):
                raise ToolError(
                    "resource_busy",
                    f"浏览器并发已达上限（{self.settings.pool_size}）",
                    hint="关闭空闲会话后重试",
                )
            try:
                actor.resume()
            except Exception:
                self._pool.release()
                raise
            with self._lock:
                self._permit_held[name] = True

    def get(self, name: str, agent: str = "local", access: str = "read") -> SessionActor:
        with self._lock:
            actor = self._sessions.get(name)
        if actor is None:
            raise ToolError(
                "session_not_found",
                f"会话不存在：{name}",
                hint="先调用 session_open，或 session_list 查看现有会话",
            )
        actor.require_access(agent, access)
        self._ensure_active(name, actor)
        return actor

    def peek(self, name: str) -> SessionActor | None:
        with self._lock:
            return self._sessions.get(name)

    def list(self, agent: str = "local") -> list[dict[str, Any]]:
        with self._lock:
            actors = list(self._sessions.values())
        return [
            actor.info(agent)
            for actor in sorted(actors, key=lambda item: item.name)
            if actor.can_read(agent)
        ]

    def close(self, name: str, agent: str = "local") -> dict[str, Any]:
        with self._lock:
            actor = self._sessions.pop(name, None)
            held = self._permit_held.pop(name, False)
        if actor is None:
            raise ToolError(
                "session_not_found",
                f"会话不存在：{name}",
                hint="session_list 可查看现有会话",
            )
        if agent != actor.owner:
            # 放回会话，避免误删；只有 owner 可以关闭
            with self._lock:
                self._sessions[name] = actor
                self._permit_held[name] = held
            raise ToolError(
                "forbidden",
                f"只有 owner 可以关闭会话 {name}",
                details={"owner": actor.owner},
            )
        info = actor.info(agent)
        with self._actor_lock(name):
            actor.close()
        if held:
            self._pool.release()
        with self._lock:
            if self._profile_owners.get(actor.profile_name) == name:
                self._profile_owners.pop(actor.profile_name, None)
        info["closed"] = True
        return info

    def share(
        self,
        name: str,
        requester: str,
        agent: str,
        mode: str = "read",
        ttl: float | None = None,
    ) -> dict[str, Any]:
        actor = self.peek(name)
        if actor is None:
            raise ToolError(
                "session_not_found",
                f"会话不存在：{name}",
                hint="session_list 可查看现有会话",
            )
        if requester != actor.owner:
            raise ToolError(
                "forbidden",
                f"只有 owner 可以共享会话 {name}",
                details={"owner": actor.owner},
            )
        result = actor.share(agent, mode, ttl)
        return {"session": name, **result}

    def _idle_loop(self) -> None:
        timeout = self.settings.idle_timeout
        interval = self.settings.idle_check_interval
        interval = max(0.2, min(interval, max(0.5, timeout / 4)))
        while not self._stop.wait(interval):
            try:
                self._sweep_idle()
            except Exception:
                log.warning("空闲回收扫描失败", exc_info=True)

    def _sweep_idle(self) -> None:
        if self._closed:
            return
        now = time.monotonic()
        with self._lock:
            candidates = [
                actor
                for actor in self._sessions.values()
                if not actor.closed
                and not actor.suspended
                and now - actor.last_used >= self.settings.idle_timeout
            ]
        for actor in candidates:
            with self._actor_lock(actor.name):
                if (
                    actor.closed
                    or actor.suspended
                    or time.monotonic() - actor.last_used < self.settings.idle_timeout
                ):
                    continue
                try:
                    suspended = actor.suspend(
                        if_idle_for=self.settings.idle_timeout
                    )
                except Exception:
                    log.warning("空闲挂起会话 %s 失败", actor.name, exc_info=True)
                    continue
                if not suspended:
                    continue
                with self._lock:
                    if self._permit_held.get(actor.name):
                        self._permit_held[actor.name] = False
                        self._pool.release()

    def close_all(self) -> None:
        self._closed = True
        self._stop.set()
        with self._lock:
            actors = list(self._sessions.values())
            self._sessions.clear()
            self._permit_held.clear()
            self._profile_owners.clear()
        for actor in actors:
            try:
                actor.close()
            except Exception:
                log.warning("关闭会话 %s 失败", actor.name, exc_info=True)
