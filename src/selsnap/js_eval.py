from __future__ import annotations

import json
import re
from typing import Any

from .errors import ToolError

MAX_EXPRESSION_LEN = 20_000
MAX_RESULT_CHARS = 64 * 1024

READONLY_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"document\s*\.\s*cookie", "document.cookie"),
    (r"document\s*\.\s*(write|writeln|open|close)\s*\(", "document.write/open/close"),
    (r"document\s*\.\s*execCommand\s*\(", "document.execCommand"),
    (r"document\s*\.\s*designMode", "document.designMode"),
    (r"document\s*\.\s*title\s*=", "document.title assignment"),
    (r"localStorage|sessionStorage|indexedDB", "browser storage"),
    (r"caches\s*\.", "CacheStorage"),
    (r"navigator\s*\.\s*clipboard", "clipboard"),
    (r"navigator\s*\.\s*sendBeacon\s*\(", "navigator.sendBeacon"),
    (r"serviceWorker", "service worker"),
    (r"\bfetch\s*\(", "fetch"),
    (r"XMLHttpRequest", "XMLHttpRequest"),
    (r"WebSocket|EventSource", "WebSocket/EventSource"),
    (r"\bWorker\s*\(|SharedWorker\s*\(", "Worker"),
    (r"\blocation\s*\.\s*(href|assign|replace|reload)\b", "location write"),
    (r"(^|[^\w$])location\s*=", "location assignment"),
    (r"window\s*\.\s*(open|close|print|stop|postMessage)\s*\(", "window write"),
    (r"window\s*\.\s*name\s*=", "window.name assignment"),
    (r"history\s*\.\s*(pushState|replaceState|go|back|forward)\s*\(", "history write"),
    (r"\bpostMessage\s*\(", "postMessage"),
    (r"\b(eval|Function)\s*\(", "eval/Function"),
    (r"\bimport\s*\(", "dynamic import"),
    (r"\b(setTimeout|setInterval)\s*\(", "timer"),
    (r"requestAnimationFrame\s*\(", "animation frame"),
    (r"\b(alert|confirm|prompt)\s*\(", "native dialog"),
    (r"\.click\s*\(", "element.click"),
    (r"\.submit\s*\(", "form.submit"),
    (r"\.focus\s*\(|\.blur\s*\(", "focus"),
    (r"\.scroll(To|By|IntoView)\s*\(", "scroll"),
    (r"\.dispatchEvent\s*\(", "dispatchEvent"),
    (r"\.remove\s*\(|\.removeChild\s*\(|\.appendChild\s*\(|\.append\s*\(",
     "DOM child mutation"),
    (r"\.prepend\s*\(|\.replaceWith\s*\(|\.replaceChildren\s*\(",
     "DOM child mutation"),
    (r"\.insertAdjacent(HTML|Element|Text)\s*\(", "insertAdjacent"),
    (r"\.(setAttribute|removeAttribute|toggleAttribute)\s*\(", "attribute mutation"),
    (r"\.classList\s*\.\s*(add|remove|toggle|replace)\s*\(", "classList mutation"),
    (r"\.dataset\s*\.\s*\w+\s*=", "dataset assignment"),
    (r"\.style\s*\.\s*\w+\s*=", "style assignment"),
    (r"\.style\s*\[[^\]]+\]\s*=", "style assignment"),
    (r"\.(innerHTML|outerHTML|textContent|innerText)\s*=(?!=)", "content assignment"),
    (r"\.(value|checked|selectedIndex|disabled|readOnly|hidden|src|href)\s*=(?!=)",
     "property assignment"),
    (r"\b(delete)\s+", "delete"),
    (r"Object\s*\.\s*(defineProperty|defineProperties|setPrototypeOf)\s*\(",
     "object mutation"),
    (r"Reflect\s*\.\s*(set|deleteProperty|defineProperty)\s*\(", "Reflect mutation"),
    (r"\bwhile\s*\(\s*true\s*\)", "infinite loop"),
    (r"\bfor\s*\(\s*;\s*;\s*\)", "infinite loop"),
)

_COMPILED = tuple((re.compile(pattern, re.S), label) for pattern, label in READONLY_PATTERNS)

