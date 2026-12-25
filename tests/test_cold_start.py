import asyncio
import inspect
import json
import subprocess
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import pytest
from seleniumbase import sb_cdp
from seleniumbase.undetected.cdp_driver import cdp_util

from selsnap import cold_start as cold_mod
from selsnap import server, sessions
from selsnap.backend import BrowserBackend
from selsnap.cdp_attach import CdpEndpoint
from selsnap.cold_start import (
    build_launch_command,
    extract_startup_timeline,
    pick_free_port,
    summarize_startup_trace_file,
)
from selsnap.config import Settings
from selsnap.errors import ToolError
from selsnap.sessions import SessionRegistry, profile_owner_path


def _trace_events():
    return [
        {
            "name": "navigationStart",
            "ph": "R",
            "pid": 7,
            "tid": 8,
            "ts": 1_000_000,
            "cat": "blink.user_timing",
            "args": {
                "data": {
                    "documentLoaderURL": "file:///app/index.html",
                    "isLoadingMainFrame": True,
                }
            },
        },
        {
            "name": "domContentLoadedEventEnd",
            "ph": "R",
            "pid": 7,
            "tid": 8,
            "ts": 1_120_000,
            "cat": "blink.user_timing",
            "args": {},
        },
        {
            "name": "loadEventEnd",
            "ph": "R",
            "pid": 7,
            "tid": 8,
            "ts": 1_130_000,
            "cat": "blink.user_timing",
            "args": {},
        },
        {
            "name": "ThreadControllerImpl::RunTask",
            "ph": "X",
            "pid": 7,
            "tid": 8,
            "ts": 1_040_000,
            "dur": 82_000,
            "cat": "toplevel",
            "args": {},
        },
        {
            "name": "EvaluateScript",
            "ph": "X",
            "pid": 7,
            "tid": 8,
            "ts": 1_040_100,
            "dur": 81_000,
            "cat": "devtools.timeline",
            "args": {},
        },
        {
            "name": "ThreadControllerImpl::RunTask",
            "ph": "X",
            "pid": 7,
            "tid": 8,
            "ts": 1_040_200,
            "dur": 20_000,
            "cat": "toplevel",
            "args": {},
        },
    ]


def test_build_launch_command_and_pick_free_port(tmp_path):
    trace = str(tmp_path / "trace.json")
    command = build_launch_command(
        r"C:\Apps\LibrePen.exe",
        ["--user-data-dir=x", "app-dir"],
        9333,
        trace_path=trace,
        trace_duration_s=2,
    )
    assert command[0] == r"C:\Apps\LibrePen.exe"
    assert command[1] == "--remote-debugging-port=9333"
    assert "--trace-startup" in command
    assert f"--trace-startup-file={trace}" in command
    assert "--trace-startup-duration=2" in command
    assert "--trace-startup-format=json" in command
    assert command[-2:] == ["--user-data-dir=x", "app-dir"]
    plain = build_launch_command("app.exe", None, 9444)
    assert plain == ["app.exe", "--remote-debugging-port=9444"]
    port = pick_free_port()
    assert 1 <= port <= 65535


def test_summarize_startup_trace_file_and_timeline(tmp_path):
    events = _trace_events()
    target = tmp_path / "trace.json"
    target.write_text(json.dumps({"traceEvents": events, "metadata": {}}), encoding="utf-8")
    result = summarize_startup_trace_file(target)
    assert result["available"] is True
    assert result["format"] == "traceEvents"
    assert result["event_count"] == len(events)
    assert result["truncated"] is False
    assert result["artifact"]["bytes"] == target.stat().st_size
    assert len(result["artifact"]["sha256"]) == 64
    timeline = result["timeline"]
    assert timeline["available"] is True
    assert timeline["document_url"] == "file:///app/index.html"
    assert timeline["dom_content_loaded_ms"] == 120.0
    assert timeline["load_ms"] == 130.0
    assert timeline["long_task_count"] == 1
    task = timeline["long_tasks"][0]
    assert task["start_ms"] == 40.0
    assert task["dur_ms"] == 82.0
    assert task["blocking_ms"] == 32.0
    assert task["attribution"][0] == {"name": "EvaluateScript", "dur_ms": 81.0}

    limited = summarize_startup_trace_file(target, max_events=2)
    assert limited["truncated"] is True
    assert limited["event_count"] == len(events)
    list_file = tmp_path / "list.json"
    list_file.write_text(json.dumps(events[:2]), encoding="utf-8")
    assert summarize_startup_trace_file(list_file)["format"] == "array"
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        summarize_startup_trace_file(bad)


