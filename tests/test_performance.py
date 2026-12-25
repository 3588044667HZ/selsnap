import copy

import pytest

from selsnap.backend import BrowserBackend
from selsnap.errors import ToolError
from selsnap.performance import (
    build_recording,
    detail,
    diff_recordings,
    normalize_cdp_metrics,
    query_items,
    query_network_timing,
    render_performance_view,
    render_summary,
    resolve_used_ranges,
    summarize_coverage,
    summarize_trace,
    summary_payload,
)


def raw_perf():
    return {
        "url": "https://www.example.com/page",
        "title": "Perf Test",
        "range_ms": 3000.0,
        "navigation": {
            "ttfb_ms": 120.0,
            "dcl_ms": 900.0,
            "load_ms": 2800.0,
            "dom_interactive_ms": 800.0,
            "response_end_ms": 500.0,
            "transfer_kb": 12.5,
        },
        "paint": [
            {"name": "first-paint", "start_ms": 600.0},
            {"name": "first-contentful-paint", "start_ms": 800.0},
        ],
        "lcp": {
            "start_ms": 1500.0,
            "size": 120000,
            "element": "img#hero",
            "url": "https://www.example.com/hero.jpg",
        },
        "long_tasks": [
            {
                "start_ms": 1000.0,
                "dur_ms": 180.0,
                "attribution": [
                    {
                        "name": "self",
                        "entry_type": "longtask",
                        "container_type": "window",
                        "container_src": "",
                        "container_id": "",
                        "container_name": "",
                    }
                ],
            },
            {
                "start_ms": 1500.0,
                "dur_ms": 60.0,
                "attribution": [
                    {
                        "name": "ad",
                        "entry_type": "longtask",
                        "container_type": "iframe",
                        "container_src": "https://ads.other.com/ad.js",
                        "container_id": "",
                        "container_name": "",
                    }
                ],
            },
            {"start_ms": 2000.0, "dur_ms": 120.0, "attribution": []},
        ],
        "shifts": [
            {
                "start_ms": 1200.0,
                "score": 0.05,
                "had_recent_input": False,
                "sources": [
                    {
                        "element": "div#banner",
                        "previous_rect": {"x": 0, "y": 0, "w": 100, "h": 50},
                        "current_rect": {"x": 0, "y": 60, "w": 100, "h": 50},
                    }
                ],
            },
            {"start_ms": 1300.0, "score": 0.2, "had_recent_input": True, "sources": []},
        ],
        "resources": [
            {
                "url": "https://www.example.com/app.js",
                "initiator": "script",
                "start_ms": 100.0,
                "dur_ms": 500.0,
                "transfer_bytes": 204800,
                "encoded_bytes": 200000,
                "decoded_bytes": 600000,
                "render_blocking": "blocking",
            },
            {
                "url": "https://cdn.other.com/lib.js",
                "initiator": "script",
                "start_ms": 150.0,
                "dur_ms": 150.0,
                "transfer_bytes": 512000,
                "encoded_bytes": 500000,
                "decoded_bytes": 1000000,
                "render_blocking": None,
            },
            {
                "url": "https://www.example.com/logo.png",
                "initiator": "img",
                "start_ms": 200.0,
                "dur_ms": 50.0,
                "transfer_bytes": 10240,
                "encoded_bytes": 10000,
                "decoded_bytes": 10000,
                "render_blocking": None,
            },
        ],
        "metrics": {
            "script_ms": 400.0,
            "layout_ms": 50.0,
            "recalc_style_ms": 20.0,
            "task_ms": 900.0,
            "js_heap_used_mb": 50.0,
            "nodes": 1800,
            "event_listeners": 420,
        },
        "capabilities": {
            "longtask": True,
            "layout_shift": True,
            "lcp": True,
            "paint": True,
            "early_injection": True,
            "cdp_metrics": True,
        },
        "diagnostics": [],
    }


def make_recording(raw=None, mode="reload", rid="r1"):
    return build_recording(
        raw if raw is not None else raw_perf(),
        mode=mode,
        recording_id=rid,
        created_at="2026-12-24T00:00:00+00:00",
    )