WRAPPER = r"""
(() => {
  const EXPR = __EXPR_JSON__;
  const MAX = __MAX_JSON__;
  const AWAIT = __AWAIT_JSON__;
  const serialize = (value) => {
    const seen = new WeakSet();
    const replacer = (key, val) => {
      if (typeof val === "bigint") return String(val) + "n";
      if (typeof val === "function") return "[Function]";
      if (typeof val === "symbol") return String(val);
      if (val && typeof val === "object") {
        if (val instanceof Error) {
          return {name: val.name, message: val.message};
        }
        if (typeof Element !== "undefined" && val instanceof Element) {
          const rect = val.getBoundingClientRect ? val.getBoundingClientRect() : null;
          return {
            tag: val.tagName.toLowerCase(),
            id: val.id || null,
            class_name: String(val.className || "").slice(0, 160),
            ref: val.getAttribute ? (val.getAttribute("data-mcp-ref") || null) : null,
            text: (val.innerText || "").slice(0, 200),
            rect: rect ? {x: rect.x, y: rect.y, width: rect.width, height: rect.height} : null
          };
        }
        if (typeof Node !== "undefined" && val instanceof Node) {
          return {node: val.nodeName};
        }
        if (seen.has(val)) return "[Circular]";
        seen.add(val);
      }
      return val;
    };
    let text;
    if (value === undefined) {
      text = JSON.stringify("[undefined]");
    } else {
      text = JSON.stringify(value, replacer);
      if (text === undefined) text = JSON.stringify(String(value));
    }
    const truncated = text.length > MAX;
    if (truncated) text = text.slice(0, MAX);
    return {text: text, truncated: truncated};
  };
  return (async () => {
    let value;
    try {
      value = eval(EXPR);
    } catch (error) {
      return {ok: false, error: String((error && (error.stack || error.message)) || error)};
    }
    if (AWAIT) {
      try {
        value = await value;
      } catch (error) {
        return {ok: false, error: String((error && (error.stack || error.message)) || error)};
      }
    }
    try {
      const out = serialize(value);
      return {ok: true, json: out.text, truncated: out.truncated, value_type: typeof value};
    } catch (error) {
      return {ok: false, error: String((error && (error.stack || error.message)) || error)};
    }
  })();
})()
"""


def validate_expression(expression: str | None) -> str:
    value = expression or ""
    if not value.strip():
        raise ToolError("invalid_argument", "expression 不能为空")
    if len(value) > MAX_EXPRESSION_LEN:
        raise ToolError(
            "invalid_argument", f"expression 过长（上限 {MAX_EXPRESSION_LEN} 字符）"
        )
    return value


def validate_timeout(timeout: float) -> float:
    try:
        value = float(timeout)
    except (TypeError, ValueError) as exc:
        raise ToolError("invalid_argument", "timeout 必须是数字") from exc
    if value < 0.1 or value > 30:
        raise ToolError("invalid_argument", "timeout 必须在 0.1..30 秒之间")
    return value


def validate_max_chars(max_chars: int) -> int:
    if isinstance(max_chars, bool) or not isinstance(max_chars, int):
        raise ToolError("invalid_argument", "max_chars 必须是整数")
    if max_chars < 256 or max_chars > MAX_RESULT_CHARS:
        raise ToolError(
            "invalid_argument", f"max_chars 必须在 256..{MAX_RESULT_CHARS} 之间"
        )
    return max_chars


def check_readonly(expression: str) -> None:
    for pattern, label in _COMPILED:
        match = pattern.search(expression)
        if match:
            raise ToolError(
                "policy_blocked",
                f"js_eval readonly 模式拒绝了可能的写操作：{label}",
                hint="只读模式只做静态检查，不是安全边界；改用 element_info/wait_for，或启动 --js-eval full",
                details={"pattern": label, "match": match.group(0)[:120]},
            )


def build_expression(
    expression: str, await_promise: bool, max_chars: int
) -> str:
    return (
        WRAPPER.replace("__EXPR_JSON__", json.dumps(expression))
        .replace("__MAX_JSON__", json.dumps(max_chars))
        .replace("__AWAIT_JSON__", json.dumps(bool(await_promise)))
    )


def parse_result(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ToolError("js_error", "js_eval 返回了非对象结果")
    if not data.get("ok"):
        raise ToolError(
            "js_error",
            f"JS 执行失败：{str(data.get('error') or '')[:800]}",
            hint="检查表达式与页面状态",
        )
    text = str(data.get("json") or "")
    truncated = bool(data.get("truncated"))
    try:
        value = json.loads(text)
        kind = "json"
    except json.JSONDecodeError:
        value = text
        kind = "text"
    return {
        "result": value,
        "result_type": kind,
        "value_type": data.get("value_type"),
        "chars": len(text),
        "truncated": truncated,
    }