def test_extract_startup_timeline_empty():
    assert extract_startup_timeline([]) == {"available": False}


class FakeProc:
    def __init__(self, command, **kwargs):
        self.command = command
        self.kwargs = kwargs
        self.pid = 4321
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = -15 if self.terminated else 0
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9


class FakeCDP:
    def __init__(self, loop, page, driver):
        self.loop = loop
        self.page = page
        self.driver = driver
        self.quit_calls = 0

    def get_user_agent(self):
        return "Mozilla/5.0 Chrome/120.0.1.2 Safari/537.36"

    def quit(self):
        self.quit_calls += 1


class FakeResp:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


@pytest.fixture
def launch_env(monkeypatch, tmp_path):
    state = SimpleNamespace(
        popen_calls=[],
        procs=[],
        proc_exit_early=False,
        popen_error=None,
        urlopen_calls=[],
        start_calls=[],
        cdp_instances=[],
        run_calls=[],
    )

    def fake_popen(command, **kwargs):
        if state.popen_error:
            raise state.popen_error
        proc = FakeProc(command, **kwargs)
        if state.proc_exit_early:
            proc.returncode = 3
        state.popen_calls.append({"command": command, **kwargs})
        state.procs.append(proc)
        return proc

    def fake_urlopen(url, timeout=None):
        state.urlopen_calls.append(url)
        if url.endswith("/json/version"):
            return FakeResp({"Browser": "Chrome/120", "webSocketDebuggerUrl": "ws://x"})
        if url.endswith("/json/list"):
            return FakeResp(
                [
                    {
                        "id": "t1",
                        "type": "page",
                        "url": "file:///app/index.html",
                        "title": "LibrePen",
                    },
                    {"id": "t0", "type": "other", "url": "chrome://x", "title": ""},
                ]
            )
        raise AssertionError(url)

    def fake_start_sync(*, host=None, port=None, loop=None, **kwargs):
        state.start_calls.append({"host": host, "port": port, "loop": loop})
        tab = SimpleNamespace(
            target=SimpleNamespace(
                type_="page",
                url="file:///app/index.html",
                title="LibrePen",
                target_id="t1",
            )
        )
        return SimpleNamespace(tabs=[tab], page=None, stop=lambda: None)

    class RecordingCDP(FakeCDP):
        def __init__(self, loop, page, driver):
            super().__init__(loop, page, driver)
            state.cdp_instances.append(self)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(cdp_util, "start_sync", fake_start_sync)
    monkeypatch.setattr(sb_cdp, "CDPMethods", RecordingCDP)
    monkeypatch.setattr(cold_mod, "pick_free_port", lambda: 9333)
    return state


def _prepare_backend(monkeypatch, instance):
    monkeypatch.setattr(instance, "_install_cdp_dialog_handlers", lambda: None)
    monkeypatch.setattr(instance, "_install_cdp_log_handlers", lambda: None)
    monkeypatch.setattr(instance, "_perf_register_new_document", lambda js: "sid-1")
    monkeypatch.setattr(instance, "_perf_remove_new_document", lambda sid: None)
    monkeypatch.setattr(
        instance,
        "execute_script",
        lambda expr: "complete" if "readyState" in expr else None,
    )
    return instance