def test_build_recording_tokens_vitals_and_insights():
    rec = make_recording()
    assert rec["recording_id"] == "r1"
    assert rec["mode"] == "reload"
    assert rec["vitals"] == {
        "fcp_ms": 800.0,
        "lcp_ms": 1500.0,
        "lcp_element": "img#hero",
        "cls": 0.05,
        "ttfb_ms": 120.0,
        "dom_content_loaded_ms": 900.0,
        "load_ms": 2800.0,
    }
    assert [item["token"] for item in rec["long_tasks"]] == ["t1", "t2", "t3"]
    assert [item["dur_ms"] for item in rec["long_tasks"]] == [180.0, 120.0, 60.0]
    assert [item["blocking_ms"] for item in rec["long_tasks"]] == [130.0, 70.0, 10.0]
    assert rec["long_tasks"][0]["start_ms"] == 1000.0
    assert rec["long_tasks"][2]["attribution"][0]["container_src"].endswith("ad.js")

    assert [item["token"] for item in rec["resources"]] == ["n1", "n2", "n3"]
    assert [item["domain"] for item in rec["resources"]] == [
        "www.example.com",
        "cdn.other.com",
        "www.example.com",
    ]
    assert [item["third_party"] for item in rec["resources"]] == [False, True, False]
    assert rec["resources"][0]["transfer_kb"] == 200.0
    assert rec["resources"][0]["render_blocking"] == "blocking"
    assert rec["resources"][0]["decoded_kb"] == round(600000 / 1024, 1)

    assert [item["token"] for item in rec["shifts"]] == ["l1", "l2"]
    assert rec["shifts"][0]["had_recent_input"] is False
    assert rec["shifts"][1]["had_recent_input"] is True
    assert rec["counts"] == {
        "long_tasks": 3,
        "resources": 3,
        "shifts": 2,
        "insights": 5,
    }

    codes = [item["code"] for item in rec["insights"]]
    assert codes == [
        "long_tasks",
        "layout_shifts",
        "slow_resources",
        "third_party",
        "large_dom",
    ]
    tokens = [item["token"] for item in rec["insights"]]
    assert tokens == ["i1", "i2", "i3", "i4", "i5"]
    assert rec["insights"][0]["evidence"] == ["t1", "t2", "t3"]
    assert "total blocking 210ms" in rec["insights"][0]["detail"]
    assert "CLS 0.050" in rec["insights"][1]["detail"]
    assert rec["insights"][1]["evidence"] == ["l1"]
    assert rec["insights"][2]["evidence"] == ["n1", "n2"]
    assert rec["insights"][3]["evidence"] == ["n2"]
    assert rec["capabilities"]["partial"] is False
    assert rec["diagnostics"] == []


def test_build_recording_partial_and_truncation():
    raw = raw_perf()
    raw["capabilities"] = {
        "longtask": False,
        "layout_shift": False,
        "lcp": True,
        "paint": True,
        "early_injection": False,
        "cdp_metrics": False,
    }
    raw["diagnostics"] = ["no_longtask_support"]
    rec = make_recording(raw)
    assert rec["capabilities"]["partial"] is True
    assert "no_longtask_support" in rec["diagnostics"]
    assert "early_injection_unavailable" in rec["diagnostics"]
    assert "cdp_metrics_unavailable" in rec["diagnostics"]
    assert "no_layout_shift_support" in rec["diagnostics"]
    summary = render_summary(rec)
    assert "partial=on" in summary
    assert "diagnostics:" in summary

    heavy = raw_perf()
    heavy["long_tasks"] = [
        {"start_ms": float(i), "dur_ms": 60.0 + (i % 5), "attribution": []}
        for i in range(260)
    ]
    heavy["resources"] = [
        {
            "url": f"https://www.example.com/f{i}.js",
            "initiator": "script",
            "start_ms": float(i),
            "dur_ms": float(i),
            "transfer_bytes": 1024,
            "encoded_bytes": 1024,
            "decoded_bytes": 2048,
            "render_blocking": None,
        }
        for i in range(320)
    ]
    rec = make_recording(heavy)
    assert rec["truncated"]["long_tasks"] is True
    assert rec["truncated"]["resources"] is True
    assert rec["counts"]["long_tasks"] == 200
    assert rec["counts"]["resources"] == 300
    assert "items_truncated" in rec["diagnostics"]


