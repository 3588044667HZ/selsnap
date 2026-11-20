from __future__ import annotations

import json
from typing import Any

from .errors import ToolError

VALID_MODES = ("text", "table", "links")
MAX_LIMIT = 1000
MAX_TEXT_CHARS = 100_000

EXTRACT_JS = r"""
(() => {
  const MODE = __MODE_JSON__;
  const SELECTOR = __SELECTOR_JSON__;
  const KIND = __KIND_JSON__;
  const LIMIT = __LIMIT_JSON__;
  const MAX_CHARS = __MAX_CHARS_JSON__;
  const root = document.documentElement;
  const docId = root ? (root.getAttribute("data-mcp-doc") || null) : null;
  const normalize = (value) => String(value || "").replace(/\s+/g, " ").trim();
  const skipTags = new Set([
    "script", "style", "noscript", "template", "head", "meta", "link",
    "title", "svg", "path", "circle", "rect", "g", "defs", "use", "symbol"
  ]);
  const textMatches = () => {
    const needle = normalize(SELECTOR).toLowerCase();
    const matched = [];
    const all = document.querySelectorAll("body *");
    for (const el of all) {
      if (skipTags.has(el.tagName.toLowerCase())) continue;
      const content = normalize(el.innerText || el.textContent || "").toLowerCase();
      const aria = normalize(el.getAttribute("aria-label") || "").toLowerCase();
      if (content.includes(needle) || aria.includes(needle)) matched.push(el);
    }
    const set = new Set(matched);
    return matched.filter((el) => {
      for (const child of el.querySelectorAll("*")) {
        if (set.has(child)) return false;
      }
      return true;
    });
  };
  const resolveScope = () => {
    if (SELECTOR === null) return {scope: document.body, matched: 1};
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
    return {scope: nodes[0] || null, matched: nodes.length};
  };
  const resolved = resolveScope();
  const scope = resolved.scope;
  if (!scope) return {found: false, matched: resolved.matched, reason: "no_match", doc_id: docId};
  const tag = scope.tagName.toLowerCase();

  if (MODE === "text") {
    const full = (scope.innerText || scope.textContent || "").trim();
    const truncated = full.length > MAX_CHARS;
    return {
      found: true,
      mode: "text",
      doc_id: docId,
      tag: tag,
      matched: resolved.matched,
      text: truncated ? full.slice(0, MAX_CHARS) : full,
      length: full.length,
      truncated: truncated
    };
  }

  if (MODE === "table") {
    const table = tag === "table" ? scope : scope.querySelector("table");
    if (!table) return {found: false, matched: resolved.matched, reason: "no_table", doc_id: docId};
    const rows = Array.from(table.rows || []);
    let headerRow = null;
    if (table.tHead && table.tHead.rows.length) {
      headerRow = table.tHead.rows[table.tHead.rows.length - 1];
    } else if (rows.length) {
      const cells = Array.from(rows[0].cells || []);
      if (cells.some((cell) => cell.tagName.toLowerCase() === "th")) {
        headerRow = rows[0];
      }
    }
    const headers = headerRow
      ? Array.from(headerRow.cells || []).map((cell) => normalize(cell.innerText || cell.textContent))
      : [];
    const dataRows = rows.filter((row) => row !== headerRow);
    const data = [];
    let truncated = false;
    for (const row of dataRows) {
      if (data.length >= LIMIT) { truncated = true; break; }
      data.push(
        Array.from(row.cells || []).map((cell) => normalize(cell.innerText || cell.textContent))
      );
    }
    const columnCount = Math.max(
      headers.length,
      ...data.map((row) => row.length),
      0
    );
    const caption = table.caption ? normalize(table.caption.innerText || table.caption.textContent) : "";
    return {
      found: true,
      mode: "table",
      doc_id: docId,
      tag: tag,
      table_tag: table.tagName.toLowerCase(),
      table_ref: table.getAttribute("data-mcp-ref") || null,
      matched: resolved.matched,
      table_count: (tag === "table" ? 1 : 0) + scope.querySelectorAll("table").length,
      caption: caption,
      headers: headers,
      rows: data,
      row_count: data.length,
      column_count: columnCount,
      truncated: truncated
    };
  }

  if (MODE === "links") {
    const anchors = Array.from(scope.querySelectorAll("a[href]"));
    const links = [];
    let truncated = false;
    for (const anchor of anchors) {
      if (links.length >= LIMIT) { truncated = true; break; }
      const rect = anchor.getBoundingClientRect();
      const style = window.getComputedStyle(anchor);
      const visible = rect.width > 0 && rect.height > 0
        && style.display !== "none" && style.visibility !== "hidden"
        && style.visibility !== "collapse";
      links.push({
        text: normalize(anchor.innerText || anchor.textContent).slice(0, 240),
        href: anchor.href,
        ref: anchor.getAttribute("data-mcp-ref") || null,
        visible: visible,
        target: anchor.getAttribute("target") || null
      });
    }
    return {
      found: true,
      mode: "links",
      doc_id: docId,
      tag: tag,
      matched: resolved.matched,
      links: links,
      link_count: links.length,
      total_links: anchors.length,
      truncated: truncated
    };
  }

  return {found: false, matched: resolved.matched, reason: "bad_mode", doc_id: docId};
})()
"""


def validate_mode(mode: str | None) -> str:
    value = (mode if mode is not None else "text").strip().lower()
    if value not in VALID_MODES:
        raise ToolError(
            "invalid_argument", f"未知的 extract mode：{mode}", hint="text / table / links"
        )
    return value


def validate_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ToolError("invalid_argument", f"limit 必须在 1..{MAX_LIMIT} 之间")
    return limit


def validate_max_chars(max_chars: int) -> int:
    if (
        isinstance(max_chars, bool)
        or not isinstance(max_chars, int)
        or not 256 <= max_chars <= MAX_TEXT_CHARS
    ):
        raise ToolError(
            "invalid_argument", f"max_chars 必须在 256..{MAX_TEXT_CHARS} 之间"
        )
    return max_chars


def build_extract_js(
    mode: str,
    selector: str | None,
    kind: str,
    limit: int,
    max_chars: int,
) -> str:
    return (
        EXTRACT_JS.replace("__MODE_JSON__", json.dumps(mode))
        .replace("__SELECTOR_JSON__", json.dumps(selector))
        .replace("__KIND_JSON__", json.dumps(kind))
        .replace("__LIMIT_JSON__", json.dumps(limit))
        .replace("__MAX_CHARS_JSON__", json.dumps(max_chars))
    )


def check_result(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ToolError("extract_failed", "extract 返回了非对象结果")
    if not data.get("found"):
        reason = data.get("reason") or "not_found"
        raise ToolError(
            "not_found",
            f"extract 未找到目标（{reason}）",
            hint="检查 selector/text 定位，或先用 snapshot/query 确认页面",
            details={"reason": reason, "matched": data.get("matched")},
        )
    return data