def test_backend_launch_attaches_with_trace_and_cleans_up(launch_env, monkeypatch, tmp_path):
    trace_path = tmp_path / "cold-trace.json"
    exe_path = tmp_path / "LibrePen.exe"
    exe_path.write_text("stub", encoding="utf-8")
    backend = _prepare_backend(
        monkeypatch,
        BrowserBackend(
            "cdp",
            "",
            True,
            capture_logs=False,
            launch_executable=str(exe_path),
            launch_args=["--flag", "app-dir"],
            launch_env={"SELSNAP_TEST_ENV": "1"},
            launch_trace_path=str(trace_path),
            launch_trace_duration_s=2,
            target_url_contains="index.html",
        ),
    )
    version = backend.open()
    assert version == "120.0.1.2"
    call = launch_env.popen_calls[0]
    command = call["command"]
    assert command[0] == str(exe_path)
    assert command[1] == "--remote-debugging-port=9333"
    assert "--trace-startup" in command
    assert f"--trace-startup-file={trace_path}" in command
    assert command[-2:] == ["--flag", "app-dir"]
    assert call["env"]["SELSNAP_TEST_ENV"] == "1"
    assert launch_env.start_calls[0] == {
        "host": "127.0.0.1",
        "port": 9333,
        "loop": launch_env.start_calls[0]["loop"],
    }
    assert backend._cdp_attached is True
    assert backend.cdp_url is None
    info = backend.launch_info
    assert info["owned_process"] is True
    assert info["pid"] == 4321
    assert info["port"] == 9333
    assert info["trace_enabled"] is True
    assert info["trace_duration_s"] == 2
    assert info["ready_state_at_attach"] == "complete"
    assert info["spawn_to_cdp_ready_ms"] >= 0
    assert info["spawn_to_attached_ms"] >= 0
    assert info["target"]["target_id"] == "t1"
    cdp = backend._cdp
    backend.quit()
    assert cdp.quit_calls == 1
    assert backend._cdp is None
    assert backend._cdp_attached is False
    assert backend._owned_process is None
    assert launch_env.procs[0].returncode is not None


def test_backend_launch_errors_cleanup(launch_env, monkeypatch, tmp_path):
    missing = BrowserBackend(
        "cdp", "", True, capture_logs=False,
        launch_executable=str(tmp_path / "missing.exe"),
    )
    with pytest.raises(ToolError) as info:
        missing.open()
    assert info.value.code == "cdp_launch_failed"
    assert launch_env.popen_calls == []

    launch_env.proc_exit_early = True
    exited = BrowserBackend(
        "cdp", "", True, capture_logs=False,
        launch_executable=str(tmp_path / "app.exe"),
    )
    (tmp_path / "app.exe").write_text("stub", encoding="utf-8")
    with pytest.raises(ToolError) as info:
        exited.open()
    assert info.value.code == "cdp_launch_failed"
    assert "退出" in info.value.message
    assert exited._owned_process is None

    both = BrowserBackend(
        "cdp", "", True, capture_logs=False,
        cdp_url="http://127.0.0.1:9222",
        launch_executable=str(tmp_path / "app.exe"),
    )
    with pytest.raises(ToolError) as info:
        both.open()
    assert info.value.code == "invalid_argument"