def test_summary_payload_and_render():
    rec = make_recording()
    payload = summary_payload(rec)
    assert payload["recording_id"] == "r1"
    assert payload["top_long_tasks"][0]["token"] == "t1"
    assert payload["top_long_tasks"][0]["container_src"] == "self"
    assert payload["top_resources"][0]["token"] == "n1"
    assert payload["shifts"]["items"][0]["token"] == "l1"
    assert payload["shifts"]["items"][0]["element"] == "div#banner"
    text = payload["summary"]
    assert "recording r1 [reload] https://www.example.com/page (range=3000ms)" in text
    assert "vitals: fcp=800ms lcp=1500ms element=img#hero cls=0.05" in text
    assert "long tasks: count=3 total=360ms blocking=210ms top=t1 180ms" in text
    assert "resources: count=3 total=710KB third_party=500KB(70.4%)" in text
    assert "[i1] Long main-thread tasks" in text
    assert "capabilities: early_injection=on cdp_metrics=on" in text


def test_query_items_sort_filter_limit_and_validation():
    rec = make_recording()
    default = query_items(rec)
    assert [i["token"] for i in default["items"]] == ["t1", "t2", "t3"]
    by_start = query_items(rec, kind="longtask", sort="start")
    assert [i["token"] for i in by_start["items"]] == ["t1", "t3", "t2"]

    res = query_items(rec, kind="resource")
    assert [i["token"] for i in res["items"]] == ["n1", "n2", "n3"]
    tp = query_items(rec, kind="resource", third_party=True)
    assert [i["token"] for i in tp["items"]] == ["n2"]
    contains = query_items(rec, kind="resource", url_contains="APP")
    assert [i["token"] for i in contains["items"]] == ["n1"]
    slow = query_items(rec, kind="resource", min_ms=100, limit=1)
    assert slow["total_matched"] == 2
    assert slow["count"] == 1
    assert slow["truncated"] is True
    assert slow["items"][0]["token"] == "n1"

    shifts = query_items(rec, kind="shift", sort="duration")
    assert [i["token"] for i in shifts["items"]] == ["l2", "l1"]
    shifts_min = query_items(rec, kind="shift", min_ms=100)
    assert [i["token"] for i in shifts_min["items"]] == ["l2"]

    insights = query_items(rec, kind="insight")
    assert [i["token"] for i in insights["items"]] == ["i1", "i2", "i3", "i4", "i5"]

    with pytest.raises(ToolError) as info:
        query_items(rec, kind="bad")
    assert info.value.code == "invalid_argument"
    with pytest.raises(ToolError):
        query_items(rec, limit=0)
    with pytest.raises(ToolError):
        query_items(rec, sort="bad")
    with pytest.raises(ToolError):
        query_items(rec, kind="resource", url_contains="  ")


def test_detail_for_all_kinds_and_errors():
    rec = make_recording()
    t1 = detail(rec, "t1")
    assert t1["kind"] == "longtask"
    assert t1["item"]["end_ms"] == 1180.0
    assert t1["item"]["share_of_range_pct"] == 6.0
    assert t1["item"]["container_src"] == "self"
    assert [x["token"] for x in t1["related_insights"]] == ["i1"]
    assert detail(rec, "[t1]")["token"] == "t1"

    n2 = detail(rec, "n2")
    assert n2["kind"] == "resource"
    assert n2["item"]["third_party"] is True
    assert n2["item"]["transfer_kb"] == 500.0
    assert {x["token"] for x in n2["related_insights"]} == {"i3", "i4"}

    l2 = detail(rec, "l2")
    assert l2["kind"] == "shift"
    assert l2["item"]["had_recent_input"] is True
    assert l2["item"]["element"] is None
    assert l2["related_insights"] == []

    i1 = detail(rec, "i1")
    assert i1["kind"] == "insight"
    assert [x["token"] for x in i1["evidence_items"]] == ["t1", "t2", "t3"]
    assert i1["evidence_items"][0]["kind"] == "longtask"

    with pytest.raises(ToolError) as info:
        detail(rec, "t99")
    assert info.value.code == "stale_ref"
    assert info.value.details["recording_id"] == "r1"
    with pytest.raises(ToolError) as info:
        detail(rec, "x1")
    assert info.value.code == "invalid_argument"


