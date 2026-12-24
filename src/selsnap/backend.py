from __future__ import annotations

import base64
import json
import os
import re
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .actions import (
    CDP_KEY_DEFS,
    DOC_STATE_JS,
    MODIFIER_MASK,
    render_clear_ref_js,
    render_focus_ref_js,
    render_probe_js,
    render_scroll_by_js,
    render_scroll_ref_js,
    render_select_options_js,
    render_set_select_js,
    render_settle_js,
)
from .config import MODE_ORDER
from .errors import ToolError
from .logs import LogCollector, remote_text
from .performance import (
    COLLECTOR_JS,
    MAX_RECORDINGS,
    build_recording,
    normalize_cdp_metrics,
)
from .snapshot import (
    count_interactive_nodes,
    render_snapshot,
    snapshot_js,
    validate_snapshot_mode,
)

CHALLENGE_JS = r"""
(() => {
  const body = document.body;
  const selectors = [
    "#challenge-form", ".cf-chl", ".cf-turnstile", "#cf-challenge-running",
    "iframe[src*='challenges.cloudflare.com']",
    "script[src*='challenge-platform']",
    "[id*='cf-challenge']", "[class*='cf-challenge']"
  ];
  const signals = [];
  for (const selector of selectors) {
    try { if (document.querySelector(selector)) signals.push(selector); } catch (error) {}
  }
  return {
    title: document.title || "",
    url: location.href,
    text: (body ? body.innerText : "").slice(0, 4000),
    signals: signals,
    ready: document.readyState
  };
})()
"""

POINT_JS = r"""
(() => {
  const X = __X_JSON__;
  const Y = __Y_JSON__;
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  if (X < 0 || Y < 0 || X >= vw || Y >= vh) {
    return {in_viewport: false, x: X, y: Y, viewport_width: vw, viewport_height: vh};
  }
  const el = document.elementFromPoint(X, Y);
  if (!el) return {in_viewport: true, found: false, x: X, y: Y};
  return {
    in_viewport: true,
    found: true,
    x: X,
    y: Y,
    tag: el.tagName.toLowerCase(),
    ref: el.getAttribute("data-mcp-ref") || null,
    text: (el.innerText || "").slice(0, 80)
  };
})()
"""

REF_RECTS_JS = r"""
(() => {
  const REFS = __REFS_JSON__;
  const root = document.documentElement;
  const out = [];
  for (const ref of REFS) {
    const el = document.querySelector('[data-mcp-ref="' + ref + '"]');
    if (!el) continue;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    if (rect.width <= 0 || rect.height <= 0) continue;
    if (style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse") continue;
    out.push({ref: ref, x: rect.x, y: rect.y, width: rect.width, height: rect.height});
  }
  const body = document.body;
  return {
    refs: out,
    doc_id: root ? (root.getAttribute("data-mcp-doc") || null) : null,
    scroll_x: window.scrollX || 0,
    scroll_y: window.scrollY || 0,
    inner_width: window.innerWidth || 0,
    inner_height: window.innerHeight || 0,
    scroll_width: Math.max(root ? root.scrollWidth : 0, body ? body.scrollWidth : 0),
    scroll_height: Math.max(root ? root.scrollHeight : 0, body ? body.scrollHeight : 0),
    device_pixel_ratio: window.devicePixelRatio || 1
  };
})()
"""

PAGE_STATE_JS = r"""
(() => {
  const root = document.documentElement;
  const body = document.body;
  const resources = (() => {
    try { return performance.getEntriesByType("resource").length; } catch (error) { return 0; }
  })();
  return {
    ready: document.readyState,
    url: location.href,
    doc_id: root ? (root.getAttribute("data-mcp-doc") || null) : null,
    node_count: body ? body.querySelectorAll("*").length : 0,
    text_len: body ? (body.innerText || "").trim().length : 0,
    meaningful_count: body ? body.querySelectorAll(
      'a[href],button,input,textarea,select,[role],h1,h2,h3,h4,h5,h6,img,canvas,iframe,summary,details,[contenteditable="true"]'
    ).length : 0,
    resource_count: resources
  };
})()
"""

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "checking your browser",
    "checking if the site connection is secure",
    "verify you are human",
    "verify you are a human",
    "cf-chl",
    "challenge-platform",
    "请完成安全验证",
    "人机验证",
)

CHALLENGE_URL_MARKERS = ("__cf_chl", "/cdn-cgi/", "challenge")


def score_challenge(data: dict[str, Any], mode: str) -> dict[str, Any]:
    title = str(data.get("title") or "")
    url = str(data.get("url") or "")
    text = str(data.get("text") or "")
    haystack = f"{title}\n{text}".lower()
    matched: list[str] = []
    for marker in CHALLENGE_MARKERS:
        if marker in haystack:
            matched.append(marker)
    lowered_url = url.lower()
    for marker in CHALLENGE_URL_MARKERS:
        if marker in lowered_url:
            matched.append(f"url:{marker}")
    matched.extend(str(item) for item in (data.get("signals") or []))
    index = MODE_ORDER.index(mode) if mode in MODE_ORDER else -1
    suggested = MODE_ORDER[index + 1] if 0 <= index < len(MODE_ORDER) - 1 else None
    return {
        "detected": bool(matched),
        "title": title,
        "url": url,
        "signals": matched[:12],
        "suggested_mode": suggested,
    }


SELENIUM_KEYS: dict[str, Any] = {}


def _selenium_keys() -> dict[str, Any]:
    global SELENIUM_KEYS
    if not SELENIUM_KEYS:
        from selenium.webdriver.common.keys import Keys

        SELENIUM_KEYS = {
            "Enter": Keys.ENTER,
            "Tab": Keys.TAB,
            "Escape": Keys.ESCAPE,
            "Backspace": Keys.BACKSPACE,
            "Delete": Keys.DELETE,
            "Space": Keys.SPACE,
            "ArrowUp": Keys.ARROW_UP,
            "ArrowDown": Keys.ARROW_DOWN,
            "ArrowLeft": Keys.ARROW_LEFT,
            "ArrowRight": Keys.ARROW_RIGHT,
            "Home": Keys.HOME,
            "End": Keys.END,
            "PageUp": Keys.PAGE_UP,
            "PageDown": Keys.PAGE_DOWN,
            "Control": Keys.CONTROL,
            "Shift": Keys.SHIFT,
            "Alt": Keys.ALT,
            "Meta": Keys.META,
            **{f"F{index}": getattr(Keys, f"F{index}") for index in range(1, 13)},
        }
    return SELENIUM_KEYS


def decode_response_body(body: Any, base64_encoded: bool = False) -> str:
    text = "" if body is None else str(body)
    if not base64_encoded:
        return text
    try:
        raw = base64.b64decode(text)
    except Exception:
        return text
    try:
        return raw.decode("utf-8", "replace")
    except Exception:
        return text


CLICK_JS = r"""
(() => {
  const REF = __REF_JSON__;
  const BUTTON = __BUTTON_JSON__;
  const COUNT = __COUNT_JSON__;
  const el = Array.prototype.find.call(
    document.querySelectorAll("[data-mcp-ref]"),
    (node) => node.getAttribute("data-mcp-ref") === REF
  );
  if (!el) return {clicked: false, reason: "not_found"};
  try {
    const rect = el.getBoundingClientRect();
    const vw = window.innerWidth || 0;
    const vh = window.innerHeight || 0;
    if (rect.width <= 0 || rect.height <= 0) {
      return {clicked: false, reason: "not_visible"};
    }
    if (rect.top < 0 || rect.left < 0 || rect.bottom > vh || rect.right > vw) {
      el.scrollIntoView({block: "center", inline: "center"});
    }
  } catch (error) {
    try { el.scrollIntoView({block: "center", inline: "center"}); } catch (err) {}
  }
  if (el.disabled) return {clicked: false, reason: "disabled"};
  try { el.focus({preventScroll: true}); } catch (error) {}
  const fire = (type, detail, buttons) => {
    const event = new MouseEvent(type, {
      bubbles: true,
      cancelable: true,
      view: window,
      button: BUTTON === "right" ? 2 : 0,
      buttons: buttons,
      detail: detail
    });
    return el.dispatchEvent(event);
  };
  try {
    if (BUTTON === "right") {
      fire("mousedown", 1, 2);
      fire("mouseup", 1, 0);
      fire("contextmenu", 1, 2);
      return {clicked: true, reason: null};
    }
    if (COUNT >= 2) {
      fire("mousedown", 1, 1);
      fire("mouseup", 1, 0);
      fire("click", 1, 0);
      fire("mousedown", 2, 1);
      fire("mouseup", 2, 0);
      fire("click", 2, 0);
      fire("dblclick", 2, 0);
      return {clicked: true, reason: null};
    }
    try {
      el.click();
      return {clicked: true, reason: null};
    } catch (error) {
      fire("mousedown", 1, 1);
      fire("mouseup", 1, 0);
      fire("click", 1, 0);
      return {clicked: true, reason: null};
    }
  } catch (error) {
    return {clicked: false, reason: String((error && error.message) || error)};
  }
})()
"""

