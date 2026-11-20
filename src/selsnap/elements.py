from __future__ import annotations

import json
from typing import Any

from .actions import REF_RE
from .errors import ToolError

MAX_SELECTOR_LEN = 500
MAX_QUERY_LIMIT = 50
DEFAULT_QUERY_LIMIT = 20
VALID_KINDS = ("css", "xpath", "text")

INFO_JS = r"""
(() => {
  const REF = __REF_JSON__;
  const root = document.documentElement;
  const docId = root ? (root.getAttribute("data-mcp-doc") || null) : null;
  const el = document.querySelector('[data-mcp-ref="' + REF + '"]');
  if (!el) return {found: false, doc_id: docId};
  const rect = el.getBoundingClientRect();
  const cs = window.getComputedStyle(el);
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  const visible = rect.width > 0 && rect.height > 0
    && cs.display !== "none" && cs.visibility !== "hidden"
    && cs.visibility !== "collapse" && parseFloat(cs.opacity || "1") > 0.01;
  const inViewport = visible && rect.bottom > 0 && rect.right > 0
    && rect.top < vh && rect.left < vw;
  let covered = false;
  let coverTag = null;
  let coverRef = null;
  if (inViewport) {
    const cx = Math.min(Math.max(rect.left + rect.width / 2, 0), Math.max(vw - 1, 0));
    const cy = Math.min(Math.max(rect.top + rect.height / 2, 0), Math.max(vh - 1, 0));
    const top = document.elementFromPoint(cx, cy);
    if (!top) {
      covered = true;
    } else if (top !== el && !el.contains(top) && !top.contains(el)) {
      covered = true;
      coverTag = top.tagName.toLowerCase();
      coverRef = top.getAttribute("data-mcp-ref") || null;
    }
  }
  const ancestors = [];
  let node = el.parentElement;
  let depth = 0;
  while (node && depth < 6) {
    const s = window.getComputedStyle(node);
    ancestors.push({
      tag: node.tagName.toLowerCase(),
      id: node.id || null,
      class_name: String(node.className || "").slice(0, 160),
      display: s.display,
      position: s.position,
      z_index: s.zIndex,
      overflow: s.overflow
    });
    node = node.parentElement;
    depth += 1;
  }
  const attrs = {};
  for (const name of ["id", "class", "role", "name", "type", "href", "aria-expanded", "aria-hidden", "aria-modal", "data-testid"]) {
    const value = el.getAttribute(name);
    if (value !== null) attrs[name] = String(value).slice(0, 200);
  }
  return {
    found: true,
    doc_id: docId,
    tag: el.tagName.toLowerCase(),
    role: (el.getAttribute("role") || "").trim().toLowerCase() || null,
    id: el.id || null,
    class_name: String(el.className || "").slice(0, 200),
    text: (el.innerText || "").slice(0, 240),
    attrs: attrs,
    rect: {
      x: rect.x, y: rect.y, width: rect.width, height: rect.height,
      top: rect.top, right: rect.right, bottom: rect.bottom, left: rect.left
    },
    document_rect: {
      x: rect.x + (window.scrollX || 0),
      y: rect.y + (window.scrollY || 0),
      width: rect.width,
      height: rect.height
    },
    viewport: {
      width: vw, height: vh,
      scroll_x: window.scrollX || 0,
      scroll_y: window.scrollY || 0
    },
    visible: visible,
    in_viewport: inViewport,
    covered: covered,
    cover_tag: coverTag,
    cover_ref: coverRef,
    disabled: el.disabled === true || el.getAttribute("aria-disabled") === "true",
    checked: (typeof el.checked === "boolean" ? el.checked : null),
    style: {
      display: cs.display,
      visibility: cs.visibility,
      opacity: cs.opacity,
      position: cs.position,
      top: cs.top,
      right: cs.right,
      bottom: cs.bottom,
      left: cs.left,
      z_index: cs.zIndex,
      overflow: cs.overflow,
      overflow_x: cs.overflowX,
      overflow_y: cs.overflowY,
      transform: cs.transform,
      pointer_events: cs.pointerEvents,
      width: cs.width,
      height: cs.height
    },
    ancestors: ancestors,
    children_count: el.children ? el.children.length : 0
  };
})()
"""