def test_diff_recordings_reports_deltas_and_evidence():
    before = make_recording(rid="r1")
    raw2 = copy.deepcopy(raw_perf())
    raw2["lcp"]["start_ms"] = 1200.0
    raw2["long_tasks"] = []
    raw2["metrics"]["nodes"] = 1600
    raw2["metrics"]["script_ms"] = 250.0
    raw2["resources"] = [
        {
            "url": "https://www.example.com/app.js",
            "initiator": "script",
            "start_ms": 100.0,
            "dur_ms": 300.0,
            "transfer_bytes": 153600,
            "encoded_bytes": 150000,
            "decoded_bytes": 500000,
            "render_blocking": "blocking",
        },
        {
            "url": "https://cdn.other.com/lib.js",
            "initiator": "script",
            "start_ms": 150.0,
            "dur_ms": 200.0,
            "transfer_bytes": 512000,
            "encoded_bytes": 500000,
            "decoded_bytes": 1000000,
            "render_blocking": None,
        },
        {
            "url": "https://www.example.com/new.js",
            "initiator": "script",
            "start_ms": 180.0,
            "dur_ms": 80.0,
            "transfer_bytes": 20480,
            "encoded_bytes": 20000,
            "decoded_bytes": 40000,
            "render_blocking": None,
        },
    ]
    after = make_recording(raw2, rid="r2")
    result = diff_recordings(before, after)
    assert result["before"] == "r1" and result["after"] == "r2"
    assert result["changed"] is True
    assert result["vitals"]["lcp_ms"] == {"before": 1500.0, "after": 1200.0, "delta": -300.0}
    assert result["vitals"]["cls"]["delta"] == 0.0
    assert result["runtime_metrics"]["script_ms"]["delta"] == -150.0
    assert result["runtime_metrics"]["nodes"]["delta"] == -200.0
    assert result["long_tasks"]["count"]["delta"] == -3
    assert result["long_tasks"]["total_blocking_ms"]["delta"] == -210.0
    assert result["resources"]["count"]["delta"] == 0
    assert result["resources"]["total_transfer_kb"]["delta"] == -40.0
    assert [x["url"] for x in result["resources"]["regressions"]] == [
        "https://cdn.other.com/lib.js"
    ]
    assert result["resources"]["regressions"][0]["delta_dur_ms"] == 50.0
    assert [x["url"] for x in result["resources"]["improvements"]] == [
        "https://www.example.com/app.js"
    ]
    assert result["resources"]["improvements"][0]["delta_dur_ms"] == -200.0
    assert result["resources"]["improvements"][0]["delta_transfer_kb"] == -50.0
    assert [x["url"] for x in result["resources"]["added"]] == [
        "https://www.example.com/new.js"
    ]
    assert [x["url"] for x in result["resources"]["removed"]] == [
        "https://www.example.com/logo.png"
    ]
    assert result["insights"] == {"added": [], "removed": ["long_tasks"]}
    assert "diff r1 -> r2: changed=true" in result["summary"]
    assert "regressions:" in result["summary"]

    unchanged = diff_recordings(before, before)
    assert unchanged["changed"] is False
    assert unchanged["resources"]["regressions"] == []
    assert unchanged["resources"]["added"] == []