FORM_HELPERS_JS = r"""
  const mcpVisible = (node) => {
    if (!node) return false;
    try {
      const style = window.getComputedStyle(node);
      if (!style || style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse") return false;
    } catch (error) {}
    try {
      const rect = node.getBoundingClientRect();
      if (rect.width <= 0 && rect.height <= 0) return false;
    } catch (error) {}
    return true;
  };
  const mcpText = (node) => {
    if (!node) return "";
    const raw = node.innerText != null ? node.innerText : node.textContent;
    return String(raw || "").replace(/\s+/g, " ").trim();
  };
  const mcpLabel = (el) => {
    try {
      const aria = el.getAttribute("aria-label");
      if (aria && aria.trim()) return aria.trim().slice(0, 120);
      const ids = (el.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean);
      if (ids.length) {
        const parts = [];
        for (const id of ids) {
          const node = document.getElementById(id);
          if (node) {
            const text = mcpText(node);
            if (text) parts.push(text);
          }
        }
        if (parts.length) return parts.join(" ").slice(0, 120);
      }
      const placeholder = el.getAttribute("placeholder");
      if (placeholder && placeholder.trim()) return placeholder.trim().slice(0, 120);
      const labels = el.labels;
      if (labels && labels.length) {
        const text = mcpText(labels[0]);
        if (text) return text.slice(0, 120);
      }
      const closest = el.closest ? el.closest("label") : null;
      if (closest) {
        const text = mcpText(closest);
        if (text) return text.slice(0, 120);
      }
    } catch (error) {}
    return "";
  };
  const mcpError = (el) => {
    const texts = [];
    const push = (node) => {
      if (!node || node === el || !mcpVisible(node)) return;
      const text = mcpText(node);
      if (text && texts.indexOf(text) === -1) texts.push(text);
    };
    try {
      const ids = (el.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
      for (const id of ids) push(document.getElementById(id));
    } catch (error) {}
    let scope = null;
    try { scope = el.closest("form"); } catch (error) {}
    if (!scope) scope = document;
    const selectors = ['[role="alert"]', '[aria-invalid="true"]', ".error", ".invalid-feedback", ".form-error"];
    for (const selector of selectors) {
      try {
        const nodes = scope.querySelectorAll(selector);
        for (const node of nodes) push(node);
      } catch (error) {}
    }
    return texts.join(" | ").slice(0, 240);
  };
"""

FILL_JS = r"""
(() => {
  __FORM_HELPERS__
  const REF = __REF_JSON__;
  const VALUE = __VALUE_JSON__;
  const CLEAR = __CLEAR_JSON__;
  const root = document.documentElement;
  const docId = root ? (root.getAttribute("data-mcp-doc") || null) : null;
  const el = Array.prototype.find.call(
    document.querySelectorAll("[data-mcp-ref]"),
    (node) => node.getAttribute("data-mcp-ref") === REF
  );
  if (!el) return {found: false, editable: false, reason: "not_found", doc_id: docId};
  const tag = (el.tagName || "").toLowerCase();
  const isInput = el instanceof HTMLInputElement;
  const isTextarea = el instanceof HTMLTextAreaElement;
  const editable = isInput || isTextarea || el.isContentEditable === true;
  const type = String(
    el.getAttribute("type") ||
    (isTextarea ? "textarea" : (tag === "select" ? "select" : (el.isContentEditable === true ? "contenteditable" : tag)))
  ).toLowerCase();
  if (!editable) {
    return {found: true, editable: false, reason: "not_editable", tag: tag, type: type, doc_id: docId};
  }
  try { el.focus(); } catch (error) {}
  const raw = VALUE == null ? "" : String(VALUE);
  let expected = raw;
  try {
    if (isInput || isTextarea) {
      const proto = isInput ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
      const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
      const setter = descriptor && descriptor.set;
      const current = String(el.value == null ? "" : el.value);
      expected = CLEAR === false ? current + raw : raw;
      if (setter) setter.call(el, expected); else el.value = expected;
      el.dispatchEvent(new Event("input", {bubbles: true}));
      el.dispatchEvent(new Event("change", {bubbles: true}));
    } else {
      const current = String(el.textContent == null ? "" : el.textContent);
      expected = CLEAR === false ? current + raw : raw;
      el.textContent = expected;
      el.dispatchEvent(new Event("input", {bubbles: true}));
    }
  } catch (error) {
    return {
      found: true,
      editable: true,
      reason: String((error && error.message) || error),
      tag: tag,
      type: type,
      doc_id: docId
    };
  }
  const current = isInput || isTextarea
    ? String(el.value == null ? "" : el.value)
    : String(el.textContent == null ? "" : el.textContent);
  return {
    found: true,
    editable: true,
    reason: null,
    tag: tag,
    type: type,
    value: current,
    verified: current === expected,
    validation_message: el.validationMessage ? String(el.validationMessage).slice(0, 240) : "",
    form_error: mcpError(el),
    doc_id: docId
  };
})()
"""

FORM_STATE_JS = r"""
(() => {
  __FORM_HELPERS__
  const root = document.documentElement;
  const fields = [];
  const errors = [];
  const nodes = document.querySelectorAll('input,select,textarea,[contenteditable]:not([contenteditable="false"])');
  for (const el of nodes) {
    if (fields.length >= 100) break;
    const tag = (el.tagName || "").toLowerCase();
    const type = String(
      el.getAttribute("type") ||
      (tag === "textarea" ? "textarea" : (tag === "select" ? "select" : (el.isContentEditable === true ? "contenteditable" : tag)))
    ).toLowerCase();
    if (tag === "input" && (type === "hidden" || type === "file")) continue;
    if (!mcpVisible(el)) continue;
    const ref = el.getAttribute("data-mcp-ref");
    const label = mcpLabel(el);
    const error = mcpError(el);
    let value = "";
    let checked = null;
    if (el instanceof HTMLInputElement) {
      checked = !!el.checked;
      if (type === "password") value = "•••";
      else if (type === "checkbox" || type === "radio") value = el.checked ? String(el.value || "on") : "";
      else value = String(el.value == null ? "" : el.value);
    } else if (el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) {
      value = String(el.value == null ? "" : el.value);
    } else {
      value = mcpText(el);
    }
    let valid = true;
    let validationMessage = "";
    try {
      if (typeof el.checkValidity === "function") {
        valid = !!el.checkValidity();
        validationMessage = String(el.validationMessage || "");
      }
    } catch (error) {}
    const field = {
      ref: ref,
      tag: tag,
      type: type,
      name: String(el.getAttribute("name") || ""),
      label: label,
      value: value.slice(0, 200),
      checked: checked,
      disabled: !!el.disabled || el.getAttribute("aria-disabled") === "true",
      required: !!el.required || el.getAttribute("aria-required") === "true",
      valid: valid,
      validation_message: validationMessage.slice(0, 240),
      aria_invalid: el.getAttribute("aria-invalid") === "true",
      error: error
    };
    fields.push(field);
    if (error) errors.push({ref: ref, name: field.name, label: label, error: error});
  }
  return {
    doc_id: root ? (root.getAttribute("data-mcp-doc") || null) : null,
    url: location.href,
    count: fields.length,
    fields: fields,
    errors: errors
  };
})()
"""


