from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from .errors import ToolError

MAX_LONG_TASKS = 200
MAX_RESOURCES = 300
MAX_SHIFTS = 100
MAX_RECORDINGS = 8

COLLECTOR_JS = r"""
(() => {
  const now = () => (window.performance && performance.now ? performance.now() : Date.now());
  const round1 = (v) => Math.round(Number(v || 0) * 10) / 10;
  const clip = (v, n) => String(v == null ? "" : v).slice(0, n);
  const rectOf = (r) => {
    if (!r) return null;
    return {
      x: round1(r.x), y: round1(r.y),
      w: round1(r.width), h: round1(r.height)
    };
  };
  const describeNode = (node) => {
    try {
      if (!node || node.nodeType !== 1) return null;
      const tag = node.tagName ? node.tagName.toLowerCase() : "node";
      let out = tag;
      if (node.id) out += "#" + node.id;
      let cls = "";
      if (typeof node.className === "string") cls = node.className;
      else if (node.getAttribute) cls = node.getAttribute("class") || "";
      const classes = String(cls).trim().split(/\s+/).filter(Boolean).slice(0, 2);
      if (classes.length) out += "." + classes.join(".");
      const aria = node.getAttribute ? node.getAttribute("aria-label") : "";
      return clip(aria ? out + "[aria-label=" + aria + "]" : out, 200);
    } catch (e) {
      return null;
    }
  };
  try {
    if (window.__selsnapPerf && typeof window.__selsnapPerf._disconnect === "function") {
      window.__selsnapPerf._disconnect();
    }
  } catch (e) {}

  const caps = { longtask: false, layout_shift: false, lcp: false, paint: false };
  const diagnostics = [];
  const observers = [];
  const longTasks = [];
  const shifts = [];
  const paints = [];
  let lcp = null;
  const t0 = now();

  const addDiag = (code) => {
    if (diagnostics.indexOf(code) === -1) diagnostics.push(code);
  };

  const addObserver = (type, handler, diagCode) => {
    try {
      const obs = new PerformanceObserver((list) => {
        try { handler(list.getEntries()); } catch (e) {}
      });
      obs.observe({ type: type, buffered: true });
      observers.push(obs);
      return true;
    } catch (e) {
      addDiag(diagCode);
      return false;
    }
  };

  caps.longtask = addObserver("longtask", (entries) => {
    for (const entry of entries) {
      if (longTasks.length >= 400) break;
      const attribution = [];
      const attrs = entry.attribution || [];
      for (const a of attrs.slice(0, 8)) {
        attribution.push({
          name: clip(a.name || "", 160),
          entry_type: clip(a.entryType || "", 60),
          container_type: clip(a.containerType || "", 60),
          container_src: clip(a.containerSrc || "", 300),
          container_id: clip(a.containerId || "", 120),
          container_name: clip(a.containerName || "", 120)
        });
      }
      longTasks.push({
        start_ms: round1(entry.startTime),
        dur_ms: round1(entry.duration),
        attribution: attribution
      });
    }
  }, "no_longtask_support");

  caps.layout_shift = addObserver("layout-shift", (entries) => {
    for (const entry of entries) {
      if (shifts.length >= 400) break;
      const sources = [];
      const srcs = entry.sources || [];
      for (const s of srcs.slice(0, 5)) {
        sources.push({
          element: describeNode(s.node),
          previous_rect: rectOf(s.previousRect),
          current_rect: rectOf(s.currentRect)
        });
      }
      shifts.push({
        start_ms: round1(entry.startTime),
        score: Math.round(Number(entry.value || 0) * 10000) / 10000,
        had_recent_input: !!entry.hadRecentInput,
        sources: sources
      });
    }
  }, "no_layout_shift_support");

  caps.lcp = addObserver("largest-contentful-paint", (entries) => {
    for (const entry of entries) {
      lcp = {
        start_ms: round1(entry.startTime),
        size: Number(entry.size || 0),
        element: describeNode(entry.element),
        url: clip(entry.url || "", 300)
      };
    }
  }, "no_lcp_support");

  caps.paint = addObserver("paint", (entries) => {
    for (const entry of entries) {
      paints.push({ name: clip(entry.name || "", 60), start_ms: round1(entry.startTime) });
    }
  }, "no_paint_support");

  const dump = () => {
    let navigation = null;
    try {
      const nav = performance.getEntriesByType("navigation")[0];
      if (nav) {
        navigation = {
          ttfb_ms: round1(nav.responseStart),
          dcl_ms: round1(nav.domContentLoadedEventEnd),
          load_ms: round1(nav.loadEventEnd),
          dom_interactive_ms: round1(nav.domInteractive),
          response_end_ms: round1(nav.responseEnd),
          transfer_kb: Math.round((Number(nav.transferSize || 0) / 1024) * 10) / 10
        };
      }
    } catch (e) { addDiag("no_navigation_timing"); }

    let resources = [];
    try {
      const entries = performance.getEntriesByType("resource") || [];
      const span = (a, b) => (a > 0 && b >= a) ? round1(b - a) : 0;
      resources = entries.map((entry) => ({
        url: clip(entry.name || "", 500),
        initiator: clip(entry.initiatorType || "", 60),
        start_ms: round1(entry.startTime),
        dur_ms: round1(entry.duration),
        transfer_bytes: Number(entry.transferSize || 0),
        encoded_bytes: Number(entry.encodedBodySize || 0),
        decoded_bytes: Number(entry.decodedBodySize || 0),
        render_blocking: entry.renderBlockingStatus ? clip(entry.renderBlockingStatus, 30) : null,
        dns_ms: span(entry.domainLookupStart, entry.domainLookupEnd),
        connect_ms: span(entry.connectStart, entry.connectEnd),
        tls_ms: (entry.secureConnectionStart > 0 && entry.connectEnd >= entry.secureConnectionStart)
          ? round1(entry.connectEnd - entry.secureConnectionStart) : 0,
        wait_ms: span(entry.requestStart, entry.responseStart),
        download_ms: span(entry.responseStart, entry.responseEnd),
        protocol: entry.nextHopProtocol ? clip(entry.nextHopProtocol, 30) : null,
        delivery_type: entry.deliveryType ? clip(entry.deliveryType, 30) : null
      }));
      resources.sort((a, b) => (b.dur_ms - a.dur_ms) || a.url.localeCompare(b.url));
      resources = resources.slice(0, 800);
    } catch (e) { addDiag("no_resource_timing"); }

    let paintList = paints.slice();
    if (!paintList.length) {
      try {
        paintList = performance.getEntriesByType("paint").map((entry) => ({
          name: clip(entry.name || "", 60), start_ms: round1(entry.startTime)
        }));
      } catch (e) {}
    }

    let memory = null;
    try {
      if (performance.memory) {
        memory = {
          used_bytes: Number(performance.memory.usedJSHeapSize || 0),
          total_bytes: Number(performance.memory.totalJSHeapSize || 0)
        };
      }
    } catch (e) {}

    return {
      version: 1,
      url: location.href,
      title: document.title || "",
      range_ms: round1(now()),
      observed_ms: round1(now() - t0),
      navigation: navigation,
      paint: paintList,
      lcp: lcp,
      long_tasks: longTasks.slice(0, 400),
      shifts: shifts.slice(0, 400),
      resources: resources,
      memory: memory,
      capabilities: caps,
      diagnostics: diagnostics.slice(0, 10)
    };
  };

  window.__selsnapPerf = {
    version: 1,
    t0: t0,
    dump: dump,
    _disconnect: () => {
      for (const obs of observers) {
        try { obs.disconnect(); } catch (e) {}
      }
    }
  };
  return { installed: true, capabilities: caps, diagnostics: diagnostics.slice(0, 10) };
})()
"""

_DETAIL_REF_RE = re.compile(r"^\[?([tnli])(\d+)\]?$", re.IGNORECASE)
_KIND_BY_PREFIX = {"t": "longtask", "n": "resource", "l": "shift", "i": "insight"}
_INSIGHT_ORDER = ("long_tasks", "layout_shifts", "slow_resources", "third_party", "large_dom")


def _num(value: Any, default: float | None = None) -> float | None:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _r1(value: Any) -> float | None:
    parsed = _num(value)
    return None if parsed is None else round(parsed, 1)


def _r2(value: Any) -> float | None:
    parsed = _num(value)
    return None if parsed is None else round(parsed, 2)


def _r3(value: Any) -> float | None:
    parsed = _num(value)
    return None if parsed is None else round(parsed, 3)


def _fmt(value: Any, digits: int = 1) -> str:
    parsed = _num(value)
    if parsed is None:
        return "n/a"
    text = f"{parsed:.{digits}f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _fmt_pct(value: float) -> str:
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{text}%"