def test_normalize_cdp_metrics_maps_cdp_names():
    result = normalize_cdp_metrics(
        {
            "scriptDuration": 0.4,
            "layoutDuration": 0.05,
            "recalcStyleDuration": 0.02,
            "taskDuration": 0.9,
            "JSHeapUsedSize": 52428800,
            "JSHeapTotalSize": 104857600,
            "Nodes": 1800,
            "Documents": 3,
            "JSEventListeners": 420,
            "LayoutCount": 8,
            "RecalcStyleCount": 12,
        }
    )
    assert result == {
        "script_ms": 400.0,
        "layout_ms": 50.0,
        "recalc_style_ms": 20.0,
        "task_ms": 900.0,
        "js_heap_used_mb": 50.0,
        "js_heap_total_mb": 100.0,
        "nodes": 1800,
        "documents": 3,
        "event_listeners": 420,
        "layout_count": 8,
        "recalc_style_count": 12,
    }
    upper = normalize_cdp_metrics(
        {
            "ScriptDuration": 0.25,
            "LayoutDuration": 0.01,
            "RecalcStyleDuration": 0.005,
            "TaskDuration": 0.5,
            "JSHeapUsedSize": 1048576,
            "Nodes": 42,
        }
    )
    assert upper == {
        "script_ms": 250.0,
        "layout_ms": 10.0,
        "recalc_style_ms": 5.0,
        "task_ms": 500.0,
        "js_heap_used_mb": 1.0,
        "nodes": 42,
    }
    assert normalize_cdp_metrics({}) == {}


def test_resolve_used_ranges_uses_innermost_count():
    ranges = [(0, 100, 1), (40, 80, 0), (10, 20, 2)]
    assert resolve_used_ranges(ranges) == [(0, 40), (80, 100)]
    assert resolve_used_ranges([(0, 50, 0), (10, 20, 0)]) == []
    assert resolve_used_ranges([(0, 50, 1)]) == [(0, 50)]


def test_backend_performance_collect_retention_and_errors(monkeypatch):
    backend = BrowserBackend("standard", "", True, capture_logs=False)
    raw = raw_perf()

    def execute_script(expression):
        if "addObserver" in expression:
            return {"installed": True}
        if "__selsnapPerf.dump" in expression:
            return raw
        return True

    backend.execute_script = execute_script
    backend._perf_cdp_metrics = lambda: {"script_ms": 400.0}
    monkeypatch.setattr("selsnap.backend.time.sleep", lambda _: None)

    rec = backend.performance_record(mode="collect", duration_ms=100)
    assert rec["recording_id"] == "r1"
    assert rec["mode"] == "collect"
    assert rec["counts"]["long_tasks"] == 3
    assert backend.performance_get()["recording_id"] == "r1"
    assert backend.performance_get("r1")["recording_id"] == "r1"

    for _ in range(8):
        backend.performance_record(mode="collect", duration_ms=100)
    assert backend.performance_get()["recording_id"] == "r9"
    with pytest.raises(ToolError) as info:
        backend.performance_get("r1")
    assert info.value.code == "recording_not_found"
    assert "r2" in info.value.details["available"]

    with pytest.raises(ToolError) as info:
        backend.performance_record(mode="bad", duration_ms=100)
    assert info.value.code == "invalid_argument"
    with pytest.raises(ToolError) as info:
        backend.performance_record(mode="collect", duration_ms=50)
    assert info.value.code == "invalid_argument"


def test_backend_performance_reload_uses_early_injection(monkeypatch):
    backend = BrowserBackend("standard", "", True, capture_logs=False)
    state = {"reloaded": 0, "removed": []}
    backend._perf_register_new_document = lambda js: "sid-1"
    backend._perf_remove_new_document = lambda ident: state["removed"].append(ident)
    backend.reload = lambda: state.__setitem__("reloaded", state["reloaded"] + 1)
    backend.wait_until = lambda wait, timeout=0, min_nodes=0: {"timed_out": False}
    backend._perf_collector_installed = lambda: True
    backend._perf_dump_collector = lambda: raw_perf()
    backend._perf_cdp_metrics = lambda: {"script_ms": 400.0}
    monkeypatch.setattr("selsnap.backend.time.sleep", lambda _: None)

    rec = backend.performance_record(mode="reload", duration_ms=100, wait_until="load")
    assert state == {"reloaded": 1, "removed": ["sid-1"]}
    assert rec["mode"] == "reload"
    assert rec["capabilities"]["early_injection"] is True
    assert rec["capabilities"]["partial"] is False