def test_backend_performance_cold_start_builds_recording_and_trace(monkeypatch, tmp_path):
    trace_path = tmp_path / "trace.json"
    trace_path.write_text(json.dumps({"traceEvents": _trace_events()}), encoding="utf-8")
    backend = BrowserBackend("cdp", "", True, capture_logs=False)
    backend.launch_info = {
        "owned_process": True,
        "pid": 4321,
        "port": 9333,
        "cdp_url": "http://127.0.0.1:9333",
        "trace_enabled": True,
        "trace_path": str(trace_path),
        "trace_duration_s": 2,
        "spawn_to_cdp_ready_ms": 10.0,
        "spawn_to_target_ready_ms": 20.0,
        "spawn_to_attached_ms": 30.0,
        "ready_state_at_attach": "complete",
        "target": {"target_id": "t1"},
    }
    backend._launch_monotonic = time.monotonic() - 0.2
    backend._cold_collector_script_id = "sid-1"
    bare = BackendTraceFixture()
    monkeypatch.setattr(backend, "has_dialog", lambda: False)
    monkeypatch.setattr(backend, "wait_until", lambda *a, **k: {"timed_out": False})
    monkeypatch.setattr(backend, "_perf_remove_new_document", bare.remove)
    monkeypatch.setattr(backend, "_perf_dump_collector", lambda: bare.raw)
    monkeypatch.setattr(backend, "_perf_cdp_metrics", lambda: {"script_ms": 12.0})
    result = backend.performance_cold_start(duration_ms=0, wait_until="load")
    rec = result["recording"]
    assert rec["mode"] == "cold_start"
    assert rec["recording_id"] == "r1"
    assert rec["url"] == "file:///app/index.html"
    assert rec["vitals"]["fcp_ms"] == 120.0
    assert rec["vitals"]["lcp_ms"] == 120.0
    assert rec["counts"]["long_tasks"] == 1
    assert bare.removed == ["sid-1"]
    cold = result["cold_start"]
    assert cold["launch"]["pid"] == 4321
    assert cold["timings"]["spawn_to_cdp_ready_ms"] == 10.0
    assert cold["timings"]["spawn_to_collected_ms"] >= cold["timings"]["spawn_to_attached_ms"]
    assert cold["trace"]["available"] is True
    assert cold["trace"]["timeline"]["long_tasks"][0]["dur_ms"] == 82.0
    assert "attached_after_document_complete" in cold["diagnostics"]
    assert "startup_trace_enabled_overhead" in cold["diagnostics"]
    assert "r1" in backend._perf_recordings


class BackendTraceFixture:
    def __init__(self):
        self.raw = {
            "url": "file:///app/index.html",
            "title": "LibrePen",
            "range_ms": 300.0,
            "capabilities": {
                "paint": True,
                "lcp": True,
                "layout_shift": True,
                "longtask": True,
            },
            "paint": [{"name": "first-contentful-paint", "start_ms": 120.0}],
            "lcp": {
                "start_ms": 120.0,
                "size": 1000,
                "element": "h1#title",
                "url": "",
            },
            "navigation": {"ttfb_ms": 10.0, "dcl_ms": 200.0, "load_ms": 210.0},
            "resources": [],
            "long_tasks": [
                {
                    "start_ms": 100.0,
                    "dur_ms": 80.0,
                    "attribution": [],
                }
            ],
            "shifts": [],
            "diagnostics": [],
        }
        self.removed = []

    def remove(self, sid):
        self.removed.append(sid)

    def __getattr__(self, name):
        raise AttributeError(name)


def test_performance_cold_start_requires_launch_session():
    backend = BrowserBackend("cdp", "", True, capture_logs=False)
    with pytest.raises(ToolError) as info:
        backend.performance_cold_start()
    assert info.value.code == "invalid_argument"


def test_cold_start_trace_failure_is_reported(monkeypatch, tmp_path):
    backend = BrowserBackend("cdp", "", True, capture_logs=False)
    backend.launch_info = {
        "trace_enabled": True,
        "trace_path": str(tmp_path / "missing.json"),
        "trace_duration_s": 1,
        "ready_state_at_attach": "complete",
        "spawn_to_cdp_ready_ms": 1.0,
        "spawn_to_target_ready_ms": 2.0,
        "spawn_to_attached_ms": 3.0,
    }
    monkeypatch.setattr(backend, "has_dialog", lambda: False)
    monkeypatch.setattr(backend, "wait_until", lambda *a, **k: {"timed_out": False})
    monkeypatch.setattr(backend, "_perf_cdp_metrics", lambda: {})
    bare = BackendTraceFixture()
    monkeypatch.setattr(backend, "_perf_dump_collector", lambda: bare.raw)
    monkeypatch.setattr(cold_mod, "STARTUP_TRACE_WAIT_SECONDS", 0.05)
    result = backend.performance_cold_start(duration_ms=0, wait_until="load")
    cold = result["cold_start"]
    assert cold["trace"]["available"] is False
    assert "startup_trace_unavailable" in cold["diagnostics"]