def _pos_or_none(value: Any) -> float | None:
    parsed = _r1(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed


def _host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _registrable(host: str) -> str:
    parts = [part for part in (host or "").lower().split(".") if part]
    if len(parts) <= 2:
        return ".".join(parts)
    return ".".join(parts[-2:])


def _is_third_party(domain: str, page_domain: str) -> bool | None:
    if not domain or not page_domain:
        return None
    return _registrable(domain) != _registrable(page_domain)


def _dedupe(items: list[str], limit: int = 10) -> list[str]:
    out: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def normalize_cdp_metrics(raw_metrics: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw_metrics, dict):
        return {}

    def lookup(*names: str) -> Any:
        for name in names:
            if name in raw_metrics:
                return raw_metrics[name]
        return None

    out: dict[str, Any] = {}
    mapping_ms = (
        ("script_ms", ("scriptDuration", "ScriptDuration")),
        ("layout_ms", ("layoutDuration", "LayoutDuration")),
        ("recalc_style_ms", ("recalcStyleDuration", "RecalcStyleDuration")),
        ("task_ms", ("taskDuration", "TaskDuration")),
    )
    for dest, names in mapping_ms:
        value = _num(lookup(*names))
        if value is not None:
            out[dest] = round(value * 1000.0, 1)
    for dest, names in (
        ("js_heap_used_mb", ("JSHeapUsedSize", "jsHeapUsedSize")),
        ("js_heap_total_mb", ("JSHeapTotalSize", "jsHeapTotalSize")),
    ):
        value = _num(lookup(*names))
        if value is not None:
            out[dest] = round(value / 1048576.0, 1)
    for dest, names in (
        ("nodes", ("Nodes", "nodes")),
        ("documents", ("Documents", "documents")),
        ("event_listeners", ("JSEventListeners", "jsEventListeners")),
        ("layout_count", ("LayoutCount", "layoutCount")),
        ("recalc_style_count", ("RecalcStyleCount", "recalcStyleCount")),
    ):
        value = _num(lookup(*names))
        if value is not None:
            out[dest] = int(round(value))
    passthrough = (
        "script_ms",
        "layout_ms",
        "recalc_style_ms",
        "task_ms",
        "js_heap_used_mb",
        "js_heap_total_mb",
        "nodes",
        "documents",
        "event_listeners",
        "layout_count",
        "recalc_style_count",
    )
    for key in passthrough:
        if key not in out and key in raw_metrics:
            value = _num(raw_metrics.get(key))
            if value is not None:
                out[key] = round(value, 1) if key.endswith("_ms") or key.endswith("_mb") else int(round(value))
    return out


def _normalize_long_tasks(raw: Any) -> tuple[list[dict[str, Any]], bool]:
    items: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return items, False
    for entry in raw[:2000]:
        if not isinstance(entry, dict):
            continue
        dur = _r1(entry.get("dur_ms"))
        if dur is None:
            continue
        start = _r1(entry.get("start_ms")) or 0.0
        attribution = []
        for attr in (entry.get("attribution") or [])[:8]:
            if not isinstance(attr, dict):
                continue
            attribution.append(
                {
                    "name": str(attr.get("name") or "")[:160],
                    "entry_type": str(attr.get("entry_type") or "")[:60],
                    "container_type": str(attr.get("container_type") or "")[:60],
                    "container_src": str(attr.get("container_src") or "")[:300],
                    "container_id": str(attr.get("container_id") or "")[:120],
                    "container_name": str(attr.get("container_name") or "")[:120],
                }
            )
        items.append(
            {
                "start_ms": start,
                "dur_ms": dur,
                "blocking_ms": round(max(0.0, dur - 50.0), 1),
                "attribution": attribution,
            }
        )
    items.sort(
        key=lambda item: (
            -item["dur_ms"],
            item["start_ms"],
            (item["attribution"][0]["container_src"] if item["attribution"] else ""),
        )
    )
    truncated = len(items) > MAX_LONG_TASKS
    result = []
    for index, item in enumerate(items[:MAX_LONG_TASKS], start=1):
        result.append({"token": f"t{index}", **item})
    return result, truncated


def _normalize_resources(raw: Any, page_url: str) -> tuple[list[dict[str, Any]], bool]:
    page_host = _host_of(page_url)
    items: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return items, False
    for entry in raw[:2000]:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("url") or "")[:300]
        if not url:
            continue
        domain = _host_of(url)
        transfer = _num(entry.get("transfer_bytes"), 0.0) or 0.0
        encoded = _num(entry.get("encoded_bytes"), 0.0) or 0.0
        decoded = _num(entry.get("decoded_bytes"), 0.0) or 0.0
        items.append(
            {
                "url": url,
                "domain": domain,
                "initiator": str(entry.get("initiator") or "")[:60],
                "start_ms": _r1(entry.get("start_ms")) or 0.0,
                "dur_ms": _r1(entry.get("dur_ms")) or 0.0,
                "transfer_kb": round(transfer / 1024.0, 1),
                "encoded_kb": round(encoded / 1024.0, 1),
                "decoded_kb": round(decoded / 1024.0, 1),
                "third_party": _is_third_party(domain, page_host),
                "render_blocking": (
                    str(entry.get("render_blocking"))[:30]
                    if entry.get("render_blocking") is not None
                    else None
                ),
                "dns_ms": _r1(entry.get("dns_ms")) or 0.0,
                "connect_ms": _r1(entry.get("connect_ms")) or 0.0,
                "tls_ms": _r1(entry.get("tls_ms")) or 0.0,
                "wait_ms": _r1(entry.get("wait_ms")) or 0.0,
                "download_ms": _r1(entry.get("download_ms")) or 0.0,
                "protocol": (
                    str(entry.get("protocol"))[:30]
                    if entry.get("protocol") is not None
                    else None
                ),
                "delivery_type": (
                    str(entry.get("delivery_type"))[:30]
                    if entry.get("delivery_type") is not None
                    else None
                ),
            }
        )
    items.sort(key=lambda item: (-item["dur_ms"], item["url"]))
    truncated = len(items) > MAX_RESOURCES
    result = []
    for index, item in enumerate(items[:MAX_RESOURCES], start=1):
        result.append({"token": f"n{index}", **item})
    return result, truncated


def _normalize_shifts(raw: Any) -> tuple[list[dict[str, Any]], float, bool]:
    items: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return items, 0.0, False
    for entry in raw[:1000]:
        if not isinstance(entry, dict):
            continue
        score = _r3(entry.get("score")) or 0.0
        sources = []
        for source in (entry.get("sources") or [])[:5]:
            if not isinstance(source, dict):
                continue
            sources.append(
                {
                    "element": (str(source.get("element"))[:200] if source.get("element") else None),
                    "previous_rect": source.get("previous_rect"),
                    "current_rect": source.get("current_rect"),
                }
            )
        items.append(
            {
                "start_ms": _r1(entry.get("start_ms")) or 0.0,
                "score": score,
                "had_recent_input": bool(entry.get("had_recent_input")),
                "sources": sources,
            }
        )
    cls_total = round(
        sum(item["score"] for item in items if not item["had_recent_input"]), 3
    )
    items.sort(key=lambda item: (item["start_ms"], -item["score"]))
    truncated = len(items) > MAX_SHIFTS
    result = []
    for index, item in enumerate(items[:MAX_SHIFTS], start=1):
        result.append({"token": f"l{index}", **item})
    return result, cls_total, truncated


def _element_of_shift(shift: dict[str, Any]) -> str | None:
    for source in shift.get("sources") or []:
        element = source.get("element")
        if element:
            return element
    return None


def _container_src(task: dict[str, Any]) -> str:
    for attr in task.get("attribution") or []:
        if attr.get("container_src"):
            return attr["container_src"]
    for attr in task.get("attribution") or []:
        if attr.get("name"):
            return attr["name"]
    return "self"