def test_backend_performance_reload_fallback_when_injection_missing(monkeypatch):
    backend = BrowserBackend("standard", "", True, capture_logs=False)
    state = {"reloaded": 0, "injected": 0, "removed": []}
    backend._perf_register_new_document = lambda js: None
    backend._perf_remove_new_document = lambda ident: state["removed"].append(ident)
    backend.reload = lambda: state.__setitem__("reloaded", state["reloaded"] + 1)
    backend.wait_until = lambda wait, timeout=0, min_nodes=0: {"timed_out": False}
    backend._perf_collector_installed = lambda: False

    def execute_script(expression):
        state["injected"] += 1
        return {"installed": True}

    backend.execute_script = execute_script
    backend._perf_dump_collector = lambda: raw_perf()
    backend._perf_cdp_metrics = lambda: {"script_ms": 400.0}
    monkeypatch.setattr("selsnap.backend.time.sleep", lambda _: None)

    rec = backend.performance_record(mode="reload", duration_ms=100, wait_until="load")
    assert state["injected"] == 1
    assert rec["capabilities"]["early_injection"] is False
    assert rec["capabilities"]["partial"] is True
    assert "early_injection_unavailable" in rec["diagnostics"]
    assert "collector_injected_after_load" in rec["diagnostics"]
    assert state["removed"] == []


def test_server_registers_performance_tools():
    import selsnap.server as server

    for name in (
        "performance_record",
        "performance_summary",
        "performance_items",
        "performance_detail",
        "performance_diff",
        "performance_view",
        "network_timing",
        "coverage",
        "performance_start",
        "performance_stop",
        "performance_trace",
    ):
        assert callable(getattr(server, name))


def test_summarize_coverage_js_and_merging_ranges():
    entries = [
        {
            "id": "1",
            "url": "https://x/app.js",
            "source": "a" * 100,
            "used_ranges": [(0, 60), (40, 80)],
        },
        {
            "id": "2",
            "url": "https://x/vendor.js",
            "source": "b" * 200,
            "used_ranges": [],
        },
        {
            "id": "3",
            "url": "(inline)",
            "source": "c" * 100,
            "used_ranges": [(0, 100)],
        },
        {"id": "4", "url": "https://x/empty.js", "source": "", "used_ranges": []},
    ]
    result = summarize_coverage("js", entries)
    assert result["kind"] == "js"
    assert result["totals"]["count"] == 3
    assert result["total_items"] == 3
    assert [item["url"] for item in result["items"]] == [
        "https://x/vendor.js",
        "https://x/app.js",
        "(inline)",
    ]
    assert [item["token"] for item in result["items"]] == ["s1", "s2", "s3"]
    vendor = result["items"][0]
    assert vendor["unused_pct"] == 100.0
    assert vendor["total_kb"] == round(200 / 1024, 1)
    app = result["items"][1]
    assert app["used_kb"] == round(80 / 1024, 1)
    assert app["unused_pct"] == 20.0
    inline = result["items"][2]
    assert inline["unused_pct"] == 0.0
    assert result["totals"]["total_kb"] == round(400 / 1024, 1)
    assert result["totals"]["used_kb"] == round(180 / 1024, 1)
    assert result["totals"]["unused_kb"] == round(220 / 1024, 1)
    assert result["totals"]["unused_pct"] == 55.0

    limited = summarize_coverage("css", entries[:1], limit=1)
    assert limited["kind"] == "css"
    assert limited["count"] == 1
    assert limited["truncated"] is False
    limited2 = summarize_coverage("js", entries, limit=1)
    assert limited2["count"] == 1
    assert limited2["total_items"] == 3
    assert limited2["truncated"] is True
    with pytest.raises(ToolError) as info:
        summarize_coverage("bad", entries)
    assert info.value.code == "invalid_argument"


def test_summarize_trace_events():
    events = [
        {"name": "RunTask", "dur": 1500},
        {"name": "RunTask", "dur": 500},
        {"name": "FunctionCall", "dur": 2000},
        {"name": "Foo"},
        "not-a-dict",
        {"name": "FunctionCall", "dur": 1000},
    ]
    result = summarize_trace(events)
    assert result["event_count"] == 5
    assert result["top_events"][0] == {
        "name": "FunctionCall",
        "count": 2,
        "total_dur_ms": 3.0,
    }
    assert result["top_events"][1] == {
        "name": "RunTask",
        "count": 2,
        "total_dur_ms": 2.0,
    }
    assert result["top_events"][2]["name"] == "Foo"
    assert summarize_trace([]) == {"event_count": 0, "top_events": []}