QUERY_JS = r"""
(() => {
  const SELECTOR = __SELECTOR_JSON__;
  const KIND = __KIND_JSON__;
  const LIMIT = __LIMIT_JSON__;
  const REF_BASE = __REF_BASE_JSON__;
  const PREFER = __PREFER_JSON__;
  const VISIBLE_ONLY = __VISIBLE_ONLY_JSON__;
  const EXACT = __EXACT_JSON__;
  const root = document.documentElement;
  let docId = root.getAttribute("data-mcp-doc");
  if (!docId) {
    docId = "d" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    root.setAttribute("data-mcp-doc", docId);
  }
  const normalize = (value) => String(value || "").replace(/\s+/g, " ").trim().toLowerCase();
  const INTERACTIVE_SELECTOR = "button,a[href],input:not([type=hidden]),select,textarea,summary,label,[role],[tabindex],[contenteditable]";
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  const visibleOf = (rect, cs) => rect.width > 0 && rect.height > 0
    && cs.display !== "none" && cs.visibility !== "hidden"
    && cs.visibility !== "collapse" && parseFloat(cs.opacity || "1") > 0.01;
  const inViewportOf = (rect, visible) => visible && rect.bottom > 0 && rect.right > 0
    && rect.top < vh && rect.left < vw;
  const coverOf = (el, rect, inViewport) => {
    if (!inViewport) return {covered: false, tag: null};
    const cx = Math.min(Math.max(rect.left + rect.width / 2, 0), Math.max(vw - 1, 0));
    const cy = Math.min(Math.max(rect.top + rect.height / 2, 0), Math.max(vh - 1, 0));
    const top = document.elementFromPoint(cx, cy);
    if (!top) return {covered: true, tag: null};
    if (top !== el && !el.contains(top) && !top.contains(el)) {
      return {covered: true, tag: top.tagName.toLowerCase()};
    }
    return {covered: false, tag: null};
  };
  const interactiveOf = (el, cs) => {
    try {
      if (el.matches(INTERACTIVE_SELECTOR)) return true;
    } catch (error) {}
    return cs.cursor === "pointer";
  };
  const rawTextMatches = () => {
    const needle = normalize(SELECTOR);
    const matched = [];
    const skipTags = new Set([
      "script", "style", "noscript", "template", "head", "meta", "link",
      "title", "svg", "path", "circle", "rect", "g", "defs", "use", "symbol"
    ]);
    const all = document.querySelectorAll("body *");
    for (const el of all) {
      if (skipTags.has(el.tagName.toLowerCase())) continue;
      const content = normalize(el.innerText || el.textContent || "");
      const aria = normalize(el.getAttribute("aria-label") || "");
      const labels = el.labels && el.labels.length
        ? normalize(Array.from(el.labels).map((item) => item.innerText || item.textContent || "").join(" "))
        : "";
      const placeholder = normalize(el.getAttribute("placeholder") || "");
      const fieldName = normalize(el.getAttribute("name") || "");
      const hit = EXACT
        ? (content === needle || aria === needle || labels === needle
          || placeholder === needle || fieldName === needle)
        : (content.includes(needle) || aria.includes(needle) || labels.includes(needle)
          || placeholder.includes(needle) || fieldName.includes(needle));
      if (hit) matched.push(el);
    }
    return matched;
  };
  const innermost = (matched) => {
    const set = new Set(matched);
    return matched.filter((el) => {
      for (const child of el.querySelectorAll("*")) {
        if (set.has(child)) return false;
      }
      return true;
    });
  };
  let nodes = [];
  let rawCount = 0;
  if (KIND === "xpath") {
    const result = document.evaluate(
      SELECTOR, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
    );
    for (let i = 0; i < result.snapshotLength; i += 1) {
      const node = result.snapshotItem(i);
      if (node && node.nodeType === 1) nodes.push(node);
    }
    rawCount = nodes.length;
  } else if (KIND === "text") {
    const raw = rawTextMatches();
    rawCount = raw.length;
    nodes = innermost(raw);
  } else {
    nodes = Array.from(document.querySelectorAll(SELECTOR));
    rawCount = nodes.length;
  }
  const rows = [];
  for (let index = 0; index < nodes.length; index += 1) {
    const el = nodes[index];
    const rect = el.getBoundingClientRect();
    const cs = window.getComputedStyle(el);
    const tag = el.tagName.toLowerCase();
    const visible = visibleOf(rect, cs);
    const inViewport = inViewportOf(rect, visible);
    const cover = coverOf(el, rect, inViewport);
    const interactive = interactiveOf(el, cs);
    const explicit = !!el.getAttribute("role")
      || ["button", "a", "input", "select", "textarea", "summary", "label"].includes(tag);
    const primary = ["button", "a", "input", "select", "textarea", "summary"].includes(tag);
    const generic = tag === "div" || tag === "span" || tag === "p";
    const textLen = normalize(el.innerText || el.textContent || "").length;
    let score = 0;
    if (visible) score += 30;
    if (inViewport) score += 10;
    if (interactive) score += 100;
    if (primary) score += 10;
    if (explicit) score += 20;
    if (generic) score -= 40;
    if (cover.covered) score -= 30;
    rows.push({
      el: el,
      rect: rect,
      visible: visible,
      covered: cover.covered,
      cover_tag: cover.tag,
      interactive: interactive,
      score: score,
      text_len: textLen,
      index: index
    });
  }
  const visibleCount = rows.filter((row) => row.visible).length;
  const interactiveCount = rows.filter((row) => row.interactive).length;
  let candidates = rows;
  if (VISIBLE_ONLY) {
    candidates = candidates.filter((row) => row.visible);
  }
  if (PREFER === "interactive") {
    candidates = candidates.slice().sort((a, b) => {
      if (a.visible !== b.visible) return a.visible ? -1 : 1;
      if (b.score !== a.score) return b.score - a.score;
      if (a.text_len !== b.text_len) return a.text_len - b.text_len;
      return a.index - b.index;
    });
  }
  let counter = parseInt(
    root.getAttribute("data-mcp-ref-counter") || String(REF_BASE), 10
  );
  const refs = [];
  let truncated = false;
  for (const row of candidates) {
    if (refs.length >= LIMIT) { truncated = true; break; }
    const el = row.el;
    let ref = el.getAttribute("data-mcp-ref");
    if (!ref) {
      counter += 1;
      ref = "e" + counter;
      el.setAttribute("data-mcp-ref", ref);
    }
    refs.push({
      ref: ref,
      tag: el.tagName.toLowerCase(),
      role: (el.getAttribute("role") || "").trim().toLowerCase() || null,
      id: el.id || null,
      text: (el.innerText || el.getAttribute("aria-label") || el.getAttribute("placeholder") || "").slice(0, 160),
      rect: {x: row.rect.x, y: row.rect.y, width: row.rect.width, height: row.rect.height},
      visible: row.visible,
      covered: row.covered,
      cover_tag: row.cover_tag,
      disabled: el.disabled === true || el.getAttribute("aria-disabled") === "true"
    });
  }
  root.setAttribute("data-mcp-ref-counter", String(counter));
  return {
    doc_id: docId,
    matched: rawCount,
    count: refs.length,
    visible_count: visibleCount,
    interactive_count: interactiveCount,
    refs: refs,
    ref_counter: counter,
    truncated: truncated,
    viewport: {width: vw, height: vh, scroll_x: window.scrollX || 0, scroll_y: window.scrollY || 0}
  };
})()
"""