def _build_insights(
    long_tasks: list[dict[str, Any]],
    resources: list[dict[str, Any]],
    shifts: list[dict[str, Any]],
    cls_total: float,
    runtime_metrics: dict[str, Any],
) -> list[dict[str, Any]]:
    raw_insights: list[dict[str, Any]] = []

    if long_tasks:
        total_blocking = round(sum(item["blocking_ms"] for item in long_tasks), 1)
        if total_blocking >= 50.0:
            evidence = [
                item["token"]
                for item in sorted(
                    long_tasks, key=lambda item: (-item["blocking_ms"], item["start_ms"])
                )[:5]
            ]
            top = next(item for item in long_tasks if item["token"] == evidence[0])
            raw_insights.append(
                {
                    "code": "long_tasks",
                    "title": "Long main-thread tasks",
                    "detail": (
                        f"{len(long_tasks)} long tasks, total blocking {_fmt(total_blocking)}ms; "
                        f"top {top['token']} ({_fmt(top['blocking_ms'])}ms)."
                    ),
                    "savings": None,
                    "evidence": evidence,
                }
            )

    counted_shifts = [item for item in shifts if not item.get("had_recent_input")]
    if counted_shifts:
        top_shift = max(counted_shifts, key=lambda item: (item["score"], -item["start_ms"]))
        evidence = [
            item["token"]
            for item in sorted(
                counted_shifts, key=lambda item: (-item["score"], item["start_ms"])
            )[:5]
        ]
        element = _element_of_shift(top_shift) or "n/a"
        raw_insights.append(
            {
                "code": "layout_shifts",
                "title": "Layout shifts",
                "detail": (
                    f"{len(counted_shifts)} shifts counted in CLS {cls_total:.3f}; "
                    f"top {top_shift['token']} ({top_shift['score']:.3f}) element={element}."
                ),
                "savings": None,
                "evidence": evidence,
            }
        )

    slow_resources = [
        item
        for item in resources
        if item["dur_ms"] >= 100.0 or item["transfer_kb"] >= 250.0
    ]
    if slow_resources:
        ordered = sorted(slow_resources, key=lambda item: (-item["dur_ms"], item["url"]))
        evidence = [item["token"] for item in ordered[:5]]
        parts = [
            f"{item['token']} {_fmt(item['dur_ms'])}ms/{_fmt(item['transfer_kb'])}KB {item['domain'] or 'n/a'}"
            for item in ordered[:3]
        ]
        raw_insights.append(
            {
                "code": "slow_resources",
                "title": "Slow or large resources",
                "detail": "Top resources: " + "; ".join(parts) + ".",
                "savings": None,
                "evidence": evidence,
            }
        )

    third_party = [item for item in resources if item.get("third_party") is True]
    if third_party:
        tp_total = round(sum(item["dur_ms"] for item in third_party), 1)
        if tp_total >= 100.0:
            ordered = sorted(third_party, key=lambda item: (-item["dur_ms"], item["url"]))
            evidence = [item["token"] for item in ordered[:5]]
            parts = [
                f"{item['token']} {_fmt(item['dur_ms'])}ms {item['domain'] or 'n/a'}"
                for item in ordered[:3]
            ]
            raw_insights.append(
                {
                    "code": "third_party",
                    "title": "Third-party cost",
                    "detail": (
                        f"{len(third_party)} third-party resources, total {_fmt(tp_total)}ms; "
                        + "; ".join(parts)
                        + "."
                    ),
                    "savings": None,
                    "evidence": evidence,
                }
            )

    nodes = _num(runtime_metrics.get("nodes"))
    if nodes is not None and nodes >= 1500:
        raw_insights.append(
            {
                "code": "large_dom",
                "title": "Large DOM",
                "detail": f"DOM has {int(round(nodes))} nodes (threshold 1500).",
                "savings": None,
                "evidence": [],
            }
        )

    order = {code: index for index, code in enumerate(_INSIGHT_ORDER)}
    raw_insights.sort(key=lambda item: order.get(item["code"], 99))
    result = []
    for index, item in enumerate(raw_insights, start=1):
        result.append({"token": f"i{index}", **item})
    return result


def build_recording(
    raw: dict[str, Any],
    *,
    mode: str,
    recording_id: str,
    created_at: str,
) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    url = str(raw.get("url") or "")[:300]
    title = str(raw.get("title") or "")[:200]
    caps_in = raw.get("capabilities") or {}
    capabilities = {
        "longtask": bool(caps_in.get("longtask")),
        "layout_shift": bool(caps_in.get("layout_shift")),
        "lcp": bool(caps_in.get("lcp")),
        "paint": bool(caps_in.get("paint")),
        "cdp_metrics": bool(caps_in.get("cdp_metrics")),
        "early_injection": bool(caps_in.get("early_injection")),
        "wait_timed_out": bool(caps_in.get("wait_timed_out")),
    }
    key_caps = (
        capabilities["longtask"],
        capabilities["layout_shift"],
        capabilities["lcp"],
        capabilities["paint"],
        capabilities["cdp_metrics"],
    )
    capabilities["partial"] = (
        not all(key_caps)
        or capabilities["wait_timed_out"]
        or (mode == "reload" and not capabilities["early_injection"])
    )

    diagnostics: list[str] = []
    if isinstance(raw.get("diagnostics"), list):
        diagnostics.extend(str(item)[:120] for item in raw["diagnostics"] if item)
    for cap_key, diag in (
        ("longtask", "no_longtask_support"),
        ("layout_shift", "no_layout_shift_support"),
        ("lcp", "no_lcp_support"),
        ("paint", "no_paint_support"),
        ("cdp_metrics", "cdp_metrics_unavailable"),
    ):
        if not capabilities[cap_key]:
            diagnostics.append(diag)
    if mode == "reload" and not capabilities["early_injection"]:
        diagnostics.append("early_injection_unavailable")
    if capabilities["wait_timed_out"]:
        diagnostics.append("wait_until_timeout")

    navigation = raw.get("navigation") if isinstance(raw.get("navigation"), dict) else {}
    paint_entries = raw.get("paint") if isinstance(raw.get("paint"), list) else []
    fcp_ms = None
    for entry in paint_entries:
        if isinstance(entry, dict) and entry.get("name") == "first-contentful-paint":
            fcp_ms = _r1(entry.get("start_ms"))
            break

    lcp_raw = raw.get("lcp") if isinstance(raw.get("lcp"), dict) else None
    lcp_ms = _r1(lcp_raw.get("start_ms")) if lcp_raw else None
    if lcp_ms is not None and lcp_ms <= 0:
        lcp_ms = None
    lcp_element = (
        str(lcp_raw.get("element"))[:200]
        if lcp_raw and lcp_raw.get("element")
        else None
    )

    long_tasks, truncated_lt = _normalize_long_tasks(raw.get("long_tasks"))
    resources, truncated_res = _normalize_resources(raw.get("resources"), url)
    shifts, cls_total, truncated_shifts = _normalize_shifts(raw.get("shifts"))

    runtime_metrics = normalize_cdp_metrics(raw.get("metrics") or {})
    memory = raw.get("memory") if isinstance(raw.get("memory"), dict) else None
    if memory:
        if "js_heap_used_mb" not in runtime_metrics and memory.get("used_bytes") is not None:
            runtime_metrics["js_heap_used_mb"] = round(
                (_num(memory.get("used_bytes"), 0.0) or 0.0) / 1048576.0, 1
            )
        if "js_heap_total_mb" not in runtime_metrics and memory.get("total_bytes") is not None:
            runtime_metrics["js_heap_total_mb"] = round(
                (_num(memory.get("total_bytes"), 0.0) or 0.0) / 1048576.0, 1
            )

    ttfb_ms = _pos_or_none(navigation.get("ttfb_ms"))
    dcl_ms = _pos_or_none(navigation.get("dcl_ms"))
    load_ms = _pos_or_none(navigation.get("load_ms"))
    range_ms = _r1(raw.get("range_ms"))
    if range_ms is None or range_ms <= 0:
        candidates = [value for value in (lcp_ms, load_ms, fcp_ms, 0.0) if value is not None]
        range_ms = round(max(candidates), 1)

    insights = _build_insights(long_tasks, resources, shifts, cls_total, runtime_metrics)
    truncated = {
        "long_tasks": truncated_lt,
        "resources": truncated_res,
        "shifts": truncated_shifts,
    }
    if any(truncated.values()):
        diagnostics.append("items_truncated")

    return {
        "recording_id": recording_id,
        "created_at": created_at,
        "mode": mode,
        "url": url,
        "title": title,
        "range_ms": range_ms,
        "vitals": {
            "fcp_ms": fcp_ms,
            "lcp_ms": lcp_ms,
            "lcp_element": lcp_element,
            "cls": cls_total,
            "ttfb_ms": ttfb_ms,
            "dom_content_loaded_ms": dcl_ms,
            "load_ms": load_ms,
        },
        "runtime_metrics": runtime_metrics,
        "counts": {
            "long_tasks": len(long_tasks),
            "resources": len(resources),
            "shifts": len(shifts),
            "insights": len(insights),
        },
        "long_tasks": long_tasks,
        "resources": resources,
        "shifts": shifts,
        "insights": insights,
        "capabilities": capabilities,
        "truncated": truncated,
        "diagnostics": _dedupe(diagnostics),
    }


def _on_off(value: bool) -> str:
    return "on" if value else "off"