class FakePage:
    def __init__(self):
        self.handlers = defaultdict(list)
        self.enabled_domains = []

    def add_handler(self, event_type, fn):
        self.handlers[event_type].append(fn)

    async def send(self, cdp_obj):
        module = cdp_obj.gi_frame.f_globals.get("__name__", "")
        name = cdp_obj.gi_code.co_name
        if module == "mycdp.profiler" and name == "take_precise_coverage":
            return [
                {
                    "scriptId": "s-file",
                    "url": "file:///app/bundle.js",
                    "functions": [
                        {"ranges": [{"startOffset": 0, "endOffset": 10, "count": 1}]},
                        {"ranges": [{"startOffset": 10, "endOffset": 20, "count": 0}]},
                    ],
                },
                {
                    "scriptId": "s-http",
                    "url": "http://app.test/a.js",
                    "functions": [
                        {"ranges": [{"startOffset": 0, "endOffset": 20, "count": 1}]}
                    ],
                },
                {
                    "scriptId": "s-ext",
                    "url": "chrome-extension://abc/b.js",
                    "functions": [
                        {"ranges": [{"startOffset": 0, "endOffset": 20, "count": 1}]}
                    ],
                },
                {
                    "scriptId": "s-inline",
                    "url": "",
                    "functions": [
                        {"ranges": [{"startOffset": 0, "endOffset": 20, "count": 1}]}
                    ],
                },
            ]
        if module == "mycdp.debugger" and name == "get_script_source":
            return ("01234567890123456789",)
        if module == "mycdp.css" and name == "enable":
            from mycdp import css as cdp_css

            for fn in list(self.handlers.get(cdp_css.StyleSheetAdded, [])):
                fn(
                    SimpleNamespace(
                        header=SimpleNamespace(
                            style_sheet_id="sheet-file",
                            source_url="file:///app/style.css",
                            is_inline=False,
                        )
                    )
                )
                fn(
                    SimpleNamespace(
                        header=SimpleNamespace(
                            style_sheet_id="sheet-inline",
                            source_url="",
                            is_inline=True,
                        )
                    )
                )
        if module == "mycdp.css" and name == "stop_rule_usage_tracking":
            return [
                SimpleNamespace(
                    style_sheet_id="sheet-file",
                    used=True,
                    start_offset=0,
                    end_offset=6,
                ),
                SimpleNamespace(
                    style_sheet_id="sheet-inline",
                    used=False,
                    start_offset=0,
                    end_offset=6,
                ),
            ]
        if module == "mycdp.css" and name == "get_style_sheet_text":
            return ("body{}",)
        return None


def _fake_loop():
    def run_until_complete(coro):
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    return SimpleNamespace(run_until_complete=run_until_complete)


def test_coverage_js_includes_file_url_and_excludes_non_app(monkeypatch):
    backend = BrowserBackend("cdp", "", True, capture_logs=False)
    backend._cdp = SimpleNamespace(loop=_fake_loop(), page=FakePage())
    monkeypatch.setattr(backend, "reload", lambda: None)
    monkeypatch.setattr(backend, "wait_until", lambda *a, **k: {"timed_out": False})
    entries, diagnostics = backend._coverage_collect_js(0, "load")
    urls = [entry["url"] for entry in entries]
    assert "file:///app/bundle.js" in urls
    assert "http://app.test/a.js" in urls
    assert "(inline)" in urls
    assert "chrome-extension://abc/b.js" not in urls
    assert diagnostics == []