def test_backend_interactive_performance_start_stop(monkeypatch):
    backend = BrowserBackend("standard", "", True, capture_logs=False)
    raw = raw_perf()
    state = {"removed": []}
    backend._perf_register_new_document = lambda js: "live-sid"
    backend._perf_remove_new_document = lambda ident: state["removed"].append(ident)
    metrics_seq = iter(
        [
            {"script_ms": 100.0, "nodes": 10},
            {"script_ms": 180.5, "nodes": 12},
        ]
    )
    backend._perf_cdp_metrics = lambda: next(metrics_seq)

    def execute_script(expression):
        if "addObserver" in expression:
            return {"installed": True}
        if "__selsnapPerf.dump" in expression:
            return raw
        return True

    backend.execute_script = execute_script
    started = backend.performance_start()
    assert started["started"] is True
    with pytest.raises(ToolError) as info:
        backend.performance_start()
    assert info.value.code == "invalid_argument"
    with pytest.raises(ToolError) as info:
        backend.performance_record(mode="collect", duration_ms=100)
    assert info.value.code == "invalid_argument"

    rec = backend.performance_stop()
    assert rec["mode"] == "interactive"
    assert rec["recording_id"] == "r1"
    assert rec["runtime_metrics"]["script_ms"] == 80.5
    assert rec["runtime_metrics"]["nodes"] == 12
    assert state["removed"] == ["live-sid"]
    assert "metrics_are_deltas_since_start" in rec["diagnostics"]
    assert backend.performance_get()["recording_id"] == "r1"
    with pytest.raises(ToolError) as info:
        backend.performance_stop()
    assert info.value.code == "invalid_argument"


def test_backend_coverage_wraps_summarize_and_validation(monkeypatch):
    backend = BrowserBackend("standard", "", True, capture_logs=False)
    backend._coverage_collect_js = lambda duration, wait: (
        [
            {
                "id": "1",
                "url": "https://x/a.js",
                "source": "x" * 100,
                "used_ranges": [(0, 25)],
            }
        ],
        ["coverage_script_limit"],
    )
    result = backend.coverage(kind="js", duration_ms=0, wait_until="load")
    assert result["kind"] == "js"
    assert result["totals"]["count"] == 1
    assert result["items"][0]["unused_pct"] == 75.0
    assert result["diagnostics"] == ["coverage_script_limit"]
    assert result["wait_until"] == "load"
    assert result["duration_ms"] == 0.0
    with pytest.raises(ToolError) as info:
        backend.coverage(kind="bad")
    assert info.value.code == "invalid_argument"
    with pytest.raises(ToolError) as info:
        backend.coverage(kind="js", duration_ms=-1)
    assert info.value.code == "invalid_argument"


def test_backend_performance_trace_requires_cdp():
    backend = BrowserBackend("standard", "", True, capture_logs=False)
    with pytest.raises(ToolError) as info:
        backend.performance_trace("/tmp/trace.json", mode="reload", duration_ms=100)
    assert info.value.code == "unsupported_action"
    with pytest.raises(ToolError) as info:
        backend.performance_trace("/tmp/trace.json", mode="bad", duration_ms=100)
    assert info.value.code == "invalid_argument"