def render_summary(rec: dict[str, Any]) -> str:
    vitals = rec.get("vitals") or {}
    counts = rec.get("counts") or {}
    caps = rec.get("capabilities") or {}
    runtime = rec.get("runtime_metrics") or {}
    long_tasks = rec.get("long_tasks") or []
    resources = rec.get("resources") or []
    shifts = rec.get("shifts") or []
    insights = rec.get("insights") or []

    lines = [
        f"recording {rec.get('recording_id')} [{rec.get('mode')}] {rec.get('url') or 'n/a'} "
        f"(range={_fmt(rec.get('range_ms'))}ms)"
    ]
    lines.append(
        "vitals: "
        f"fcp={_fmt(vitals.get('fcp_ms'))}ms "
        f"lcp={_fmt(vitals.get('lcp_ms'))}ms "
        f"element={vitals.get('lcp_element') or 'n/a'} "
        f"cls={_fmt(vitals.get('cls'), 3)} "
        f"ttfb={_fmt(vitals.get('ttfb_ms'))}ms "
        f"dcl={_fmt(vitals.get('dom_content_loaded_ms'))}ms "
        f"load={_fmt(vitals.get('load_ms'))}ms"
    )
    if runtime:
        runtime_parts = []
        for key in (
            "script_ms",
            "layout_ms",
            "recalc_style_ms",
            "task_ms",
            "nodes",
            "event_listeners",
            "js_heap_used_mb",
        ):
            if key in runtime:
                unit = "ms" if key.endswith("_ms") else ("MB" if key.endswith("_mb") else "")
                runtime_parts.append(f"{key[:-3] if key.endswith('_ms') else key}={_fmt(runtime[key])}{unit}")
        lines.append("runtime: " + " ".join(runtime_parts))
    else:
        lines.append("runtime: n/a")

    range_ms = _num(rec.get("range_ms"), 0.0) or 0.0
    lt_total = round(sum(item["dur_ms"] for item in long_tasks), 1)
    lt_blocking = round(sum(item["blocking_ms"] for item in long_tasks), 1)
    top_lt = long_tasks[0] if long_tasks else None
    lines.append(
        f"long tasks: count={counts.get('long_tasks', 0)} total={_fmt(lt_total)}ms "
        f"blocking={_fmt(lt_blocking)}ms "
        + (
            f"top={top_lt['token']} {_fmt(top_lt['dur_ms'])}ms src={_container_src(top_lt)}"
            if top_lt
            else "top=n/a"
        )
    )

    total_transfer = round(sum(item["transfer_kb"] for item in resources), 1)
    tp_resources = [item for item in resources if item.get("third_party") is True]
    tp_transfer = round(sum(item["transfer_kb"] for item in tp_resources), 1)
    tp_pct = _fmt_pct(tp_transfer / total_transfer * 100.0) if total_transfer > 0 else "0%"
    lines.append(
        f"resources: count={counts.get('resources', 0)} total={_fmt(total_transfer)}KB "
        f"third_party={_fmt(tp_transfer)}KB({tp_pct})"
    )
    top_res = resources[:3]
    lines.append(
        "top resources: "
        + (
            "; ".join(
                f"{item['token']} {_fmt(item['dur_ms'])}ms/{_fmt(item['transfer_kb'])}KB {item['domain'] or 'n/a'}"
                for item in top_res
            )
            if top_res
            else "n/a"
        )
    )

    counted_shifts = [item for item in shifts if not item.get("had_recent_input")]
    top_shift = (
        max(counted_shifts, key=lambda item: (item["score"], -item["start_ms"]))
        if counted_shifts
        else None
    )
    lines.append(
        f"shifts: count={counts.get('shifts', 0)} cls={_fmt(vitals.get('cls'), 3)} "
        + (
            f"top={top_shift['token']} {_fmt(top_shift['score'], 3)} "
            f"element={_element_of_shift(top_shift) or 'n/a'}"
            if top_shift
            else "top=n/a"
        )
    )
    if insights:
        lines.append("insights:")
        for item in insights:
            lines.append(f"  [{item['token']}] {item['title']}: {item['detail']}")
    else:
        lines.append("insights: n/a")

    lines.append(
        "capabilities: "
        f"early_injection={_on_off(bool(caps.get('early_injection')))} "
        f"cdp_metrics={_on_off(bool(caps.get('cdp_metrics')))} "
        f"longtask={_on_off(bool(caps.get('longtask')))} "
        f"layout_shift={_on_off(bool(caps.get('layout_shift')))} "
        f"lcp={_on_off(bool(caps.get('lcp')))} "
        f"partial={_on_off(bool(caps.get('partial')))}"
    )
    if rec.get("diagnostics"):
        lines.append("diagnostics: " + ", ".join(rec["diagnostics"]))
    return "\n".join(lines)


def summary_payload(rec: dict[str, Any]) -> dict[str, Any]:
    counts = rec.get("counts") or {}
    caps = rec.get("capabilities") or {}
    long_tasks = rec.get("long_tasks") or []
    resources = rec.get("resources") or []
    shifts = rec.get("shifts") or []
    counted_shifts = [item for item in shifts if not item.get("had_recent_input")]
    top_shifts = sorted(
        counted_shifts, key=lambda item: (-item["score"], item["start_ms"])
    )[:3]
    return {
        "recording_id": rec.get("recording_id"),
        "mode": rec.get("mode"),
        "created_at": rec.get("created_at"),
        "url": rec.get("url"),
        "title": rec.get("title"),
        "range_ms": rec.get("range_ms"),
        "summary": render_summary(rec),
        "vitals": rec.get("vitals"),
        "runtime_metrics": rec.get("runtime_metrics"),
        "counts": counts,
        "capabilities": caps,
        "truncated": rec.get("truncated"),
        "diagnostics": rec.get("diagnostics"),
        "top_long_tasks": [
            {
                "token": item["token"],
                "start_ms": item["start_ms"],
                "dur_ms": item["dur_ms"],
                "blocking_ms": item["blocking_ms"],
                "container_src": _container_src(item),
            }
            for item in long_tasks[:3]
        ],
        "top_resources": [
            {
                "token": item["token"],
                "url": item["url"],
                "domain": item["domain"],
                "dur_ms": item["dur_ms"],
                "transfer_kb": item["transfer_kb"],
                "third_party": item["third_party"],
            }
            for item in resources[:3]
        ],
        "shifts": {
            "count": counts.get("shifts", 0),
            "cls": rec.get("vitals", {}).get("cls"),
            "items": [
                {
                    "token": item["token"],
                    "start_ms": item["start_ms"],
                    "score": item["score"],
                    "had_recent_input": item.get("had_recent_input"),
                    "element": _element_of_shift(item),
                }
                for item in top_shifts
            ],
        },
        "insights": rec.get("insights") or [],
        "hint": (
            "用 performance_items 按 token 列表查看长任务/资源/偏移/insight；"
            "performance_detail(ref) 下钻；performance_diff(before, after) 做前后对比。"
        ),
    }


def _validate_items_args(
    kind: str,
    sort: str,
    limit: int,
    min_ms: float | None,
    url_contains: str | None,
    third_party: bool | None,
) -> tuple[str, str, int, float | None, str | None, bool | None]:
    kind_value = (kind or "longtask").strip().lower()
    if kind_value not in ("longtask", "resource", "shift", "insight"):
        raise ToolError(
            "invalid_argument",
            f"未知的 kind：{kind}",
            hint="longtask / resource / shift / insight",
        )
    sort_value = (sort or "duration").strip().lower()
    if sort_value not in ("duration", "start"):
        raise ToolError("invalid_argument", f"未知的 sort：{sort}", hint="duration / start")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ToolError("invalid_argument", "limit 必须是 1..100 的整数")
    min_value = None
    if min_ms is not None:
        if isinstance(min_ms, bool) or not isinstance(min_ms, (int, float)) or min_ms < 0:
            raise ToolError("invalid_argument", "min_ms 必须是非负数字")
        min_value = float(min_ms)
    url_value = None
    if url_contains is not None:
        if not isinstance(url_contains, str) or not url_contains.strip():
            raise ToolError("invalid_argument", "url_contains 必须是非空字符串")
        url_value = url_contains.strip().lower()
    third_value = None
    if third_party is not None:
        if not isinstance(third_party, bool):
            raise ToolError("invalid_argument", "third_party 必须是布尔值")
        third_value = third_party
    return kind_value, sort_value, limit, min_value, url_value, third_value


def query_items(
    rec: dict[str, Any],
    *,
    kind: str = "longtask",
    sort: str = "duration",
    limit: int = 20,
    min_ms: float | None = None,
    url_contains: str | None = None,
    third_party: bool | None = None,
) -> dict[str, Any]:
    kind, sort, limit, min_ms, url_contains, third_party = _validate_items_args(
        kind, sort, limit, min_ms, url_contains, third_party
    )
    matched: list[dict[str, Any]]
    if kind == "longtask":
        matched = [
            {
                "token": item["token"],
                "start_ms": item["start_ms"],
                "dur_ms": item["dur_ms"],
                "blocking_ms": item["blocking_ms"],
                "container_src": _container_src(item),
            }
            for item in rec.get("long_tasks") or []
        ]
        if min_ms is not None:
            matched = [item for item in matched if item["dur_ms"] >= min_ms]
        if sort == "duration":
            matched.sort(key=lambda item: (-item["dur_ms"], item["token"]))
        else:
            matched.sort(key=lambda item: (item["start_ms"], item["token"]))
    elif kind == "resource":
        matched = [
            {
                "token": item["token"],
                "url": item["url"],
                "domain": item["domain"],
                "initiator": item["initiator"],
                "start_ms": item["start_ms"],
                "dur_ms": item["dur_ms"],
                "transfer_kb": item["transfer_kb"],
                "third_party": item["third_party"],
                "render_blocking": item.get("render_blocking"),
                "wait_ms": item.get("wait_ms", 0.0),
                "download_ms": item.get("download_ms", 0.0),
            }
            for item in rec.get("resources") or []
        ]
        if min_ms is not None:
            matched = [item for item in matched if item["dur_ms"] >= min_ms]
        if url_contains is not None:
            matched = [item for item in matched if url_contains in item["url"].lower()]
        if third_party is not None:
            matched = [item for item in matched if item["third_party"] is third_party]
        if sort == "duration":
            matched.sort(key=lambda item: (-item["dur_ms"], item["url"]))
        else:
            matched.sort(key=lambda item: (item["start_ms"], item["url"]))
    elif kind == "shift":
        matched = [
            {
                "token": item["token"],
                "start_ms": item["start_ms"],
                "score": item["score"],
                "had_recent_input": item.get("had_recent_input"),
                "element": _element_of_shift(item),
            }
            for item in rec.get("shifts") or []
        ]
        if min_ms is not None:
            matched = [item for item in matched if item["score"] * 1000.0 >= min_ms]
        if sort == "duration":
            matched.sort(key=lambda item: (-item["score"], item["start_ms"], item["token"]))
        else:
            matched.sort(key=lambda item: (item["start_ms"], item["token"]))
    else:
        matched = [
            {
                "token": item["token"],
                "code": item["code"],
                "title": item["title"],
                "detail": item["detail"],
                "savings": item.get("savings"),
                "evidence": item.get("evidence") or [],
            }
            for item in rec.get("insights") or []
        ]
        matched.sort(key=lambda item: int(item["token"][1:]))

    total = len(matched)
    items = matched[:limit]
    return {
        "kind": kind,
        "sort": sort,
        "limit": limit,
        "total_matched": total,
        "count": len(items),
        "truncated": total > len(items),
        "items": items,
    }