PAGE_STATS_JS = r"""
(() => {
  const root = document.documentElement;
  const body = document.body;
  const INTERACTIVE_SELECTOR = "button,a[href],input:not([type=hidden]),select,textarea,summary,label,[role],[tabindex],[contenteditable]";
  const visibleOf = (el) => {
    const rect = el.getBoundingClientRect();
    const cs = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && cs.display !== "none" && cs.visibility !== "hidden"
      && cs.visibility !== "collapse" && parseFloat(cs.opacity || "1") > 0.01;
  };
  let interactive = [];
  try {
    interactive = Array.from(document.querySelectorAll(INTERACTIVE_SELECTOR));
  } catch (error) {
    interactive = [];
  }
  return {
    url: location.href,
    title: document.title || "",
    doc_id: root ? (root.getAttribute("data-mcp-doc") || null) : null,
    ready_state: document.readyState,
    node_count: body ? body.querySelectorAll("*").length : 0,
    visible_text_len: body ? (body.innerText || "").trim().length : 0,
    interactive_count: interactive.length,
    visible_interactive_count: interactive.filter(visibleOf).length
  };
})()
"""

WAIT_JS = r"""
(() => {
  const TEXT = __TEXT_JSON__;
  const SELECTOR = __SELECTOR_JSON__;
  const KIND = __KIND_JSON__;
  const STATE = __STATE_JSON__;
  const REF = __REF_JSON__;
  const root = document.documentElement;
  const body = document.body;
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  const visibleOf = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const cs = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && cs.display !== "none" && cs.visibility !== "hidden"
      && cs.visibility !== "collapse" && parseFloat(cs.opacity || "1") > 0.01;
  };
  let textMatch = true;
  if (TEXT !== null) {
    textMatch = !!body && (body.innerText || "").includes(TEXT);
  }
  let selectorMatch = true;
  let selectorCount = 0;
  let selectorVisible = 0;
  if (SELECTOR !== null) {
    const textMatches = () => {
      const normalize = (value) => String(value || "").replace(/\s+/g, " ").trim().toLowerCase();
      const needle = normalize(SELECTOR);
      const matched = [];
      const skipTags = new Set([
        "script", "style", "noscript", "template", "head", "meta", "link",
        "title", "svg", "path", "circle", "rect", "g", "defs", "use", "symbol"
      ]);
      const all = document.querySelectorAll("body *");
      for (const el of all) {
        if (skipTags.has(el.tagName.toLowerCase())) continue;
        const content = normalize(el.innerText || el.textContent || "");
        const aria = normalize(el.getAttribute("aria-label") || "");
        if (content.includes(needle) || aria.includes(needle)) {
          matched.push(el);
        }
      }
      const set = new Set(matched);
      return matched.filter((el) => {
        for (const child of el.querySelectorAll("*")) {
          if (set.has(child)) return false;
        }
        return true;
      });
    };
    let nodes = [];
    if (KIND === "xpath") {
      const result = document.evaluate(
        SELECTOR, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
      );
      for (let i = 0; i < result.snapshotLength; i += 1) {
        const node = result.snapshotItem(i);
        if (node && node.nodeType === 1) nodes.push(node);
      }
    } else if (KIND === "text") {
      nodes = textMatches();
    } else {
      nodes = Array.from(document.querySelectorAll(SELECTOR));
    }
    selectorCount = nodes.length;
    selectorVisible = nodes.filter(visibleOf).length;
    if (STATE === "attached") selectorMatch = selectorCount > 0;
    else if (STATE === "hidden") selectorMatch = selectorVisible === 0;
    else selectorMatch = selectorVisible > 0;
  }
  let refMatch = true;
  if (REF !== null) {
    const el = document.querySelector('[data-mcp-ref="' + REF + '"]');
    if (STATE === "attached") refMatch = !!el;
    else if (STATE === "hidden") refMatch = !visibleOf(el);
    else refMatch = visibleOf(el);
  }
  return {
    ready: document.readyState,
    url: location.href,
    doc_id: root ? (root.getAttribute("data-mcp-doc") || null) : null,
    node_count: body ? body.querySelectorAll("*").length : 0,
    text_len: body ? (body.innerText || "").trim().length : 0,
    resource_count: (() => {
      try { return performance.getEntriesByType("resource").length; } catch (error) { return 0; }
    })(),
    text_match: textMatch,
    selector_match: selectorMatch,
    selector_count: selectorCount,
    selector_visible: selectorVisible,
    ref_match: refMatch
  };
})()
"""