def test_resource_timing_fields_and_network_timing_query():
    raw = raw_perf()
    raw["resources"][0].update(
        {
            "dns_ms": 12.5,
            "connect_ms": 30.0,
            "tls_ms": 22.0,
            "wait_ms": 240.0,
            "download_ms": 195.5,
            "protocol": "h2",
            "delivery_type": "cache",
        }
    )
    raw["resources"][1].update(
        {
            "dns_ms": 5.0,
            "connect_ms": 20.0,
            "tls_ms": 15.0,
            "wait_ms": 100.0,
            "download_ms": 10.0,
            "protocol": "http/1.1",
        }
    )
    rec = make_recording(raw)
    first = rec["resources"][0]
    assert first["dns_ms"] == 12.5
    assert first["connect_ms"] == 30.0
    assert first["tls_ms"] == 22.0
    assert first["wait_ms"] == 240.0
    assert first["download_ms"] == 195.5
    assert first["protocol"] == "h2"
    assert first["delivery_type"] == "cache"
    assert rec["resources"][2]["dns_ms"] == 0.0
    assert rec["resources"][2]["protocol"] is None

    result = query_network_timing(rec)
    assert result["count"] == 3
    assert result["total_matched"] == 3
    assert [item["token"] for item in result["items"]] == ["n1", "n2", "n3"]
    by_wait = query_network_timing(rec, sort="wait")
    assert [item["token"] for item in by_wait["items"]] == ["n1", "n2", "n3"]
    by_download = query_network_timing(rec, sort="download")
    assert [item["token"] for item in by_download["items"]] == ["n1", "n2", "n3"]
    by_start = query_network_timing(rec, sort="start")
    assert [item["token"] for item in by_start["items"]] == ["n1", "n2", "n3"]
    filtered = query_network_timing(rec, third_party=True)
    assert [item["token"] for item in filtered["items"]] == ["n2"]
    limited = query_network_timing(rec, limit=1)
    assert limited["count"] == 1 and limited["truncated"] is True
    assert query_network_timing(rec, url_contains="APP")["items"][0]["token"] == "n1"
    assert query_network_timing(rec, min_ms=100)["count"] == 2
    with pytest.raises(ToolError) as info:
        query_network_timing(rec, sort="bad")
    assert info.value.code == "invalid_argument"
    with pytest.raises(ToolError):
        query_network_timing(rec, limit=0)
    with pytest.raises(ToolError):
        query_network_timing(rec, min_ms=-1)


def test_render_performance_view_llm_and_devtools():
    rec = make_recording()
    png, meta = render_performance_view(rec, "llm")
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert meta["recording_id"] == "r1"
    assert meta["style"] == "llm"
    assert meta["mime_type"] == "image/png"
    assert meta["width"] == 1600
    assert meta["height"] > 800
    assert meta["bytes"] == len(png)
    assert len(meta["sha256"]) == 64
    assert [item["token"] for item in meta["legend"]["long_tasks"]] == ["t1", "t2", "t3"]
    assert [item["token"] for item in meta["legend"]["resources"]] == ["n1", "n2", "n3"]
    assert [item["token"] for item in meta["legend"]["shifts"]] == ["l2", "l1"]
    assert [item["token"] for item in meta["legend"]["insights"]] == [
        "i1",
        "i2",
        "i3",
        "i4",
        "i5",
    ]
    assert "vitals: fcp=800ms" in meta["summary"]
    assert "exact values" in meta["note"]

    png2, meta2 = render_performance_view(rec, "llm")
    assert meta2["sha256"] == meta["sha256"]
    png3, meta3 = render_performance_view(rec, "devtools")
    assert meta3["style"] == "devtools"
    assert meta3["sha256"] != meta["sha256"]
    assert png3.startswith(b"\x89PNG\r\n\x1a\n")
    assert [item["token"] for item in meta3["legend"]["long_tasks"]] == ["t1", "t3", "t2"]

    with pytest.raises(ToolError) as info:
        render_performance_view(rec, "bad")
    assert info.value.code == "invalid_argument"


def test_render_performance_view_handles_empty_recording():
    raw = {
        "url": "https://empty.example/",
        "title": "",
        "range_ms": 10.0,
        "capabilities": {
            "longtask": False,
            "layout_shift": False,
            "lcp": False,
            "paint": False,
            "early_injection": False,
            "cdp_metrics": False,
        },
    }
    rec = make_recording(raw)
    png, meta = render_performance_view(rec)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert meta["legend"]["long_tasks"] == []
    assert meta["legend"]["resources"] == []
    assert meta["legend"]["insights"] == []
    height = meta["height"]
    png2, meta2 = render_performance_view(rec, "devtools")
    assert png2.startswith(b"\x89PNG\r\n\x1a\n")
    assert meta2["height"] > 400