class BrowserBackend:
    def __init__(
        self,
        mode: str,
        browser_path: str,
        headless: bool,
        page_load_timeout: float = 30.0,
        profile_dir: str = "",
        download_dir: str = "",
        capture_logs: bool = True,
        restore_session: bool = True,
        auto_dialog: str = "off",
    ) -> None:
        self.mode = mode
        self.browser_path = browser_path
        self.headless = headless
        self.page_load_timeout = page_load_timeout
        self.profile_dir = profile_dir
        self.download_dir = download_dir
        self._downloads_enabled = False
        self.capture_logs = bool(capture_logs)
        self.restore_session = bool(restore_session)
        self.auto_dialog = str(auto_dialog or "off")
        self.logs = LogCollector() if self.capture_logs else None
        self.browser_version = ""
        self._driver = None
        self._cdp = None
        self._dialog_open = False
        self._dialog_info: dict[str, Any] | None = None
        self._logs_unavailable = False
        self._cdp_tasks: set[Any] = set()
        self._perf_recordings: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._perf_seq = 0

    def open(self) -> str:
        if self.browser_path and not Path(self.browser_path).exists():
            raise ToolError(
                "browser_launch_failed",
                f"浏览器路径不存在：{self.browser_path}",
                hint="检查 --browser 配置，或安装 Chrome for Testing",
            )
        if self.profile_dir:
            try:
                Path(self.profile_dir).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ToolError(
                    "browser_launch_failed",
                    f"无法创建会话 profile 目录：{self.profile_dir}",
                    details={"error": str(exc)},
                ) from exc
        try:
            proxy = os.environ.get("SELSNAP_PROXY", "").strip()
            if self.mode == "cdp":
                from seleniumbase import sb_cdp

                kwargs: dict[str, Any] = {"headless": self.headless}
                if self.browser_path:
                    kwargs["browser_executable_path"] = self.browser_path
                if self.profile_dir:
                    kwargs["user_data_dir"] = self.profile_dir
                browser_args: list[str] = []
                if self.restore_session:
                    browser_args.append("--restore-last-session")
                if proxy:
                    browser_args.append(f"--proxy-server={proxy}")
                if browser_args:
                    kwargs["browser_args"] = browser_args
                self._cdp = sb_cdp.Chrome(**kwargs)
                self._install_cdp_dialog_handlers()
                if self.capture_logs:
                    self._install_cdp_log_handlers()
                self._configure_downloads()
                self.browser_version = self._cdp_version()
            else:
                from seleniumbase import Driver

                kwargs = {"browser": "chrome", "headless": self.headless}
                if self.browser_path:
                    kwargs["binary_location"] = self.browser_path
                if self.profile_dir:
                    kwargs["user_data_dir"] = self.profile_dir
                chromium_args: list[str] = []
                if self.restore_session:
                    chromium_args.append("--restore-last-session")
                if proxy:
                    chromium_args.append(f"--proxy-server={proxy}")
                if chromium_args:
                    kwargs["chromium_arg"] = ",".join(chromium_args)
                if self.capture_logs:
                    kwargs["log_cdp_events"] = True
                if self.mode == "uc":
                    kwargs["uc"] = True
                self._driver = Driver(**kwargs)
                self._close_extra_windows()
                self._configure_downloads()
                if self.page_load_timeout:
                    try:
                        self._driver.set_page_load_timeout(self.page_load_timeout)
                        self._driver.set_script_timeout(
                            max(10.0, self.page_load_timeout)
                        )
                    except Exception:
                        pass
                self.browser_version = str(
                    self._driver.capabilities.get("browserVersion") or ""
                )
        except ToolError:
            raise
        except Exception as exc:
            self.quit()
            raise ToolError(
                "browser_launch_failed",
                f"启动浏览器失败：{type(exc).__name__}: {exc}",
                hint="检查浏览器路径、driver 版本与 headless 配置",
            ) from exc
        return self.browser_version

    def _configure_downloads(self) -> None:
        if not self.download_dir:
            return
        try:
            Path(self.download_dir).mkdir(parents=True, exist_ok=True)
        except OSError:
            self._downloads_enabled = False
            return
        try:
            if self._cdp is not None:
                from mycdp import browser as cdp_browser

                self._cdp.loop.run_until_complete(
                    self._cdp.page.send(
                        cdp_browser.set_download_behavior(
                            behavior="allow",
                            download_path=self.download_dir,
                            events_enabled=True,
                        )
                    )
                )
            else:
                try:
                    self._driver.execute_cdp_cmd(
                        "Browser.setDownloadBehavior",
                        {
                            "behavior": "allow",
                            "downloadPath": self.download_dir,
                            "eventsEnabled": True,
                        },
                    )
                except Exception:
                    self._driver.execute_cdp_cmd(
                        "Page.setDownloadBehavior",
                        {"behavior": "allow", "downloadPath": self.download_dir},
                    )
            self._downloads_enabled = True
        except Exception:
            self._downloads_enabled = False

    def list_downloads(self) -> list[dict[str, Any]]:
        if not self.download_dir:
            return []
        directory = Path(self.download_dir)
        if not directory.exists():
            return []
        files: list[dict[str, Any]] = []
        for path in directory.iterdir():
            if not path.is_file():
                continue
            if path.name.endswith(".crdownload") or path.name.endswith(".tmp"):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            files.append(
                {
                    "name": path.name,
                    "path": str(path.resolve()),
                    "bytes": stat.st_size,
                    "mtime": stat.st_mtime,
                }
            )
        return sorted(files, key=lambda item: item["mtime"])

    def wait_for_new_downloads(
        self, baseline: set[tuple[str, int, float]], timeout: float
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        latest: list[dict[str, Any]] = []
        while True:
            latest = [
                item
                for item in self.list_downloads()
                if (item["path"], item["bytes"], item["mtime"]) not in baseline
            ]
            if latest:
                return latest
            if time.monotonic() >= deadline:
                partial = []
                directory = Path(self.download_dir) if self.download_dir else None
                if directory and directory.exists():
                    partial = [
                        str(path.resolve())
                        for path in directory.iterdir()
                        if path.is_file() and path.name.endswith(".crdownload")
                    ]
                raise ToolError(
                    "download_timeout",
                    f"等待下载完成超时（{timeout}s）",
                    hint="确认点击触发了下载，或提高 timeout",
                    details={"partial": partial, "download_dir": self.download_dir},
                )
            time.sleep(0.2)

    def download_baseline(self) -> set[tuple[str, int, float]]:
        return {
            (item["path"], item["bytes"], item["mtime"])
            for item in self.list_downloads()
        }

    def upload_files(self, ref: str, paths: list[str]) -> None:
        def upload() -> None:
            if self._cdp is not None:
                element = self._cdp.select(self._ref_selector(ref), timeout=2)
                element.send_file(*paths)
            else:
                element = self._find_element(ref)
                element.send_keys("\n".join(paths))

        self._run_native(ref, upload)

    def _close_extra_windows(self) -> None:
        # --restore-last-session 会恢复上次标签页；只保留当前页，避免多 tab 干扰
        if self._driver is None:
            return
        try:
            handles = list(self._driver.window_handles)
            if len(handles) <= 1:
                return
            current = self._driver.current_window_handle
            for handle in handles:
                if handle == current:
                    continue
                try:
                    self._driver.switch_to.window(handle)
                    self._driver.close()
                except Exception:
                    pass
            self._driver.switch_to.window(current)
        except Exception:
            pass

    def _install_cdp_dialog_handlers(self) -> None:
        from mycdp import page as cdp_page

        def on_open(event) -> None:
            dtype = getattr(event.type_, "value", None) or str(event.type_)
            self._dialog_open = True
            self._dialog_info = {
                "type": dtype,
                "message": event.message,
                "default_prompt": event.default_prompt,
                "url": event.url,
            }

        def on_closed(event) -> None:
            self._dialog_open = False
            self._dialog_info = None

        self._cdp.add_handler(cdp_page.JavascriptDialogOpening, on_open)
        self._cdp.add_handler(cdp_page.JavascriptDialogClosed, on_closed)

    def _install_cdp_log_handlers(self) -> None:
        from mycdp import log as cdp_log
        from mycdp import network as cdp_network
        from mycdp import runtime as cdp_runtime

        def on_console(event) -> None:
            text = " ".join(remote_text(arg) for arg in (event.args or []))
            self.logs.add_console(event.type_, text, event.timestamp)

        def on_exception(event) -> None:
            details = event.exception_details
            exc = getattr(details, "exception", None)
            detail_text = remote_text(exc) if exc else str(details.text)
            text = f"{details.text}: {detail_text}" if detail_text else details.text
            self.logs.add_console("error", text, event.timestamp)

        def on_log(event) -> None:
            entry = event.entry
            self.logs.add_console(
                entry.level, entry.text, entry.timestamp, source=entry.source
            )

        def on_request(event) -> None:
            self.logs.on_request(
                str(event.request_id),
                getattr(event.request, "method", ""),
                getattr(event.request, "url", ""),
                getattr(event.type_, "value", event.type_),
                event.wall_time,
                event.timestamp,
            )

        def on_response(event) -> None:
            response = event.response
            self.logs.on_response(
                str(event.request_id),
                getattr(response, "status", None),
                getattr(response, "mime_type", None),
                event.timestamp,
                getattr(response, "headers", None),
            )

        def on_finished(event) -> None:
            request_id = str(event.request_id)
            timestamp = event.timestamp
            status = self.logs.response_status(request_id)
            if status is not None and status >= 400:
                async def fetch_body() -> None:
                    try:
                        body, base64_encoded = await self._cdp.page.send(
                            cdp_network.get_response_body(
                                cdp_network.RequestId(request_id)
                            )
                        )
                        self.logs.on_body(
                            request_id,
                            decode_response_body(body, bool(base64_encoded)),
                        )
                    except Exception:
                        pass
                    finally:
                        self.logs.on_finished(request_id, timestamp)

                coro = fetch_body()
                try:
                    loop = self._cdp.loop
                    if loop.is_running():
                        task = loop.create_task(coro)
                        self._cdp_tasks.add(task)
                        task.add_done_callback(self._cdp_tasks.discard)
                    else:
                        loop.run_until_complete(coro)
                    return
                except Exception:
                    try:
                        coro.close()
                    except Exception:
                        pass
            self.logs.on_finished(request_id, timestamp)

        def on_failed(event) -> None:
            self.logs.on_failed(
                str(event.request_id),
                event.error_text,
                event.timestamp,
                bool(event.canceled),
            )

        self._cdp.add_handler(cdp_runtime.ConsoleAPICalled, on_console)
        self._cdp.add_handler(cdp_runtime.ExceptionThrown, on_exception)
        self._cdp.add_handler(cdp_log.EntryAdded, on_log)
        self._cdp.add_handler(cdp_network.RequestWillBeSent, on_request)
        self._cdp.add_handler(cdp_network.ResponseReceived, on_response)
        self._cdp.add_handler(cdp_network.LoadingFinished, on_finished)
        self._cdp.add_handler(cdp_network.LoadingFailed, on_failed)
        try:
            self._cdp.loop.run_until_complete(
                self._cdp.page.send(cdp_runtime.enable())
            )
            self._cdp.loop.run_until_complete(
                self._cdp.page.send(cdp_network.enable())
            )
            self._cdp.loop.run_until_complete(
                self._cdp.page.send(cdp_log.enable())
            )
        except Exception:
            self._logs_unavailable = True

    def _cdp_version(self) -> str:
        try:
            ua = self._cdp.get_user_agent()
        except Exception:
            ua = ""
        match = re.search(r"(?:Chrome|Edg)/([0-9.]+)", ua or "")
        return match.group(1) if match else (ua or "")

    def navigate(self, url: str) -> dict[str, Any]:
        try:
            if self._cdp is not None:
                self._cdp.goto(url)
            else:
                self._driver.get(url)
        except Exception as exc:
            name = type(exc).__name__
            if "Timeout" in name:
                try:
                    self.wait_document_ready(2.0)
                except Exception:
                    pass
                return {
                    "partial": True,
                    "timed_out": True,
                    "reason": "page_load",
                    "message": f"页面加载超时（{self.page_load_timeout}s）：{url}",
                }
            raise ToolError(
                "navigation_failed",
                f"导航失败：{name}: {exc}",
                hint="检查 URL、网络与浏览器状态",
            ) from exc
        return {
            "partial": False,
            "timed_out": False,
            "reason": None,
            "message": None,
        }

    def reload(self) -> None:
        try:
            if self._cdp is not None:
                self._cdp.reload()
            else:
                self._driver.refresh()
        except Exception as exc:
            raise ToolError(
                "navigation_failed",
                f"刷新失败：{type(exc).__name__}: {exc}",
                hint="检查浏览器状态",
            ) from exc

    def go_back(self) -> None:
        try:
            if self._cdp is not None:
                self._cdp.go_back()
            else:
                self._driver.back()
        except Exception as exc:
            raise ToolError(
                "navigation_failed",
                f"后退失败：{type(exc).__name__}: {exc}",
                hint="确认浏览器有历史记录",
            ) from exc

    def go_forward(self) -> None:
        try:
            if self._cdp is not None:
                self._cdp.go_forward()
            else:
                self._driver.forward()
        except Exception as exc:
            raise ToolError(
                "navigation_failed",
                f"前进失败：{type(exc).__name__}: {exc}",
                hint="确认浏览器有前进历史",
            ) from exc

    def set_viewport(self, width: int, height: int) -> dict[str, Any]:
        try:
            if self._cdp is not None:
                self._cdp.set_window_rect(0, 0, int(width), int(height))
            else:
                self._driver.set_window_size(int(width), int(height))
            data = self.execute_script(
                "(() => ({width: window.innerWidth, height: window.innerHeight,"
                " device_pixel_ratio: window.devicePixelRatio || 1}))()"
            )
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                "viewport_failed",
                f"设置视口失败：{type(exc).__name__}: {exc}",
            ) from exc
        if not isinstance(data, dict):
            data = {}
        return {
            "requested": {"width": int(width), "height": int(height)},
            "viewport": {
                "width": data.get("width"),
                "height": data.get("height"),
                "device_pixel_ratio": data.get("device_pixel_ratio"),
            },
        }

    def tab_list(self) -> list[dict[str, Any]]:
        if self._cdp is not None:
            tabs = list(self._cdp.get_tabs())
            active = self._cdp.get_active_tab()
            result = []
            for index, tab in enumerate(tabs):
                target = getattr(tab, "target", None)
                result.append(
                    {
                        "index": index,
                        "url": getattr(target, "url", "") or "",
                        "title": getattr(target, "title", "") or "",
                        "active": tab is active,
                    }
                )
            return result
        handles = list(self._driver.window_handles)
        if not handles:
            return []
        current = self._driver.current_window_handle
        result = []
        for index, handle in enumerate(handles):
            try:
                if handle != self._driver.current_window_handle:
                    self._driver.switch_to.window(handle)
                url = self._driver.current_url
            except Exception:
                url = ""
            try:
                title = self._driver.title
            except Exception:
                title = ""
            result.append(
                {
                    "index": index,
                    "url": url,
                    "title": title,
                    "active": handle == current,
                }
            )
        try:
            self._driver.switch_to.window(current)
        except Exception:
            pass
        return result

    def tab_new(self, url: str | None = None, window: bool = False) -> None:
        try:
            if self._cdp is not None:
                self._cdp.open_new_tab(url or "about:blank")
            else:
                self._driver.switch_to.new_window("window" if window else "tab")
                if url:
                    self._driver.get(url)
        except Exception as exc:
            raise ToolError(
                "tab_failed", f"新建标签页失败：{type(exc).__name__}: {exc}"
            ) from exc

    def tab_switch(self, index: int) -> None:
        try:
            if self._cdp is not None:
                self._cdp.switch_to_tab(int(index))
            else:
                handles = list(self._driver.window_handles)
                if index < 0 or index >= len(handles):
                    raise ToolError(
                        "invalid_argument", f"标签页索引越界：{index}"
                    )
                self._driver.switch_to.window(handles[index])
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                "tab_failed", f"切换标签页失败：{type(exc).__name__}: {exc}"
            ) from exc

    def tab_close(self, index: int | None = None) -> None:
        try:
            if self._cdp is not None:
                tabs = list(self._cdp.get_tabs())
                if not tabs:
                    return
                if index is not None:
                    self._cdp.switch_to_tab(int(index))
                self._cdp.close_active_tab()
                remaining = list(self._cdp.get_tabs())
                if remaining:
                    self._cdp.switch_to_newest_tab()
            else:
                handles = list(self._driver.window_handles)
                if not handles:
                    return
                if index is not None:
                    if index < 0 or index >= len(handles):
                        raise ToolError(
                            "invalid_argument", f"标签页索引越界：{index}"
                        )
                    self._driver.switch_to.window(handles[index])
                self._driver.close()
                remaining = list(self._driver.window_handles)
                if remaining:
                    self._driver.switch_to.window(remaining[-1])
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                "tab_failed", f"关闭标签页失败：{type(exc).__name__}: {exc}"
            ) from exc

    def get_all_cookies(self) -> list[dict[str, Any]]:
        if self._cdp is not None:
            from mycdp import network as cdp_network

            cookies = self._cdp.loop.run_until_complete(
                self._cdp.page.send(cdp_network.get_all_cookies())
            )
            return [cookie.to_json() for cookie in cookies]
        try:
            data = self._driver.execute_cdp_cmd("Network.getAllCookies", {})
        except Exception:
            return list(self._driver.get_cookies())
        if isinstance(data, dict):
            return list(data.get("cookies") or [])
        return []

    def set_all_cookies(self, cookies: list[dict[str, Any]]) -> None:
        if self._cdp is not None:
            from mycdp import network as cdp_network

            params = []
            for cookie in cookies:
                same_site = cookie.get("sameSite")
                if same_site:
                    try:
                        same_site = cdp_network.CookieSameSite(str(same_site))
                    except ValueError:
                        same_site = None
                params.append(
                    cdp_network.CookieParam(
                        name=str(cookie["name"]),
                        value=str(cookie["value"]),
                        url=cookie.get("url"),
                        domain=cookie.get("domain"),
                        path=cookie.get("path"),
                        secure=cookie.get("secure"),
                        http_only=cookie.get("httpOnly"),
                        same_site=same_site,
                        expires=cookie.get("expires"),
                    )
                )
            self._cdp.loop.run_until_complete(
                self._cdp.page.send(cdp_network.set_cookies(params))
            )
            return
        payload = []
        allowed = (
            "name",
            "value",
            "url",
            "domain",
            "path",
            "secure",
            "httpOnly",
            "sameSite",
            "expires",
            "priority",
            "sourceScheme",
            "sourcePort",
        )
        for cookie in cookies:
            payload.append({key: cookie[key] for key in allowed if key in cookie})
        self._driver.execute_cdp_cmd("Network.setCookies", {"cookies": payload})

    def clear_all_cookies(self) -> None:
        if self._cdp is not None:
            from mycdp import network as cdp_network

            self._cdp.loop.run_until_complete(
                self._cdp.page.send(cdp_network.clear_browser_cookies())
            )
            return
        self._driver.execute_cdp_cmd("Network.clearBrowserCookies", {})

    def print_pdf(
        self,
        path: str,
        landscape: bool = False,
        print_background: bool = True,
        paper_width: float = 8.27,
        paper_height: float = 11.69,
        margin: float = 0.4,
    ) -> bytes:
        params = {
            "landscape": bool(landscape),
            "printBackground": bool(print_background),
            "paperWidth": float(paper_width),
            "paperHeight": float(paper_height),
            "marginTop": float(margin),
            "marginBottom": float(margin),
            "marginLeft": float(margin),
            "marginRight": float(margin),
            "preferCSSPageSize": False,
        }
        try:
            if self._cdp is not None:
                from mycdp import page as cdp_page

                result = self._cdp.loop.run_until_complete(
                    self._cdp.page.send(
                        cdp_page.print_to_pdf(
                            landscape=params["landscape"],
                            print_background=params["printBackground"],
                            paper_width=params["paperWidth"],
                            paper_height=params["paperHeight"],
                            margin_top=params["marginTop"],
                            margin_bottom=params["marginBottom"],
                            margin_left=params["marginLeft"],
                            margin_right=params["marginRight"],
                            prefer_css_page_size=False,
                        )
                    )
                )
                data = result[0] if isinstance(result, tuple) else result
            else:
                result = self._driver.execute_cdp_cmd("Page.printToPDF", params)
                data = result.get("data", "")
            payload = base64.b64decode(data)
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            return payload
        except Exception as exc:
            raise ToolError(
                "pdf_failed",
                f"生成 PDF 失败：{type(exc).__name__}: {exc}",
                hint="确认页面可打印且浏览器仍在运行",
            ) from exc

    def execute_script(self, expression: str) -> Any:
        # CDP 的 execute_script 按表达式求值；WebDriver 需要显式 return。
        # 注意不能用 "return\n..."，换行会触发自动分号插入导致返回 None。
        if self._cdp is not None:
            return self._cdp.execute_script(expression)
        return self._driver.execute_script("return (" + expression.strip() + ")")

    def execute_async_script(self, expression: str, timeout: float | None = None) -> Any:
        if self._cdp is not None:
            coro = self._cdp.page.evaluate(expression.strip(), await_promise=True)
            if timeout:
                import asyncio

                coro = asyncio.wait_for(coro, timeout=float(timeout) + 1.0)
            return self._cdp.loop.run_until_complete(coro)
        wrapper = (
            "const cb = arguments[arguments.length - 1];\n"
            "Promise.resolve(" + expression.strip() + ").then(\n"
            "  (value) => cb(value),\n"
            "  (error) => cb({__error__: String((error && error.message) || error)})\n"
            ");"
        )
        if timeout:
            try:
                self._driver.set_script_timeout(float(timeout) + 1.0)
            except Exception:
                pass
        try:
            return self._driver.execute_async_script(wrapper)
        finally:
            if timeout:
                try:
                    self._driver.set_script_timeout(
                        max(10.0, self.page_load_timeout)
                    )
                except Exception:
                    pass

    @property
    def current_url(self) -> str:
        if self._cdp is not None:
            return self._cdp.get_current_url()
        return self._driver.current_url

    @property
    def title(self) -> str:
        if self._cdp is not None:
            return self._cdp.get_title()
        return self._driver.title

    def doc_id(self) -> str | None:
        return self.execute_script(
            "(() => { const el = document.documentElement;"
            " return el ? (el.getAttribute('data-mcp-doc') || null) : null; })()"
        )

    def wait_document_ready(self, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        state: dict[str, Any] = {}
        while True:
            try:
                data = self.execute_script(DOC_STATE_JS)
                if isinstance(data, dict):
                    state = data
            except Exception:
                pass
            if state.get("ready") == "complete":
                return state
            if time.monotonic() >= deadline:
                return state
            time.sleep(0.1)

    def wait_until(
        self,
        wait_until: str = "render",
        timeout: float = 5.0,
        min_nodes: int = 0,
    ) -> dict[str, Any]:
        mode = (wait_until or "render").strip().lower()
        if mode not in ("none", "load", "domcontentloaded", "networkidle", "render"):
            raise ToolError(
                "invalid_argument",
                f"未知的 wait_until：{wait_until}",
                hint="load / domcontentloaded / networkidle / render / none",
            )
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError) as exc:
            raise ToolError("invalid_argument", "settle_timeout 必须是数字") from exc
        timeout_value = max(0.1, min(timeout_value, 120.0))
        try:
            min_nodes_value = max(0, int(min_nodes))
        except (TypeError, ValueError) as exc:
            raise ToolError("invalid_argument", "min_nodes 必须是非负整数") from exc
        if mode == "none":
            return {
                "wait_until": mode,
                "skipped": True,
                "elapsed_ms": 0.0,
                "timed_out": False,
            }

        started = time.monotonic()
        deadline = started + timeout_value
        ready_target = "interactive" if mode == "domcontentloaded" else "complete"
        ready_ok = False
        timed_out = False
        state: dict[str, Any] = {}
        while time.monotonic() < deadline:
            try:
                data = self.execute_script(PAGE_STATE_JS)
            except Exception:
                data = {}
            if isinstance(data, dict):
                state = data
            ready = str(state.get("ready") or "")
            if ready_target == "interactive":
                if ready in ("interactive", "complete"):
                    ready_ok = True
                    break
            elif ready == "complete":
                ready_ok = True
                break
            time.sleep(0.1)
        if not ready_ok:
            timed_out = True

        settle_info: dict[str, Any] | None = None
        if mode in ("networkidle", "render"):
            remaining = deadline - time.monotonic()
            if remaining > 0.05:
                settle_info = self.settle(remaining)

        if mode == "render" and min_nodes_value > 0:
            node_ok = False
            while time.monotonic() < deadline:
                try:
                    data = self.execute_script(PAGE_STATE_JS)
                except Exception:
                    data = {}
                if isinstance(data, dict):
                    state = data
                if int(state.get("node_count") or 0) >= min_nodes_value:
                    node_ok = True
                    break
                time.sleep(0.1)
            if not node_ok:
                timed_out = True
            remaining = deadline - time.monotonic()
            if node_ok and remaining > 0.2 and settle_info is not None:
                settle_info = self.settle(min(2.0, remaining))

        if mode == "render":
            content_ok = (
                int(state.get("meaningful_count") or 0) > 0
                or int(state.get("text_len") or 0) > 0
            )
            if not content_ok:
                # 空壳/首屏未渲染：给延迟脚本最多 1.5s 的渲染宽限
                grace_deadline = min(deadline, time.monotonic() + 1.5)
                while time.monotonic() < grace_deadline:
                    try:
                        data = self.execute_script(PAGE_STATE_JS)
                    except Exception:
                        data = {}
                    if isinstance(data, dict):
                        state = data
                    if (
                        int(state.get("meaningful_count") or 0) > 0
                        or int(state.get("text_len") or 0) > 0
                    ):
                        content_ok = True
                        break
                    time.sleep(0.1)
                if content_ok:
                    remaining = deadline - time.monotonic()
                    if remaining > 0.2:
                        settle_info = self.settle(min(2.0, remaining))
                else:
                    timed_out = True

        if settle_info is not None and settle_info.get("reason") == "timeout":
            timed_out = True
        try:
            data = self.execute_script(PAGE_STATE_JS)
            if isinstance(data, dict):
                state = data
        except Exception:
            pass
        return {
            "wait_until": mode,
            "min_nodes": min_nodes_value,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
            "ready_state": state.get("ready"),
            "node_count": int(state.get("node_count") or 0),
            "text_len": int(state.get("text_len") or 0),
            "meaningful_count": int(state.get("meaningful_count") or 0),
            "resource_count": int(state.get("resource_count") or 0),
            "settle": settle_info,
            "timed_out": timed_out,
        }

    def _perf_register_new_document(self, js_source: str) -> str | None:
        try:
            if self._cdp is not None:
                from mycdp import page as cdp_page

                identifier = self._cdp.loop.run_until_complete(
                    self._cdp.page.send(
                        cdp_page.add_script_to_evaluate_on_new_document(source=js_source)
                    )
                )
                return str(identifier) if identifier else None
            if self._driver is not None:
                result = self._driver.execute_cdp_cmd(
                    "Page.addScriptToEvaluateOnNewDocument", {"source": js_source}
                )
                if isinstance(result, dict) and result.get("identifier"):
                    return str(result["identifier"])
        except Exception:
            return None
        return None

    def _perf_remove_new_document(self, identifier: str | None) -> None:
        if not identifier:
            return
        try:
            if self._cdp is not None:
                from mycdp import page as cdp_page

                ident: Any = identifier
                try:
                    ident = cdp_page.ScriptIdentifier(identifier)
                except Exception:
                    pass
                self._cdp.loop.run_until_complete(
                    self._cdp.page.send(
                        cdp_page.remove_script_to_evaluate_on_new_document(ident)
                    )
                )
            elif self._driver is not None:
                self._driver.execute_cdp_cmd(
                    "Page.removeScriptToEvaluateOnNewDocument",
                    {"identifier": identifier},
                )
        except Exception:
            pass

    def _perf_collector_installed(self) -> bool:
        try:
            return bool(
                self.execute_script(
                    "(() => !!(window.__selsnapPerf && typeof window.__selsnapPerf.dump === 'function'))()"
                )
            )
        except Exception:
            return False

    def _perf_dump_collector(self) -> Any:
        try:
            return self.execute_script(
                "(() => (window.__selsnapPerf && typeof window.__selsnapPerf.dump === 'function') "
                "? window.__selsnapPerf.dump() : null)()"
            )
        except Exception as exc:
            raise ToolError(
                "performance_failed",
                f"读取性能采集结果失败：{type(exc).__name__}: {str(exc)[:200]}",
                hint="页面可能已跳转或关闭；稍后重试",
            ) from exc

    def _perf_cdp_metrics(self) -> dict[str, Any]:
        raw: dict[str, Any] = {}
        try:
            if self._cdp is not None:
                from mycdp import performance as cdp_performance

                self._cdp.loop.run_until_complete(
                    self._cdp.page.send(cdp_performance.enable())
                )
                result = self._cdp.loop.run_until_complete(
                    self._cdp.page.send(cdp_performance.get_metrics())
                )
                metrics = getattr(result, "metrics", result)
                for item in metrics or []:
                    name = getattr(item, "name", None)
                    value = getattr(item, "value", None)
                    if name is None and isinstance(item, dict):
                        name = item.get("name")
                        value = item.get("value")
                    if name is not None:
                        raw[str(name)] = value
            elif self._driver is not None:
                self._driver.execute_cdp_cmd("Performance.enable", {})
                data = self._driver.execute_cdp_cmd("Performance.getMetrics", {})
                if isinstance(data, dict):
                    for item in data.get("metrics") or []:
                        if isinstance(item, dict) and item.get("name") is not None:
                            raw[str(item["name"])] = item.get("value")
        except Exception:
            return {}
        return normalize_cdp_metrics(raw)

    def performance_record(
        self,
        mode: str = "reload",
        duration_ms: float = 1000.0,
        wait_until: str = "load",
    ) -> dict[str, Any]:
        mode_value = (mode or "reload").strip().lower()
        if mode_value not in ("reload", "collect"):
            raise ToolError(
                "invalid_argument",
                f"未知的性能采集模式：{mode}",
                hint="reload（刷新并录制）或 collect（当前页面观察）",
            )
        try:
            duration = float(duration_ms)
        except (TypeError, ValueError) as exc:
            raise ToolError("invalid_argument", "duration_ms 必须是数字") from exc
        if duration < 100 or duration > 30000:
            raise ToolError("invalid_argument", "duration_ms 必须在 100..30000 之间")
        wait_value = (wait_until or "load").strip().lower()
        if wait_value not in ("load", "domcontentloaded", "networkidle", "render", "none"):
            raise ToolError(
                "invalid_argument",
                f"未知的 wait_until：{wait_until}",
                hint="load / domcontentloaded / networkidle / render / none",
            )
        if self.has_dialog():
            raise ToolError(
                "dialog_open",
                "页面上有未处理的对话框，无法录制性能",
                hint="先用 dialog 工具 accept/dismiss 处理对话框",
            )

        raw_caps: dict[str, Any] = {
            "early_injection": False,
            "wait_timed_out": False,
            "cdp_metrics": False,
        }
        diagnostics: list[str] = []
        script_id: str | None = None
        try:
            if mode_value == "reload":
                script_id = self._perf_register_new_document(COLLECTOR_JS)
                self.reload()
                wait = self.wait_until(
                    wait_value,
                    timeout=min(float(self.page_load_timeout or 30.0), 30.0),
                    min_nodes=0,
                )
                if wait.get("timed_out"):
                    raw_caps["wait_timed_out"] = True
                    diagnostics.append("wait_until_timeout")
                installed = self._perf_collector_installed()
                if script_id is not None and installed:
                    raw_caps["early_injection"] = True
                if not installed:
                    self.execute_script(COLLECTOR_JS)
                    diagnostics.append("collector_injected_after_load")
            else:
                self.execute_script(COLLECTOR_JS)
            time.sleep(duration / 1000.0)
            raw = self._perf_dump_collector()
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                "performance_failed",
                f"性能采集失败：{type(exc).__name__}: {str(exc)[:200]}",
                hint="确认页面已加载且浏览器仍可操作",
            ) from exc
        finally:
            if script_id is not None:
                self._perf_remove_new_document(script_id)
        if not isinstance(raw, dict):
            raise ToolError(
                "performance_failed",
                "采集器未返回有效结果",
                hint='页面可能已跳转或采集脚本被阻止；可重试 performance_record(mode="collect")',
            )
        metrics = self._perf_cdp_metrics()
        raw_caps["cdp_metrics"] = bool(metrics)
        if not metrics:
            diagnostics.append("cdp_metrics_unavailable")
        raw["metrics"] = metrics
        raw_caps_js = raw.get("capabilities") if isinstance(raw.get("capabilities"), dict) else {}
        raw["capabilities"] = {**raw_caps_js, **raw_caps}
        raw_diag = raw.get("diagnostics") if isinstance(raw.get("diagnostics"), list) else []
        raw["diagnostics"] = list(raw_diag) + diagnostics
        self._perf_seq += 1
        recording_id = f"r{self._perf_seq}"
        rec = build_recording(
            raw,
            mode=mode_value,
            recording_id=recording_id,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        self._perf_recordings[recording_id] = rec
        while len(self._perf_recordings) > MAX_RECORDINGS:
            self._perf_recordings.popitem(last=False)
        return rec

    def performance_get(self, recording_id: str | None = None) -> dict[str, Any]:
        if not self._perf_recordings:
            raise ToolError(
                "recording_not_found",
                "当前会话尚无性能录制",
                hint='先调用 performance_record(session, mode="reload" 或 "collect")',
            )
        if recording_id is None:
            return list(self._perf_recordings.values())[-1]
        key = str(recording_id).strip()
        rec = self._perf_recordings.get(key)
        if rec is None:
            raise ToolError(
                "recording_not_found",
                f"找不到 recording：{recording_id}",
                hint=f"仅保留最近 {MAX_RECORDINGS} 个 recording；请重新调用 performance_record",
                details={
                    "recording_id": key,
                    "available": list(self._perf_recordings.keys()),
                },
            )
        return rec

    def snapshot(
        self,
        max_nodes: int,
        max_chars: int,
        ref_base: int = 0,
        mode: str | None = "auto",
        prefer: str | None = None,
    ) -> dict[str, Any]:
        requested = validate_snapshot_mode(mode)
        attempts = ("semantic", "dom") if requested == "auto" else (requested,)
        last_error: Exception | None = None
        semantic_result: dict[str, Any] | None = None
        for index, current in enumerate(attempts):
            expression = snapshot_js(
                max_nodes, ref_base, mode=current, prefer=prefer
            )
            try:
                data = self.execute_script(expression)
            except Exception as exc:
                last_error = exc
                if current == "semantic" and requested == "auto":
                    continue
                if semantic_result is not None:
                    return semantic_result
                raise ToolError(
                    "snapshot_failed",
                    f"页面快照失败：{type(exc).__name__}: {exc}",
                    hint="页面可能已跳转或关闭；先调用 page_info 检查状态",
                ) from exc
            if not isinstance(data, dict):
                last_error = ValueError("snapshot script returned non-object")
                if current == "semantic" and requested == "auto":
                    continue
                if semantic_result is not None:
                    return semantic_result
                raise ToolError(
                    "snapshot_failed",
                    "快照脚本返回了非对象结果",
                    details={"type": type(data).__name__},
                )
            text, render_stats = render_snapshot(data, max_chars=max_chars)
            stats = dict(data.get("stats") or {})
            stats.update(render_stats)
            stats.setdefault("mode", current)
            stats["requested_mode"] = requested
            tree = data.get("tree")
            if "interactive_count" not in stats and tree is not None:
                stats["interactive_count"] = count_interactive_nodes(tree)
            included = int(stats.get("included_nodes") or 0)
            interactive_count = int(stats.get("interactive_count") or 0)
            result = {
                "doc_id": data.get("doc_id"),
                "url": data.get("url") or self.current_url,
                "title": data.get("title") or self.title,
                "mode": current,
                "requested_mode": requested,
                "interactive_count": interactive_count,
                "snapshot": text,
                "stats": stats,
                "tree": tree,
            }
            if current == "semantic":
                semantic_result = result
                if requested == "auto" and (included <= 0 or interactive_count <= 0):
                    continue
                return result
            if semantic_result is not None:
                semantic_included = int(
                    (semantic_result.get("stats") or {}).get("included_nodes") or 0
                )
                if (
                    semantic_included > 0
                    and interactive_count
                    <= int(semantic_result.get("interactive_count") or 0)
                ):
                    return semantic_result
            return result
        if semantic_result is not None:
            return semantic_result
        raise ToolError(
            "snapshot_failed",
            f"页面快照失败：{last_error or 'no snapshot backend'}",
            hint="页面可能已跳转或关闭；先调用 page_info 检查状态",
        )

    def _ref_selector(self, ref: str) -> str:
        return f'[data-mcp-ref="{ref}"]'

    def _find_element(self, ref: str):
        from selenium.webdriver.common.by import By

        return self._driver.find_element(By.CSS_SELECTOR, self._ref_selector(ref))

    def probe_ref(self, ref: str) -> dict[str, Any]:
        try:
            data = self.execute_script(render_probe_js(ref))
        except Exception as exc:
            raise ToolError(
                "stale_ref",
                "无法读取元素状态，页面可能正在导航",
                hint="等待页面加载后重新调用 snapshot",
                details={"ref": ref, "cause": type(exc).__name__},
            ) from exc
        if not isinstance(data, dict):
            raise ToolError(
                "stale_ref",
                "元素探测返回了非对象结果",
                hint="重新调用 snapshot 获取最新 ref",
                details={"ref": ref},
            )
        return data

    def scroll_ref_into_view(self, ref: str) -> dict[str, Any]:
        try:
            data = self.execute_script(render_scroll_ref_js(ref))
        except Exception as exc:
            raise ToolError(
                "stale_ref",
                "无法滚动到元素，页面可能正在导航",
                hint="等待页面加载后重新调用 snapshot",
                details={"ref": ref, "cause": type(exc).__name__},
            ) from exc
        return data if isinstance(data, dict) else {"found": False}

    def focus_ref(self, ref: str) -> dict[str, Any]:
        data = self.execute_script(render_focus_ref_js(ref))
        return data if isinstance(data, dict) else {"found": False}

    def select_options(self, ref: str) -> dict[str, Any]:
        try:
            data = self.execute_script(render_select_options_js(ref))
        except Exception as exc:
            raise ToolError(
                "stale_ref",
                "无法读取下拉框选项，页面可能正在导航",
                hint="重新调用 snapshot 获取最新 ref",
                details={"ref": ref, "cause": type(exc).__name__},
            ) from exc
        return data if isinstance(data, dict) else {"found": False}

    def click_ref(
        self, ref: str, button: str = "left", count: int = 1
    ) -> dict[str, Any] | None:
        try:
            if self._cdp is not None:
                if button == "left" and count == 1:
                    self._run_native(
                        ref, lambda: self._cdp.click(self._ref_selector(ref), timeout=2)
                    )
                    return None

                def cdp_click() -> None:
                    rect = self.probe_ref(ref).get("rect") or {}
                    x = float(rect.get("x", 0)) + float(rect.get("width", 0)) / 2
                    y = float(rect.get("y", 0)) + float(rect.get("height", 0)) / 2
                    counts = (1, 2) if button == "left" and count == 2 else (1,)
                    self._cdp_dispatch_mouse(x, y, button=button, counts=counts)

                self._run_native(ref, cdp_click)
                return None

            def click() -> None:
                from selenium.webdriver.common.action_chains import ActionChains

                element = self._find_element(ref)
                if button == "left" and count == 1:
                    element.click()
                elif button == "left" and count == 2:
                    ActionChains(self._driver).double_click(element).perform()
                else:
                    ActionChains(self._driver).context_click(element).perform()

            self._run_native(ref, click)
            return None
        except ToolError as exc:
            if exc.code not in ("not_actionable", "action_failed"):
                raise
            original = exc
        fallback = self._js_click(ref, button, count)
        if fallback.get("clicked"):
            return {"via": "js"}
        raise original

    def _js_click(self, ref: str, button: str, count: int) -> dict[str, Any]:
        expression = (
            CLICK_JS.replace("__REF_JSON__", json.dumps(ref))
            .replace("__BUTTON_JSON__", json.dumps("right" if button == "right" else "left"))
            .replace("__COUNT_JSON__", "2" if count == 2 else "1")
        )
        try:
            data = self.execute_script(expression)
        except Exception:
            return {"clicked": False, "reason": "script_error"}
        return data if isinstance(data, dict) else {"clicked": False, "reason": "invalid_result"}

    def type_ref(
        self, ref: str, text: str, clear: bool = True, submit: bool = False
    ) -> None:
        if self._cdp is not None:
            def cdp_type() -> None:
                element = self._cdp.select(self._ref_selector(ref), timeout=2)
                if clear:
                    tag = str(getattr(element, "tag_name", "") or "").lower()
                    if tag in ("input", "textarea"):
                        try:
                            element.clear_input()
                        except Exception:
                            pass
                    else:
                        self.execute_script(render_clear_ref_js(ref))
                element.send_keys(text)
                if submit:
                    element.send_keys("\n")

            self._run_native(ref, cdp_type)
            return

        def type_text() -> None:
            from selenium.webdriver.common.keys import Keys

            element = self._find_element(ref)
            if clear:
                if element.tag_name.lower() in ("input", "textarea"):
                    element.clear()
                else:
                    self.execute_script(render_clear_ref_js(ref))
            element.send_keys(text)
            if submit:
                element.send_keys(Keys.ENTER)

        self._run_native(ref, type_text)

    def fill_ref(
        self,
        ref: str,
        value: str,
        clear: bool = True,
        verify: bool = True,
    ) -> dict[str, Any]:
        expression = (
            FILL_JS.replace("__FORM_HELPERS__", FORM_HELPERS_JS)
            .replace("__REF_JSON__", json.dumps(ref))
            .replace("__VALUE_JSON__", json.dumps(str(value)))
            .replace("__CLEAR_JSON__", "true" if clear else "false")
        )
        try:
            data = self.execute_script(expression)
        except Exception as exc:
            raise ToolError(
                "action_failed",
                f"填充输入框失败：{type(exc).__name__}: {exc}",
                hint="确认页面仍可操作后重新调用 snapshot",
                details={"ref": ref},
            ) from exc
        if not isinstance(data, dict):
            data = {}
        raw_value = str(data.get("value") or "")
        field_type = str(data.get("type") or "")
        verified = data.get("verified")
        if verified is None:
            verified = raw_value == str(value)
        return {
            "found": bool(data.get("found")),
            "editable": bool(data.get("editable")),
            "tag": str(data.get("tag") or ""),
            "type": field_type,
            "value": "•••" if field_type == "password" else raw_value[:200],
            "value_len": len(raw_value),
            "verified": bool(verified),
            "validation_message": str(data.get("validation_message") or ""),
            "form_error": str(data.get("form_error") or ""),
            "doc_id": data.get("doc_id"),
        }

    def form_state(self) -> dict[str, Any]:
        expression = FORM_STATE_JS.replace("__FORM_HELPERS__", FORM_HELPERS_JS)
        try:
            data = self.execute_script(expression)
        except Exception as exc:
            raise ToolError(
                "action_failed",
                f"读取表单状态失败：{type(exc).__name__}: {exc}",
                hint="确认页面已完成加载后重试",
            ) from exc
        if not isinstance(data, dict):
            raise ToolError("action_failed", "表单状态返回了非对象结果")
        return data

    def select_option(self, ref: str, index: int) -> dict[str, Any]:
        if self._cdp is not None:
            result: dict[str, Any] = {}

            def cdp_select() -> None:
                data = self.execute_script(render_set_select_js(ref, index))
                result.update(data if isinstance(data, dict) else {})

            self._run_native(ref, cdp_select)
            if not result.get("changed"):
                raise ToolError(
                    "action_failed",
                    f"选择选项失败：{result.get('reason') or 'unknown'}",
                    hint="重新调用 snapshot 检查下拉框状态",
                    details={"ref": ref, "index": index},
                )
            return result

        def native_select() -> None:
            from selenium.webdriver.support.ui import Select

            Select(self._find_element(ref)).select_by_index(index)

        self._run_native(ref, native_select)
        return {"changed": True}

    def hover_ref(self, ref: str) -> None:
        if self._cdp is not None:
            def cdp_hover() -> None:
                element = self._cdp.select(self._ref_selector(ref), timeout=2)
                element.mouse_move()

            self._run_native(ref, cdp_hover)
            return

        def hover() -> None:
            from selenium.webdriver.common.action_chains import ActionChains

            element = self._find_element(ref)
            ActionChains(self._driver).move_to_element(element).perform()

        self._run_native(ref, hover)

    def scroll_by(self, dy: int) -> dict[str, Any]:
        data = self.execute_script(render_scroll_by_js(dy))
        return data if isinstance(data, dict) else {}

    def press_keys(self, parsed: dict[str, Any], ref: str | None = None) -> None:
        if ref is not None:
            data = self.focus_ref(ref)
            if not data.get("found"):
                raise ToolError(
                    "stale_ref",
                    "元素已不存在，无法聚焦",
                    hint="重新调用 snapshot 获取最新 ref",
                    details={"ref": ref},
                )
        if self._cdp is not None:
            self._run_native(ref or "active", lambda: self._cdp_dispatch_keys(parsed))
            return

        def native_press() -> None:
            args: list[Any] = []
            keys = _selenium_keys()
            for modifier in parsed.get("modifiers") or []:
                args.append(keys[modifier])
            main = parsed.get("main") or {}
            if "char" in main:
                args.append(main["char"])
            else:
                name = main.get("name")
                args.append(keys.get(name, name))
            target = self._driver.switch_to.active_element
            target.send_keys(*args)

        self._run_native(ref or "active", native_press)

    def _cdp_dispatch_mouse(
        self, x: float, y: float, button: str = "left", counts: tuple[int, ...] = (1,)
    ) -> None:
        from mycdp import input_ as cdp_input

        mouse_button = cdp_input.MouseButton(button)
        buttons = {"left": 1, "right": 2, "middle": 4}[button]

        async def run() -> None:
            for count in counts:
                await self._cdp.page.send(
                    cdp_input.dispatch_mouse_event(
                        "mouseMoved", x=x, y=y, button=mouse_button, buttons=buttons
                    )
                )
                await self._cdp.page.send(
                    cdp_input.dispatch_mouse_event(
                        "mousePressed",
                        x=x,
                        y=y,
                        button=mouse_button,
                        buttons=buttons,
                        click_count=count,
                    )
                )
                await self._cdp.page.send(
                    cdp_input.dispatch_mouse_event(
                        "mouseReleased",
                        x=x,
                        y=y,
                        button=mouse_button,
                        buttons=buttons,
                        click_count=count,
                    )
                )

        self._cdp.loop.run_until_complete(run())

    def point_info(self, x: float, y: float) -> dict[str, Any]:
        expression = POINT_JS.replace("__X_JSON__", json.dumps(x)).replace(
            "__Y_JSON__", json.dumps(y)
        )
        data = self.execute_script(expression)
        return data if isinstance(data, dict) else {"in_viewport": False}

    def click_at(
        self, x: float, y: float, button: str = "left", count: int = 1
    ) -> None:
        counts = (1, 2) if count == 2 else (1,)
        if self._cdp is not None:
            self._run_native(
                "active", lambda: self._cdp_dispatch_mouse(x, y, button=button, counts=counts)
            )
            return

        def wd_click() -> None:
            buttons = {"left": 1, "right": 2, "middle": 4}[button]
            for click_count in counts:
                self._driver.execute_cdp_cmd(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseMoved",
                        "x": x,
                        "y": y,
                        "button": "none",
                        "buttons": 0,
                    },
                )
                self._driver.execute_cdp_cmd(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mousePressed",
                        "x": x,
                        "y": y,
                        "button": button,
                        "buttons": buttons,
                        "clickCount": click_count,
                    },
                )
                self._driver.execute_cdp_cmd(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseReleased",
                        "x": x,
                        "y": y,
                        "button": button,
                        "buttons": buttons,
                        "clickCount": click_count,
                    },
                )

        self._run_native("active", wd_click)

    def detect_challenge(self) -> dict[str, Any]:
        try:
            data = self.execute_script(CHALLENGE_JS)
        except Exception as exc:
            return {
                "detected": False,
                "error": f"{type(exc).__name__}: {str(exc)[:160]}",
            }
        if not isinstance(data, dict):
            return {"detected": False}
        return score_challenge(data, self.mode)

    def screenshot_png(self, full_page: bool = False) -> bytes:
        try:
            if self._cdp is not None:
                from mycdp import page as cdp_page

                data = self._cdp.loop.run_until_complete(
                    self._cdp.page.send(
                        cdp_page.capture_screenshot(
                            format_="png",
                            from_surface=True,
                            capture_beyond_viewport=bool(full_page),
                        )
                    )
                )
                return base64.b64decode(data)
            if full_page:
                result = self._driver.execute_cdp_cmd(
                    "Page.captureScreenshot",
                    {
                        "format": "png",
                        "fromSurface": True,
                        "captureBeyondViewport": True,
                    },
                )
                return base64.b64decode(result.get("data", ""))
            return self._driver.get_screenshot_as_png()
        except Exception as exc:
            raise ToolError(
                "screenshot_failed",
                f"截图失败：{type(exc).__name__}: {exc}",
                hint="确认浏览器仍在运行，或稍后重试",
            ) from exc

    def collect_ref_rects(self, refs: list[str]) -> dict[str, Any]:
        try:
            data = self.execute_script(
                REF_RECTS_JS.replace("__REFS_JSON__", json.dumps(refs))
            )
        except Exception:
            return {"refs": []}
        return data if isinstance(data, dict) else {"refs": []}

    def _cdp_dispatch_keys(self, parsed: dict[str, Any]) -> None:
        from mycdp import input_ as cdp_input

        modifiers = parsed.get("modifiers") or []
        mask = 0
        for modifier in modifiers:
            mask |= MODIFIER_MASK[modifier]
        main = parsed.get("main") or {}
        if "char" in main:
            char = main["char"]
            key = char
            text = char
            if char.isalpha():
                code = f"Key{char.upper()}"
                vk = ord(char.upper())
            elif char.isdigit():
                code = f"Digit{char}"
                vk = ord(char)
            else:
                code = ""
                vk = 0
        elif main.get("name") == "+":
            key, code, vk, text = "+", "Equal", 187, "+"
        else:
            name = main.get("name")
            key, code, vk, text = CDP_KEY_DEFS[name]

        async def run() -> None:
            for modifier in modifiers:
                mod_key, mod_code, mod_vk, _ = CDP_KEY_DEFS[modifier]
                await self._cdp.page.send(
                    cdp_input.dispatch_key_event(
                        type_="rawKeyDown",
                        modifiers=mask,
                        key=mod_key,
                        code=mod_code,
                        windows_virtual_key_code=mod_vk,
                        native_virtual_key_code=mod_vk,
                    )
                )
            await self._cdp.page.send(
                cdp_input.dispatch_key_event(
                    type_="keyDown",
                    modifiers=mask,
                    key=key,
                    code=code,
                    windows_virtual_key_code=vk,
                    native_virtual_key_code=vk,
                    text=text or None,
                )
            )
            await self._cdp.page.send(
                cdp_input.dispatch_key_event(
                    type_="keyUp",
                    modifiers=mask,
                    key=key,
                    code=code,
                    windows_virtual_key_code=vk,
                    native_virtual_key_code=vk,
                )
            )
            for modifier in reversed(modifiers):
                mod_key, mod_code, mod_vk, _ = CDP_KEY_DEFS[modifier]
                await self._cdp.page.send(
                    cdp_input.dispatch_key_event(
                        type_="keyUp",
                        modifiers=mask,
                        key=mod_key,
                        code=mod_code,
                        windows_virtual_key_code=mod_vk,
                        native_virtual_key_code=mod_vk,
                    )
                )

        self._cdp.loop.run_until_complete(run())

    @property
    def logs_enabled(self) -> bool:
        return self.logs is not None and not self._logs_unavailable

    def poll_logs(self) -> None:
        if self.logs is None or self._logs_unavailable:
            return
        if self._driver is None:
            return
        try:
            performance = self._driver.get_log("performance")
        except Exception:
            self._logs_unavailable = True
            return
        for item in performance:
            self._ingest_performance(item)
        try:
            browser = self._driver.get_log("browser")
        except Exception:
            return
        for item in browser:
            self.logs.add_console(
                item.get("level"),
                item.get("message"),
                item.get("timestamp"),
                source=item.get("source"),
            )

    def _ingest_performance(self, item: dict[str, Any]) -> None:
        message = item.get("message")
        if not message or self.logs is None:
            return
        try:
            data = json.loads(message)
        except (TypeError, ValueError):
            return
        payload = data.get("message") or {}
        method = payload.get("method")
        params = payload.get("params") or {}
        if not method:
            return
        if method == "Network.requestWillBeSent":
            request = params.get("request") or {}
            self.logs.on_request(
                str(params.get("requestId") or ""),
                request.get("method", ""),
                request.get("url", ""),
                params.get("type", ""),
                params.get("wallTime"),
                params.get("timestamp"),
            )
        elif method == "Network.responseReceived":
            response = params.get("response") or {}
            self.logs.on_response(
                str(params.get("requestId") or ""),
                response.get("status"),
                response.get("mimeType"),
                params.get("timestamp"),
                response.get("headers"),
            )
        elif method == "Network.loadingFinished":
            self.logs.on_finished(
                str(params.get("requestId") or ""), params.get("timestamp")
            )
        elif method == "Network.loadingFailed":
            self.logs.on_failed(
                str(params.get("requestId") or ""),
                params.get("errorText"),
                params.get("timestamp"),
                bool(params.get("canceled")),
            )

    def console_logs(
        self,
        level: str | None = None,
        text_contains: str | None = None,
        limit: int = 100,
        clear: bool = False,
    ) -> list[dict[str, Any]]:
        self.poll_logs()
        if self.logs is None:
            return []
        return self.logs.console_logs(
            level=level,
            text_contains=text_contains,
            limit=limit,
            clear=clear,
        )

    def network_logs(
        self,
        url_contains: str | None = None,
        limit: int = 100,
        clear: bool = False,
        include_body: bool = True,
        include_headers: bool = False,
    ) -> list[dict[str, Any]]:
        self.poll_logs()
        if self.logs is None:
            return []
        return self.logs.network_logs(
            url_contains=url_contains,
            limit=limit,
            clear=clear,
            include_body=include_body,
            include_headers=include_headers,
        )

    def clear_logs(self) -> None:
        if self.logs is not None:
            self.logs.clear()

    def clear_network_logs(self) -> None:
        if self.logs is not None:
            self.logs.clear_network()

    def settle(self, timeout: float) -> dict[str, Any]:
        try:
            data = self.execute_async_script(render_settle_js(timeout))
        except Exception as exc:
            return {
                "settled": False,
                "reason": "context_destroyed",
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            }
        if isinstance(data, dict):
            return data
        return {"settled": False, "reason": "invalid_result"}

    def has_dialog(self) -> bool:
        if self._driver is not None:
            try:
                alert = self._driver.switch_to.alert
            except Exception:
                return False
            message = ""
            try:
                message = alert.text
            except Exception:
                pass
            self._dialog_open = True
            self._dialog_info = {"type": "native", "message": message}
            return True
        return self._dialog_open

    def wait_dialog(self, timeout: float = 1.5) -> dict[str, Any] | None:
        try:
            deadline = time.monotonic() + max(0.0, float(timeout))
        except (TypeError, ValueError):
            deadline = time.monotonic() + 1.5
        while True:
            if self.has_dialog():
                return self.dialog_info()
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)

    def dialog_info(self) -> dict[str, Any] | None:
        if self._driver is not None:
            try:
                alert = self._driver.switch_to.alert
            except Exception:
                return dict(self._dialog_info) if self._dialog_info else None
            message = ""
            try:
                message = alert.text
            except Exception:
                pass
            info = {"type": "native", "message": message}
            self._dialog_open = True
            self._dialog_info = dict(info)
            return info
        return dict(self._dialog_info) if self._dialog_info else None

    def handle_dialog(self, action: str, text: str | None = None) -> dict[str, Any]:
        if action not in ("accept", "dismiss"):
            raise ToolError(
                "invalid_argument", f"未知对话框动作：{action}", hint="accept / dismiss"
            )
        if self._driver is not None:
            try:
                alert = self._driver.switch_to.alert
            except Exception as exc:
                raise ToolError(
                    "dialog_not_open", "当前没有可处理的对话框"
                ) from exc
            info = {"type": "native", "message": alert.text}
            if action == "accept":
                if text is not None:
                    alert.send_keys(str(text))
                alert.accept()
            else:
                alert.dismiss()
            self._dialog_open = False
            self._dialog_info = None
            return info

        if self._cdp is not None:
            if not self._dialog_open:
                raise ToolError("dialog_not_open", "当前没有可处理的对话框")
            from mycdp import page as cdp_page

            info = dict(self._dialog_info or {})
            try:
                self._cdp.loop.run_until_complete(
                    self._cdp.page.send(
                        cdp_page.handle_java_script_dialog(
                            accept=(action == "accept"),
                            prompt_text=text,
                        )
                    )
                )
            finally:
                self._dialog_open = False
                self._dialog_info = None
            return info

        raise ToolError("dialog_not_open", "当前没有可处理的对话框")

    def _run_native(self, ref: str, fn) -> Any:
        try:
            return fn()
        except ToolError:
            raise
        except Exception as exc:
            raise self._translate_error(exc, ref) from exc

    def _translate_error(self, exc: Exception, ref: str) -> ToolError:
        name = type(exc).__name__
        message = str(exc)
        lowered = message.lower()
        if (
            name in ("StaleElementReferenceException", "NoSuchElementException")
            or "stale" in lowered
            or "no such element" in lowered
            or "not found" in lowered
            or "could not find" in lowered
        ):
            return ToolError(
                "stale_ref",
                f"元素已失效或不存在：{message[:200]}",
                hint="重新调用 snapshot 获取最新 ref",
                details={"ref": ref},
            )
        if (
            name
            in (
                "ElementClickInterceptedException",
                "ElementNotInteractableException",
                "InvalidElementStateException",
            )
            or "intercepted" in lowered
            or "not interactable" in lowered
            or "not clickable" in lowered
            or "not editable" in lowered
        ):
            reason = (
                "covered"
                if "intercepted" in lowered or "clickable" in lowered
                else "not_interactable"
            )
            return ToolError(
                "not_actionable",
                f"元素当前不可操作：{message[:200]}",
                hint="等待页面稳定或关闭遮挡层后重试",
                details={"ref": ref, "reason": reason},
            )
        if name in (
            "UnexpectedAlertPresentException",
            "NoAlertPresentException",
        ) or any(
            marker in lowered
            for marker in (
                "unexpected alert",
                "alert open",
                "user dialog",
                "javascript dialog",
            )
        ):
            return ToolError(
                "dialog_open",
                f"存在未处理的对话框：{message[:200]}",
                hint="使用 dialog 工具 accept/dismiss",
                details={"ref": ref, "dialog": self.dialog_info()},
            )
        if name == "TimeoutException" or "timeout" in lowered:
            return ToolError(
                "timeout",
                f"动作超时：{message[:200]}",
                hint="稍后重试或提高 command_timeout",
            )
        return ToolError(
            "action_failed",
            f"{name}: {message[:300]}",
            hint="页面可能已变化；重新调用 snapshot 后重试",
            details={"ref": ref},
        )

    def quit(self) -> None:
        self._dialog_open = False
        self._dialog_info = None
        if self._driver is not None or self._cdp is not None:
            # 给 Chrome 一点时间把 localStorage / session 状态刷盘
            time.sleep(0.1)
        if self._cdp is not None:
            try:
                self._cdp.quit()
            except Exception:
                pass
            self._cdp = None
        if self._driver is not None:
            try:
                self._driver.quit()
            except Exception:
                pass
            self._driver = None