def validate_kind(kind: str | None) -> str:
    value = (kind or "css").strip().lower()
    if value not in VALID_KINDS:
        raise ToolError(
            "invalid_argument",
            f"未知的 selector 类型：{kind}",
            hint="css / xpath / text",
        )
    return value


def validate_prefer(prefer: str | None) -> str | None:
    if prefer is None:
        return None
    value = str(prefer).strip().lower()
    if value != "interactive":
        raise ToolError(
            "invalid_argument",
            f"未知的 prefer：{prefer}",
            hint="prefer 仅支持 interactive；kind 支持 css/xpath/text",
        )
    return value


def normalize_selector(selector: str | None, kind: str | None = None) -> tuple[str, str]:
    value = validate_selector(selector)
    if value.lower().startswith("text="):
        text_value = value[5:].strip()
        if len(text_value) >= 2 and text_value[0] == text_value[-1] and text_value[0] in ("'", '"'):
            text_value = text_value[1:-1]
        if not text_value:
            raise ToolError("invalid_argument", "text= 后面的内容不能为空")
        return text_value, "text"
    return value, validate_kind(kind)


def validate_selector(selector: str | None) -> str:
    value = (selector or "").strip()
    if not value:
        raise ToolError("invalid_argument", "selector 不能为空")
    if len(value) > MAX_SELECTOR_LEN:
        raise ToolError(
            "invalid_argument", f"selector 过长（上限 {MAX_SELECTOR_LEN} 字符）"
        )
    return value