def normalize_ref(ref: str) -> str:
    value = str(ref or "").strip()
    match = _DETAIL_REF_RE.match(value)
    if not match:
        raise ToolError(
            "invalid_argument",
            f"无效的 performance token：{ref!r}",
            hint="token 形如 t12 / n3 / l1 / i2，来自 performance_summary 或 performance_items",
        )
    return f"{match.group(1).lower()}{int(match.group(2))}"


def _find_by_token(rec: dict[str, Any], prefix: str, token: str) -> tuple[str, dict[str, Any] | None]:
    key = {
        "t": "long_tasks",
        "n": "resources",
        "l": "shifts",
        "i": "insights",
    }[prefix]
    for item in rec.get(key) or []:
        if item.get("token") == token:
            return key, item
    return key, None


def detail(rec: dict[str, Any], ref: str) -> dict[str, Any]:
    token = normalize_ref(ref)
    prefix = token[0]
    kind = _KIND_BY_PREFIX[prefix]
    key, item = _find_by_token(rec, prefix, token)
    if item is None:
        raise ToolError(
            "stale_ref",
            f"recording {rec.get('recording_id')} 中不存在 token {token}",
            hint="重新调用 performance_summary 或 performance_items 获取当前 recording 的 token",
            details={
                "recording_id": rec.get("recording_id"),
                "ref": token,
                "available": {
                    "long_tasks": len(rec.get("long_tasks") or []),
                    "resources": len(rec.get("resources") or []),
                    "shifts": len(rec.get("shifts") or []),
                    "insights": len(rec.get("insights") or []),
                },
            },
        )
    enriched: dict[str, Any] = {
        "token": token,
        **{k: v for k, v in item.items() if k != "token"},
    }
    range_ms = _num(rec.get("range_ms"), 0.0) or 0.0
    if kind == "longtask":
        enriched["end_ms"] = round(item["start_ms"] + item["dur_ms"], 1)
        enriched["share_of_range_pct"] = (
            round(item["dur_ms"] / range_ms * 100.0, 1) if range_ms > 0 else None
        )
        enriched["container_src"] = _container_src(item)
    elif kind == "resource":
        enriched["end_ms"] = round(item["start_ms"] + item["dur_ms"], 1)
        enriched["share_of_range_pct"] = (
            round(item["dur_ms"] / range_ms * 100.0, 1) if range_ms > 0 else None
        )
    elif kind == "shift":
        enriched["element"] = _element_of_shift(item)

    related = [
        {"token": insight["token"], "code": insight["code"], "title": insight["title"]}
        for insight in rec.get("insights") or []
        if token in (insight.get("evidence") or [])
    ]
    result: dict[str, Any] = {
        "recording_id": rec.get("recording_id"),
        "token": token,
        "kind": kind,
        "item": enriched,
        "related_insights": related,
    }
    if kind == "insight":
        evidence_items: list[dict[str, Any]] = []
        for evidence_token in item.get("evidence") or []:
            if not evidence_token or evidence_token[0] not in _KIND_BY_PREFIX:
                continue
            prefix_ev = evidence_token[0]
            _, ev_item = _find_by_token(rec, prefix_ev, evidence_token)
            if ev_item is None:
                continue
            summary: dict[str, Any] = {"token": evidence_token, "kind": _KIND_BY_PREFIX[prefix_ev]}
            if "dur_ms" in ev_item:
                summary["dur_ms"] = ev_item["dur_ms"]
            if "blocking_ms" in ev_item:
                summary["blocking_ms"] = ev_item["blocking_ms"]
            if "url" in ev_item:
                summary["url"] = ev_item["url"]
            if "score" in ev_item:
                summary["score"] = ev_item["score"]
            if "start_ms" in ev_item:
                summary["start_ms"] = ev_item["start_ms"]
            evidence_items.append(summary)
        result["evidence_items"] = evidence_items
    return result


def _delta(before: Any, after: Any, digits: int = 1) -> dict[str, Any]:
    b = _num(before)
    a = _num(after)
    delta = round(a - b, digits) if a is not None and b is not None else None
    return {"before": before, "after": after, "delta": delta}


def _scalar_changed(entry: dict[str, Any], threshold: float = 1.0) -> bool:
    delta = entry.get("delta")
    return delta is not None and abs(delta) > threshold