def test_coverage_css_reports_sheet_urls_and_cleans_handler(monkeypatch):
    from mycdp import css as cdp_css

    backend = BrowserBackend("cdp", "", True, capture_logs=False)
    page = FakePage()
    backend._cdp = SimpleNamespace(loop=_fake_loop(), page=page)
    monkeypatch.setattr(backend, "reload", lambda: None)
    monkeypatch.setattr(backend, "wait_until", lambda *a, **k: {"timed_out": False})
    entries, diagnostics = backend._coverage_collect_css(0, "load")
    by_url = {entry["url"]: entry for entry in entries}
    assert set(by_url) == {"file:///app/style.css", "(inline)"}
    assert by_url["file:///app/style.css"]["used_ranges"] == [(0, 6)]
    assert by_url["(inline)"]["used_ranges"] == []
    assert diagnostics == []
    assert cdp_css.StyleSheetAdded not in page.handlers or not page.handlers[cdp_css.StyleSheetAdded]
    assert cdp_css in page.enabled_domains


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"mode": "standard", "launch_executable": "app.exe"}, "invalid_argument"),
        ({"mode": "cdp", "launch_executable": ""}, "invalid_argument"),
        ({"mode": "cdp", "launch_executable": "app.exe", "launch_args": "bad"}, "invalid_argument"),
        ({"mode": "cdp", "launch_executable": "app.exe", "launch_env": {"A": 1}}, "invalid_argument"),
        (
            {
                "mode": "cdp",
                "launch_executable": "app.exe",
                "launch_trace_duration_s": 99,
            },
            "invalid_argument",
        ),
        (
            {
                "mode": "cdp",
                "launch_executable": "app.exe",
                "cdp_url": "http://127.0.0.1:9222",
            },
            "invalid_argument",
        ),
    ],
)
def test_registry_launch_validation(kwargs, code, monkeypatch):
    def boom(*args, **kw):
        raise AssertionError("不应创建 backend")

    monkeypatch.setattr(sessions, "BrowserBackend", boom)
    registry = SessionRegistry(Settings(idle_timeout=0))
    with pytest.raises(ToolError) as info:
        registry.open("cold", **kwargs)
    assert info.value.code == code


def test_registry_launch_open_holds_pool_without_profile_and_rejects_duplicate(
    monkeypatch, tmp_path
):
    captured = []

    class CaptureBackend:
        def __init__(self, **kwargs):
            captured.append(kwargs)
            self.kwargs = kwargs
            self.launch_info = {"pid": 4321}
            self.cdp_target = {"target_id": "t1"}

        def open(self):
            return "120.0"

        def quit(self):
            pass

        def poll_logs(self):
            return None

    monkeypatch.setattr(sessions, "BrowserBackend", CaptureBackend)
    settings = Settings(idle_timeout=0, profile_root=str(tmp_path / "profiles"))
    registry = SessionRegistry(settings)
    info = registry.open(
        "cold",
        mode="cdp",
        launch_executable=" app.exe ",
        launch_args=["app-dir"],
        target_url_contains="index.html",
        launch_trace_path="trace.json",
        launch_trace_duration_s=2,
    )
    assert info["launched"] is True
    assert info["attached"] is False
    assert info["launch"] == {"pid": 4321}
    assert captured[-1]["launch_executable"] == "app.exe"
    assert captured[-1]["launch_args"] == ["app-dir"]
    assert captured[-1]["target_url_contains"] == "index.html"
    assert registry._permit_held["cold"] is True
    assert "cold" not in registry._profile_owners
    assert not profile_owner_path(settings, "cold").exists()
    with pytest.raises(ToolError) as exc:
        registry.open("cold", mode="cdp", launch_executable="app.exe")
    assert exc.value.code == "invalid_argument"
    registry.close("cold")
    assert registry._pool._value == settings.pool_size
    assert registry.peek("cold") is None


def test_performance_cold_start_tool_signature_and_invalid_args(monkeypatch):
    params = inspect.signature(server.performance_cold_start).parameters
    for name in (
        "session",
        "executable",
        "args",
        "cwd",
        "env",
        "target_url_contains",
        "target_title_contains",
        "wait_until",
        "duration_ms",
        "trace",
        "keep_open",
    ):
        assert name in params
    bad = server.performance_cold_start(
        "cold", "app.exe", duration_ms=-1
    )
    assert bad["ok"] is False
    assert bad["error"]["code"] == "invalid_argument"
    bad_wait = server.performance_cold_start("cold", "app.exe", wait_until="bad")
    assert bad_wait["error"]["code"] == "invalid_argument"