def validate_limit(limit: int | None, default: int = DEFAULT_QUERY_LIMIT) -> int:
    if limit is None:
        return default
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ToolError("invalid_argument", "limit 必须是整数")
    if limit < 1 or limit > MAX_QUERY_LIMIT:
        raise ToolError(
            "invalid_argument", f"limit 必须在 1..{MAX_QUERY_LIMIT} 之间"
        )
    return limit


def element_info_js(ref: str) -> str:
    return INFO_JS.replace("__REF_JSON__", json.dumps(ref))


def query_js(
    selector: str,
    kind: str,
    limit: int,
    ref_base: int,
    prefer: str | None = None,
    visible_only: bool = False,
    exact: bool = False,
) -> str:
    kind_value = validate_kind(kind)
    prefer_value = validate_prefer(prefer)
    return (
        QUERY_JS.replace("__SELECTOR_JSON__", json.dumps(selector))
        .replace("__KIND_JSON__", json.dumps(kind_value))
        .replace("__LIMIT_JSON__", json.dumps(limit))
        .replace("__REF_BASE_JSON__", json.dumps(max(0, int(ref_base))))
        .replace("__PREFER_JSON__", json.dumps(prefer_value))
        .replace("__VISIBLE_ONLY_JSON__", json.dumps(bool(visible_only)))
        .replace("__EXACT_JSON__", json.dumps(bool(exact)))
    )


def page_stats_js() -> str:
    return PAGE_STATS_JS


def wait_js(
    text: str | None,
    selector: str | None,
    kind: str,
    state: str,
    ref: str | None,
) -> str:
    return (
        WAIT_JS.replace("__TEXT_JSON__", json.dumps(text))
        .replace("__SELECTOR_JSON__", json.dumps(selector))
        .replace("__KIND_JSON__", json.dumps(kind))
        .replace("__STATE_JSON__", json.dumps(state))
        .replace("__REF_JSON__", json.dumps(ref))
    )


def validate_ref(ref: str) -> str:
    value = (ref or "").strip()
    if not REF_RE.match(value):
        raise ToolError(
            "invalid_argument",
            f"无效的 ref：{ref!r}",
            hint="ref 形如 e12，来自 snapshot 或 query 输出",
        )
    return value