def _resource_map(resources: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for item in resources:
        url = item.get("url") or ""
        if url and url not in out:
            out[url] = item
    return out


def diff_recordings(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    vitals_b = before.get("vitals") or {}
    vitals_a = after.get("vitals") or {}
    vitals = {
        key: _delta(vitals_b.get(key), vitals_a.get(key), 3 if key == "cls" else 1)
        for key in ("fcp_ms", "lcp_ms", "cls", "ttfb_ms", "load_ms")
    }
    runtime_b = before.get("runtime_metrics") or {}
    runtime_a = after.get("runtime_metrics") or {}
    runtime: dict[str, Any] = {}
    for key in sorted(set(runtime_b) | set(runtime_a)):
        digits = 2 if key.endswith("_mb") else 1
        runtime[key] = _delta(runtime_b.get(key), runtime_a.get(key), digits)

    lt_b = before.get("long_tasks") or []
    lt_a = after.get("long_tasks") or []
    long_tasks = {
        "count": _delta(len(lt_b), len(lt_a), 0),
        "total_ms": _delta(
            round(sum(item["dur_ms"] for item in lt_b), 1),
            round(sum(item["dur_ms"] for item in lt_a), 1),
            1,
        ),
        "total_blocking_ms": _delta(
            round(sum(item["blocking_ms"] for item in lt_b), 1),
            round(sum(item["blocking_ms"] for item in lt_a), 1),
            1,
        ),
    }

    res_b = before.get("resources") or []
    res_a = after.get("resources") or []
    map_b = _resource_map(res_b)
    map_a = _resource_map(res_a)
    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    for url in sorted(set(map_b) & set(map_a)):
        item_b = map_b[url]
        item_a = map_a[url]
        delta_dur = round(item_a["dur_ms"] - item_b["dur_ms"], 1)
        delta_transfer = round(item_a["transfer_kb"] - item_b["transfer_kb"], 1)
        if delta_dur == 0 and abs(delta_transfer) < 0.05:
            continue
        entry = {
            "url": url[:300],
            "before_token": item_b["token"],
            "after_token": item_a["token"],
            "delta_dur_ms": delta_dur,
            "delta_transfer_kb": delta_transfer,
        }
        if delta_dur > 0:
            regressions.append(entry)
        elif delta_dur < 0:
            improvements.append(entry)
    regressions.sort(key=lambda item: (-item["delta_dur_ms"], item["url"]))
    improvements.sort(key=lambda item: (item["delta_dur_ms"], item["url"]))
    added = [
        {
            "url": item["url"],
            "token": item["token"],
            "dur_ms": item["dur_ms"],
            "transfer_kb": item["transfer_kb"],
        }
        for item in res_a
        if item["url"] not in map_b
    ][:5]
    removed = [
        {
            "url": item["url"],
            "token": item["token"],
            "dur_ms": item["dur_ms"],
            "transfer_kb": item["transfer_kb"],
        }
        for item in res_b
        if item["url"] not in map_a
    ][:5]
    resources = {
        "count": _delta(len(res_b), len(res_a), 0),
        "total_transfer_kb": _delta(
            round(sum(item["transfer_kb"] for item in res_b), 1),
            round(sum(item["transfer_kb"] for item in res_a), 1),
            1,
        ),
        "regressions": regressions[:5],
        "improvements": improvements[:5],
        "added": added,
        "removed": removed,
    }

    shifts_b = before.get("shifts") or []
    shifts_a = after.get("shifts") or []
    shifts = {
        "count": _delta(len(shifts_b), len(shifts_a), 0),
        "cls": _delta(
            vitals_b.get("cls"), vitals_a.get("cls"), 3
        ),
    }
    insights_b = before.get("insights") or []
    insights_a = after.get("insights") or []
    codes_b = {item["code"] for item in insights_b}
    codes_a = {item["code"] for item in insights_a}
    insights = {
        "added": sorted(codes_a - codes_b),
        "removed": sorted(codes_b - codes_a),
    }

    changed = False
    thresholds_vitals = {"cls": 0.001}
    for key, entry in vitals.items():
        if _scalar_changed(entry, thresholds_vitals.get(key, 1.0)):
            changed = True
    for entry in runtime.values():
        if entry.get("delta") is not None and abs(entry["delta"]) > 1.0:
            changed = True
    for group_key in ("count", "total_ms", "total_blocking_ms"):
        if _scalar_changed(long_tasks[group_key], 1.0 if group_key != "count" else 0.0):
            changed = True
    if _scalar_changed(resources["count"], 0.0) or _scalar_changed(resources["total_transfer_kb"], 1.0):
        changed = True
    for list_key in ("regressions", "improvements", "added", "removed"):
        if resources[list_key]:
            changed = True
    if _scalar_changed(shifts["count"], 0.0) or _scalar_changed(shifts["cls"], 0.001):
        changed = True
    if insights["added"] or insights["removed"]:
        changed = True

    summary_lines = [
        f"diff {before.get('recording_id')} -> {after.get('recording_id')}: changed={'true' if changed else 'false'}",
        "vitals: "
        + " ".join(
            f"{key}={_fmt(vitals[key]['before'], 3 if key == 'cls' else 1)}->"
            f"{_fmt(vitals[key]['after'], 3 if key == 'cls' else 1)} "
            f"(delta {_fmt(vitals[key]['delta'], 3 if key == 'cls' else 1)})"
            for key in ("fcp_ms", "lcp_ms", "cls", "ttfb_ms", "load_ms")
        ),
        "long tasks: "
        f"count {long_tasks['count']['before']}->{long_tasks['count']['after']} "
        f"total {_fmt(long_tasks['total_ms']['before'])}->{_fmt(long_tasks['total_ms']['after'])}ms "
        f"blocking {_fmt(long_tasks['total_blocking_ms']['before'])}->{_fmt(long_tasks['total_blocking_ms']['after'])}ms",
        "resources: "
        f"count {_fmt(resources['count']['before'])}->{_fmt(resources['count']['after'])} "
        f"transfer {_fmt(resources['total_transfer_kb']['before'])}->{_fmt(resources['total_transfer_kb']['after'])}KB",
    ]
    if resources["regressions"]:
        summary_lines.append("regressions:")
        for item in resources["regressions"]:
            summary_lines.append(
                f"  {item['before_token']}->{item['after_token']} {item['delta_dur_ms']:+.1f}ms "
                f"{item['delta_transfer_kb']:+.1f}KB {item['url']}"
            )
    if resources["improvements"]:
        summary_lines.append("improvements:")
        for item in resources["improvements"]:
            summary_lines.append(
                f"  {item['before_token']}->{item['after_token']} {item['delta_dur_ms']:+.1f}ms "
                f"{item['delta_transfer_kb']:+.1f}KB {item['url']}"
            )
    if insights["added"] or insights["removed"]:
        summary_lines.append(
            f"insights: added={','.join(insights['added']) or '-'} removed={','.join(insights['removed']) or '-'}"
        )
    return {
        "before": before.get("recording_id"),
        "after": after.get("recording_id"),
        "changed": changed,
        "vitals": vitals,
        "runtime_metrics": runtime,
        "long_tasks": long_tasks,
        "resources": resources,
        "shifts": shifts,
        "insights": insights,
        "summary": "\n".join(summary_lines),
    }


def query_network_timing(
    rec: dict[str, Any],
    *,
    url_contains: str | None = None,
    limit: int = 20,
    sort: str = "duration",
    min_ms: float | None = None,
    third_party: bool | None = None,
) -> dict[str, Any]:
    sort_value = (sort or "duration").strip().lower()
    if sort_value not in ("duration", "start", "wait", "download"):
        raise ToolError(
            "invalid_argument",
            f"未知的 sort：{sort}",
            hint="duration / start / wait / download",
        )
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ToolError("invalid_argument", "limit 必须是 1..100 的整数")
    min_value = None
    if min_ms is not None:
        if isinstance(min_ms, bool) or not isinstance(min_ms, (int, float)) or min_ms < 0:
            raise ToolError("invalid_argument", "min_ms 必须是非负数字")
        min_value = float(min_ms)
    url_value = None
    if url_contains is not None:
        if not isinstance(url_contains, str) or not url_contains.strip():
            raise ToolError("invalid_argument", "url_contains 必须是非空字符串")
        url_value = url_contains.strip().lower()
    third_value = None
    if third_party is not None:
        if not isinstance(third_party, bool):
            raise ToolError("invalid_argument", "third_party 必须是布尔值")
        third_value = third_party

    items: list[dict[str, Any]] = []
    for item in rec.get("resources") or []:
        if min_value is not None and item["dur_ms"] < min_value:
            continue
        if url_value is not None and url_value not in item["url"].lower():
            continue
        if third_value is not None and item["third_party"] is not third_value:
            continue
        items.append(
            {
                "token": item["token"],
                "url": item["url"],
                "domain": item["domain"],
                "initiator": item["initiator"],
                "start_ms": item["start_ms"],
                "dur_ms": item["dur_ms"],
                "transfer_kb": item["transfer_kb"],
                "encoded_kb": item["encoded_kb"],
                "decoded_kb": item["decoded_kb"],
                "third_party": item["third_party"],
                "render_blocking": item.get("render_blocking"),
                "dns_ms": item.get("dns_ms", 0.0),
                "connect_ms": item.get("connect_ms", 0.0),
                "tls_ms": item.get("tls_ms", 0.0),
                "wait_ms": item.get("wait_ms", 0.0),
                "download_ms": item.get("download_ms", 0.0),
                "protocol": item.get("protocol"),
                "delivery_type": item.get("delivery_type"),
            }
        )
    if sort_value == "duration":
        items.sort(key=lambda item: (-item["dur_ms"], item["url"]))
    elif sort_value == "start":
        items.sort(key=lambda item: (item["start_ms"], item["url"]))
    elif sort_value == "wait":
        items.sort(key=lambda item: (-item["wait_ms"], -item["dur_ms"], item["url"]))
    else:
        items.sort(key=lambda item: (-item["download_ms"], -item["dur_ms"], item["url"]))
    total = len(items)
    out = items[:limit]
    return {
        "sort": sort_value,
        "limit": limit,
        "total_matched": total,
        "count": len(out),
        "truncated": total > len(out),
        "items": out,
    }


_FONT_FILES = {
    "ui": (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"),
    "bold": (r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
    "mono": (r"C:\Windows\Fonts\consola.ttf", r"C:\Windows\Fonts\cour.ttf"),
    "monobold": (r"C:\Windows\Fonts\consolab.ttf", r"C:\Windows\Fonts\courbd.ttf"),
}
_FONT_CACHE: dict[tuple[str, int], Any] = {}

_VIEW_THEMES = {
    "llm": {
        "bg": (247, 249, 252),
        "panel": (255, 255, 255),
        "border": (208, 213, 221),
        "text": (17, 24, 39),
        "muted": (75, 85, 99),
        "chip": (241, 245, 249),
        "longtask": (217, 119, 6),
        "resource": (37, 99, 235),
        "shift": (124, 58, 237),
        "insight": (5, 150, 105),
        "title_size": 26,
        "section_size": 19,
        "body_size": 15,
        "small_size": 13,
        "row_h": 34,
    },
    "devtools": {
        "bg": (30, 32, 36),
        "panel": (38, 41, 47),
        "border": (62, 66, 74),
        "text": (230, 232, 236),
        "muted": (163, 169, 180),
        "chip": (48, 52, 59),
        "longtask": (242, 180, 50),
        "resource": (92, 156, 255),
        "shift": (170, 120, 255),
        "insight": (80, 200, 140),
        "title_size": 21,
        "section_size": 15,
        "body_size": 13,
        "small_size": 11,
        "row_h": 26,
    },
}


def _font(kind: str, size: int):
    key = (kind, size)
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    from PIL import ImageFont

    font = None
    for path in _FONT_FILES.get(kind, ()):
        try:
            font = ImageFont.truetype(path, size)
            break
        except Exception:
            continue
    if font is None:
        try:
            font = ImageFont.load_default(size=size)
        except Exception:
            font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _text_w(font: Any, text: str) -> float:
    try:
        return float(font.getlength(text))
    except Exception:
        try:
            return float(font.getsize(text)[0])
        except Exception:
            return float(len(text) * 7)


def _wrap_text(text: str, font: Any, max_width: float) -> list[str]:
    lines: list[str] = []
    for paragraph in str(text or "").splitlines() or [""]:
        current = ""
        for word in paragraph.split():
            candidate = word if not current else current + " " + word
            if _text_w(font, candidate) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            if _text_w(font, word) <= max_width:
                current = word
                continue
            chunk = ""
            for char in word:
                if chunk and _text_w(font, chunk + char) > max_width:
                    lines.append(chunk)
                    chunk = char
                else:
                    chunk += char
            current = chunk
        if current:
            lines.append(current)
    return lines or [""]


def _fit_text(text: str, font: Any, max_width: float) -> str:
    value = str(text or "")
    if _text_w(font, value) <= max_width:
        return value
    while value and _text_w(font, value + "…") > max_width:
        value = value[:-1]
    return value + "…" if value else "…"


def render_performance_view(
    rec: dict[str, Any],
    style: str = "llm",
) -> tuple[bytes, dict[str, Any]]:
    import hashlib
    import io

    from PIL import Image, ImageDraw

    style_value = (style or "llm").strip().lower()
    if style_value not in _VIEW_THEMES:
        raise ToolError(
            "invalid_argument", f"未知的 style：{style}", hint="llm / devtools"
        )
    theme = _VIEW_THEMES[style_value]
    W = 1600
    pad = 24
    gap = 12
    panel_w = W - 2 * pad
    title_font = _font("bold", theme["title_size"])
    url_font = _font("mono", theme["body_size"])
    meta_font = _font("mono", theme["small_size"])
    section_font = _font("bold", theme["section_size"])
    body_font = _font("ui", theme["body_size"])
    mono_font = _font("mono", theme["body_size"])
    small_font = _font("mono", theme["small_size"])
    bold_mono = _font("monobold", theme["body_size"])

    vitals = rec.get("vitals") or {}
    caps = rec.get("capabilities") or {}
    runtime = rec.get("runtime_metrics") or {}
    counts = rec.get("counts") or {}
    long_tasks = rec.get("long_tasks") or []
    resources = rec.get("resources") or []
    shifts = rec.get("shifts") or []
    insights = rec.get("insights") or []

    header_h = 170 if style_value == "llm" else 150
    row_h = theme["row_h"]

    if style_value == "llm":
        lt_rows = long_tasks[:12]
    else:
        lt_rows = sorted(long_tasks, key=lambda item: (item["start_ms"], item["token"]))[:12]
    lt_h = 46 + max(1, len(lt_rows)) * row_h + 10

    if style_value == "llm":
        res_rows = resources[:10]
    else:
        res_rows = sorted(resources, key=lambda item: (item["start_ms"], item["url"]))[:10]
    res_row_h = row_h - 6 if style_value == "llm" else row_h - 4
    res_h = 46 + max(1, len(res_rows)) * res_row_h + 10

    shift_rows = sorted(shifts, key=lambda item: (-item["score"], item["start_ms"]))[:5]
    shift_h = 46 + max(1, len(shift_rows)) * res_row_h + 10

    insight_font = _font("ui", theme["body_size"])
    insight_line_h = theme["body_size"] + 6
    insight_wrapped = [
        _wrap_text(item.get("detail") or "", insight_font, panel_w - 48)
        for item in insights
    ]
    insight_h = 46 + max(
        1,
        sum(24 + len(lines) * insight_line_h + 8 for lines in insight_wrapped),
    ) + 8

    footer_h = 28
    H = (
        pad
        + header_h
        + gap
        + lt_h
        + gap
        + res_h
        + gap
        + shift_h
        + gap
        + insight_h
        + gap
        + footer_h
        + pad
    )
    img = Image.new("RGB", (W, H), theme["bg"])
    draw = ImageDraw.Draw(img)

    def panel(x0: float, y0: float, x1: float, y1: float) -> None:
        draw.rounded_rectangle(
            [x0, y0, x1, y1], radius=8, fill=theme["panel"], outline=theme["border"], width=1
        )

    def put(x: float, y: float, text: str, font: Any, fill: Any) -> None:
        draw.text((x, y), text, font=font, fill=fill)

    def put_right(right_x: float, y: float, text: str, font: Any, fill: Any) -> None:
        draw.text((right_x - _text_w(font, text), y), text, font=font, fill=fill)

    # Header
    y = pad
    panel(pad, y, W - pad, y + header_h)
    put(pad + 20, y + 14, _fit_text(f"Performance recording {rec.get('recording_id')} [{rec.get('mode')}]", title_font, panel_w - 220), title_font, theme["text"])
    put_right(W - pad - 20, y + 18, f"range={_fmt(rec.get('range_ms'))}ms", mono_font, theme["muted"])
    put(pad + 20, y + 52, _fit_text(f"{rec.get('title') or ''} — {rec.get('url') or 'n/a'}", url_font, panel_w - 40), url_font, theme["muted"])
    chips = [
        f"fcp={_fmt(vitals.get('fcp_ms'))}ms",
        f"lcp={_fmt(vitals.get('lcp_ms'))}ms",
        f"cls={_fmt(vitals.get('cls'), 3)}",
        f"ttfb={_fmt(vitals.get('ttfb_ms'))}ms",
        f"dcl={_fmt(vitals.get('dom_content_loaded_ms'))}ms",
        f"load={_fmt(vitals.get('load_ms'))}ms",
    ]
    chip_font = _font("monobold", theme["body_size"])
    cx = pad + 20
    cy = y + 88
    for chip in chips:
        cw = _text_w(chip_font, chip) + 20
        if cx + cw > W - pad - 20:
            break
        draw.rounded_rectangle([cx, cy, cx + cw, cy + 30], radius=6, fill=theme["chip"], outline=theme["border"])
        put(cx + 10, cy + 6, chip, chip_font, theme["text"])
        cx += cw + 8
    runtime_parts = []
    for key in ("script_ms", "layout_ms", "recalc_style_ms", "task_ms", "nodes", "event_listeners", "js_heap_used_mb"):
        if key in runtime:
            unit = "ms" if key.endswith("_ms") else ("MB" if key.endswith("_mb") else "")
            runtime_parts.append(f"{key}={_fmt(runtime[key])}{unit}")
    put(pad + 20, y + 130, _fit_text("runtime: " + (" ".join(runtime_parts) if runtime_parts else "n/a"), small_font, panel_w - 40), small_font, theme["muted"])

    # Long tasks
    y += header_h + gap
    panel(pad, y, W - pad, y + lt_h)
    put(pad + 20, y + 12, f"Long tasks (top-level blocking work) — count={counts.get('long_tasks', 0)}", section_font, theme["text"])
    if lt_rows:
        max_dur = max(item["dur_ms"] for item in lt_rows) or 1.0
        bar_x = pad + 86
        bar_max = 420
        row_y = y + 46
        for index, item in enumerate(lt_rows):
            if index % 2 == 1:
                draw.rectangle([pad + 8, row_y, W - pad - 8, row_y + row_h], fill=theme["chip"])
            put(pad + 22, row_y + (row_h - theme["body_size"]) / 2 - 1, item["token"], bold_mono, theme["longtask"])
            bar_w = max(4.0, bar_max * item["dur_ms"] / max_dur)
            by = row_y + (row_h - 14) / 2
            draw.rounded_rectangle([bar_x, by, bar_x + bar_max, by + 14], radius=4, fill=theme["chip"])
            draw.rounded_rectangle([bar_x, by, bar_x + bar_w, by + 14], radius=4, fill=theme["longtask"])
            label = (
                f"dur={_fmt(item['dur_ms'])}ms blocking={_fmt(item['blocking_ms'])}ms "
                f"start={_fmt(item['start_ms'])}ms src={_container_src(item)}"
            )
            put(bar_x + bar_max + 16, row_y + (row_h - theme["body_size"]) / 2 - 1, _fit_text(label, mono_font, W - pad - 22 - (bar_x + bar_max + 16)), mono_font, theme["text"])
            row_y += row_h
    else:
        put(pad + 22, y + 52, "No long tasks captured (>=50ms).", body_font, theme["muted"])

    # Resources
    y += lt_h + gap
    panel(pad, y, W - pad, y + res_h)
    put(pad + 20, y + 12, f"Resources (top by duration) — count={counts.get('resources', 0)}", section_font, theme["text"])
    if res_rows:
        row_y = y + 46
        for index, item in enumerate(res_rows):
            if index % 2 == 1:
                draw.rectangle([pad + 8, row_y, W - pad - 8, row_y + res_row_h], fill=theme["chip"])
            put(pad + 22, row_y + (res_row_h - theme["small_size"]) / 2, item["token"], bold_mono, theme["resource"])
            short_url = item["url"]
            if "://" in short_url:
                short_url = short_url.split("://", 1)[1]
            label = _fit_text(short_url, mono_font, 640)
            put(pad + 86, row_y + (res_row_h - theme["body_size"]) / 2 - 1, label, mono_font, theme["text"])
            meta_text = (
                f"dur={_fmt(item['dur_ms'])}ms xfer={_fmt(item['transfer_kb'])}KB "
                f"wait={_fmt(item.get('wait_ms', 0.0))}ms "
                f"{'3p ' if item.get('third_party') is True else ''}"
                f"{item['domain'] or 'n/a'}"
            )
            put(pad + 760, row_y + (res_row_h - theme["small_size"]) / 2, _fit_text(meta_text, small_font, W - pad - 22 - (pad + 760)), small_font, theme["muted"])
            row_y += res_row_h
    else:
        put(pad + 22, y + 52, "No resource timing entries captured.", body_font, theme["muted"])

    # Shifts
    y += res_h + gap
    panel(pad, y, W - pad, y + shift_h)
    put(pad + 20, y + 12, f"Layout shifts — count={counts.get('shifts', 0)} cls={_fmt(vitals.get('cls'), 3)}", section_font, theme["text"])
    if shift_rows:
        row_y = y + 46
        for index, item in enumerate(shift_rows):
            if index % 2 == 1:
                draw.rectangle([pad + 8, row_y, W - pad - 8, row_y + res_row_h], fill=theme["chip"])
            put(pad + 22, row_y + (res_row_h - theme["small_size"]) / 2, item["token"], bold_mono, theme["shift"])
            label = (
                f"score={_fmt(item['score'], 3)} start={_fmt(item['start_ms'])}ms "
                f"element={_element_of_shift(item) or 'n/a'}"
                + (" (recent input, not counted)" if item.get("had_recent_input") else "")
            )
            put(pad + 90, row_y + (res_row_h - theme["small_size"]) / 2, _fit_text(label, small_font, panel_w - 120), small_font, theme["text"])
            row_y += res_row_h
    else:
        put(pad + 22, y + 52, "No layout shifts captured.", body_font, theme["muted"])

    # Insights
    y += shift_h + gap
    panel(pad, y, W - pad, y + insight_h)
    put(pad + 20, y + 12, "Insights (derived facts)", section_font, theme["text"])
    row_y = y + 46
    if insights:
        for item, lines in zip(insights, insight_wrapped):
            put(pad + 22, row_y, item["token"], bold_mono, theme["insight"])
            put(pad + 70, row_y - 1, item.get("title") or item.get("code") or "", body_font, theme["text"])
            row_y += 24
            for line in lines:
                put(pad + 70, row_y, line, insight_font, theme["muted"])
                row_y += insight_line_h
            row_y += 8
    else:
        put(pad + 22, y + 52, "No insights for this recording.", body_font, theme["muted"])

    # Footer
    y += insight_h + gap
    footer = (
        f"tokens scoped to {rec.get('recording_id')} · exact values via performance_summary/items/detail · "
        f"style={style_value} · capabilities partial={'on' if caps.get('partial') else 'off'}"
    )
    put(pad + 4, y, _fit_text(footer, small_font, panel_w), small_font, theme["muted"])

    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    data = buffer.getvalue()
    meta = {
        "recording_id": rec.get("recording_id"),
        "style": style_value,
        "mime_type": "image/png",
        "width": W,
        "height": H,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "summary": render_summary(rec),
        "legend": {
            "long_tasks": [
                {
                    "token": item["token"],
                    "start_ms": item["start_ms"],
                    "dur_ms": item["dur_ms"],
                    "blocking_ms": item["blocking_ms"],
                    "container_src": _container_src(item),
                }
                for item in lt_rows
            ],
            "resources": [
                {
                    "token": item["token"],
                    "url": item["url"],
                    "domain": item["domain"],
                    "dur_ms": item["dur_ms"],
                    "transfer_kb": item["transfer_kb"],
                    "wait_ms": item.get("wait_ms", 0.0),
                    "third_party": item["third_party"],
                }
                for item in res_rows
            ],
            "shifts": [
                {
                    "token": item["token"],
                    "score": item["score"],
                    "start_ms": item["start_ms"],
                    "element": _element_of_shift(item),
                    "had_recent_input": item.get("had_recent_input"),
                }
                for item in shift_rows
            ],
            "insights": [
                {"token": item["token"], "code": item.get("code"), "title": item.get("title")}
                for item in insights
            ],
        },
        "note": "Image is a visual supplement for pattern recognition; use summary/items/detail for exact values.",
    }
    return data, meta


def _merge_ranges(ranges: Any, total_chars: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for item in ranges or []:
        try:
            if isinstance(item, dict):
                start, end = item.get("start"), item.get("end")
            else:
                start, end = item[0], item[1]
            left = max(0, min(int(start), total_chars))
            right = max(0, min(int(end), total_chars))
        except (TypeError, ValueError, IndexError):
            continue
        if right > left:
            spans.append((left, right))
    spans.sort()
    merged: list[tuple[int, int]] = []
    for left, right in spans:
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    return merged


def resolve_used_ranges(ranges: list[tuple[int, int, int]]) -> list[tuple[int, int]]:
    cleaned: list[tuple[int, int, int]] = []
    for item in ranges or []:
        try:
            start, end, count = int(item[0]), int(item[1]), int(item[2])
        except (TypeError, ValueError, IndexError):
            continue
        if end > start:
            cleaned.append((start, end, count))
    if not cleaned:
        return []
    points = sorted({point for start, end, _ in cleaned for point in (start, end)})
    used: list[tuple[int, int]] = []
    for left, right in zip(points, points[1:]):
        if right <= left:
            continue
        containing = [
            (end - start, count)
            for start, end, count in cleaned
            if start <= left and end >= right
        ]
        if not containing:
            continue
        min_len = min(length for length, _ in containing)
        if max(count for length, count in containing if length == min_len) > 0:
            used.append((left, right))
    return _merge_ranges(used, 2**62)


def summarize_coverage(
    kind: str,
    entries: list[dict[str, Any]],
    *,
    limit: int = 20,
) -> dict[str, Any]:
    kind_value = (kind or "js").strip().lower()
    if kind_value not in ("js", "css"):
        raise ToolError("invalid_argument", f"未知的 coverage kind：{kind}", hint="js / css")
    rows: list[dict[str, Any]] = []
    total_all = 0
    used_all = 0
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        source = str(entry.get("source") or "")
        if not source:
            continue
        total_chars = len(source)
        merged = _merge_ranges(entry.get("used_ranges") or [], total_chars)
        used_chars = sum(right - left for left, right in merged)
        total_bytes = len(source.encode("utf-8"))
        used_bytes = int(round(total_bytes * used_chars / total_chars)) if total_chars else 0
        used_bytes = max(0, min(total_bytes, used_bytes))
        unused_bytes = total_bytes - used_bytes
        total_all += total_bytes
        used_all += used_bytes
        rows.append(
            {
                "id": str(entry.get("id") or ""),
                "url": entry.get("url") or None,
                "total_bytes": total_bytes,
                "used_bytes": used_bytes,
                "unused_bytes": unused_bytes,
                "unused_pct": (
                    round(unused_bytes / total_bytes * 100.0, 1) if total_bytes else 0.0
                ),
            }
        )
    rows.sort(
        key=lambda row: (
            -row["unused_bytes"],
            row["url"] or row["id"],
        )
    )
    items = []
    for index, row in enumerate(rows[:limit], start=1):
        items.append(
            {
                "token": f"s{index}",
                "id": row["id"],
                "url": row["url"],
                "total_kb": round(row["total_bytes"] / 1024.0, 1),
                "used_kb": round(row["used_bytes"] / 1024.0, 1),
                "unused_kb": round(row["unused_bytes"] / 1024.0, 1),
                "unused_pct": row["unused_pct"],
            }
        )
    unused_all = total_all - used_all
    return {
        "kind": kind_value,
        "totals": {
            "count": len(rows),
            "total_kb": round(total_all / 1024.0, 1),
            "used_kb": round(used_all / 1024.0, 1),
            "unused_kb": round(unused_all / 1024.0, 1),
            "unused_pct": round(unused_all / total_all * 100.0, 1) if total_all else 0.0,
        },
        "count": len(items),
        "total_items": len(rows),
        "truncated": len(rows) > len(items),
        "items": items,
    }


def summarize_trace(events: list[Any]) -> dict[str, Any]:
    stats: dict[str, dict[str, Any]] = {}
    event_count = 0
    for event in events or []:
        if not isinstance(event, dict):
            continue
        event_count += 1
        name = str(event.get("name") or event.get("cat") or "unknown")
        item = stats.setdefault(name, {"name": name, "count": 0, "total_dur_ms": 0.0})
        item["count"] += 1
        dur = event.get("dur")
        if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur > 0:
            item["total_dur_ms"] += float(dur) / 1000.0
    top = sorted(
        stats.values(), key=lambda item: (-item["total_dur_ms"], -item["count"], item["name"])
    )[:10]
    for item in top:
        item["total_dur_ms"] = round(item["total_dur_ms"], 1)
    return {"event_count": event_count, "top_events": top}
