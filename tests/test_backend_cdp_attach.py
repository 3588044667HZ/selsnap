from types import SimpleNamespace

import pytest
from seleniumbase import sb_cdp
from seleniumbase.undetected.cdp_driver import cdp_util

from selsnap.backend import BrowserBackend
from selsnap.errors import ToolError


def make_tab(url, title="", target_id="t1", type_="page"):
    return SimpleNamespace(
        target=SimpleNamespace(
            type_=type_, url=url, title=title, target_id=target_id
        )
    )


class FakeCdpDriver:
    def __init__(self, tabs):
        self.tabs = list(tabs)
        self.page = None
        self.stop_calls = 0
        self.quit_calls = 0
        self.update_calls = 0
        self.on_update = None

    async def update_targets(self):
        self.update_calls += 1
        if self.on_update is not None:
            self.on_update(self)

    def stop(self):
        self.stop_calls += 1

    def quit(self):
        self.quit_calls += 1


class FakeCDPMethods:
    def __init__(self, loop, page, driver):
        self.loop = loop
        self.page = page
        self.driver = driver
        self.quit_calls = 0
        self.quit_error = None
        self.handlers = []

    def add_handler(self, event_type, fn):
        self.handlers.append((event_type, fn))

    def get_user_agent(self):
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "Chrome/120.0.6099.109 Safari/537.36"
        )

    def quit(self):
        self.quit_calls += 1
        if self.quit_error is not None:
            raise self.quit_error


@pytest.fixture
def attach_env(monkeypatch):
    state = SimpleNamespace(
        tabs=[],
        driver=None,
        start_error=None,
        start_calls=[],
        cdp_instances=[],
        chrome_calls=[],
        on_update=None,
    )

    def fake_start_sync(*, host=None, port=None, loop=None, **kwargs):
        state.start_calls.append(
            {"host": host, "port": port, "loop": loop, "kwargs": kwargs}
        )
        if state.start_error is not None:
            raise state.start_error
        driver = FakeCdpDriver(state.tabs)
        driver.on_update = state.on_update
        state.driver = driver
        return driver

    class RecordingCDPMethods(FakeCDPMethods):
        def __init__(self, loop, page, driver):
            super().__init__(loop, page, driver)
            state.cdp_instances.append(self)

    def fake_chrome(**kwargs):
        state.chrome_calls.append(kwargs)
        raise AssertionError("attached session must not launch sb_cdp.Chrome")

    monkeypatch.setattr(cdp_util, "start_sync", fake_start_sync)
    monkeypatch.setattr(sb_cdp, "CDPMethods", RecordingCDPMethods)
    monkeypatch.setattr(sb_cdp, "Chrome", fake_chrome)
    return state


def make_backend(monkeypatch, **kwargs):
    instance = BrowserBackend("cdp", "", True, capture_logs=False, **kwargs)
    calls = {"dialog": 0, "logs": 0}

    def install_dialog():
        calls["dialog"] += 1

    def install_logs():
        calls["logs"] += 1

    monkeypatch.setattr(instance, "_install_cdp_dialog_handlers", install_dialog)
    monkeypatch.setattr(instance, "_install_cdp_log_handlers", install_logs)
    return instance, calls


@pytest.mark.parametrize(
    "url_filter,title_filter",
    [("index.html", None), (None, "librepen")],
)
def test_cdp_attach_success_selects_filtered_target(
    attach_env, monkeypatch, url_filter, title_filter
):
    tabs = [
        make_tab("devtools://devtools/bundled/inspector.html", "DevTools", "dev"),
        make_tab("file:///app/index.html", "LibrePen", "main"),
        make_tab("file:///app/settings.html", "Settings", "settings"),
    ]
    attach_env.tabs = tabs
    backend, calls = make_backend(
        monkeypatch,
        cdp_url="http://127.0.0.1:9222",
        target_url_contains=url_filter,
        target_title_contains=title_filter,
    )
    version = backend.open()
    assert version == "120.0.6099.109"
    assert backend.browser_version == version
    assert attach_env.chrome_calls == []
    assert len(attach_env.start_calls) == 1
    call = attach_env.start_calls[0]
    assert call["host"] == "127.0.0.1"
    assert call["port"] == 9222
    assert call["loop"] is not None
    assert call["loop"].is_closed() is False
    assert backend._cdp_attached is True
    assert backend.cdp_target == {
        "target_id": "main",
        "type": "page",
        "url": "file:///app/index.html",
        "title": "LibrePen",
        "host": "127.0.0.1",
        "port": 9222,
        "cdp_url": "http://127.0.0.1:9222",
    }
    assert backend._downloads_enabled is False
    assert attach_env.driver.page is tabs[1]
    assert calls["dialog"] == 1
    assert calls["logs"] == 0
    cdp = backend._cdp
    assert cdp.driver is attach_env.driver
    assert cdp.page is tabs[1]
    backend.quit()
    assert cdp.quit_calls == 1
    assert call["loop"].is_closed() is True


def test_cdp_attach_ws_url_selects_target_by_id(attach_env, monkeypatch):
    tabs = [
        make_tab("file:///app/a.html", "A", "a"),
        make_tab("file:///app/b.html", "B", "b"),
    ]
    attach_env.tabs = tabs
    url = "ws://127.0.0.1:9333/devtools/page/b"
    backend, _ = make_backend(monkeypatch, cdp_url=url)
    version = backend.open()
    assert version == "120.0.6099.109"
    assert backend.cdp_target == {
        "target_id": "b",
        "type": "page",
        "url": "file:///app/b.html",
        "title": "B",
        "host": "127.0.0.1",
        "port": 9333,
        "cdp_url": url,
    }
    assert backend._cdp.page is tabs[1]
    assert backend._cdp_attached is True
    assert attach_env.start_calls[0]["host"] == "127.0.0.1"
    assert attach_env.start_calls[0]["port"] == 9333
    assert attach_env.chrome_calls == []
    backend.quit()


@pytest.mark.parametrize(
    "cdp_url,filter_kwargs,expected_code",
    [
        ("http://127.0.0.1:9222", {}, "cdp_target_ambiguous"),
        (
            "http://127.0.0.1:9222",
            {"target_url_contains": "missing"},
            "cdp_target_not_found",
        ),
        (
            "ws://127.0.0.1:9222/devtools/page/missing",
            {},
            "cdp_target_not_found",
        ),
    ],
)
def test_cdp_attach_target_errors_propagate_and_cleanup(
    attach_env, monkeypatch, cdp_url, filter_kwargs, expected_code
):
    attach_env.tabs = [
        make_tab("file:///app/a.html", "A", "a"),
        make_tab("file:///app/b.html", "B", "b"),
    ]
    backend, _ = make_backend(monkeypatch, cdp_url=cdp_url, **filter_kwargs)
    with pytest.raises(ToolError) as info:
        backend.open()
    assert info.value.code == expected_code
    assert attach_env.chrome_calls == []
    assert attach_env.cdp_instances == []
    assert attach_env.driver.stop_calls == 1
    assert backend._cdp is None
    assert backend._cdp_attached is False
    assert backend.cdp_target is None
    assert attach_env.start_calls[0]["loop"].is_closed() is True
    backend.quit()
    assert attach_env.driver.stop_calls == 1


def test_cdp_attach_start_failure_raises_cdp_attach_failed(attach_env, monkeypatch):
    attach_env.start_error = RuntimeError("connection refused")
    backend, _ = make_backend(monkeypatch, cdp_url="http://127.0.0.1:9222")
    with pytest.raises(ToolError) as info:
        backend.open()
    assert info.value.code == "cdp_attach_failed"
    assert "127.0.0.1:9222" in info.value.message
    assert "connection refused" in info.value.message
    assert info.value.hint
    assert info.value.details["cdp_url"] == "http://127.0.0.1:9222"
    assert attach_env.start_calls[0]["loop"].is_closed() is True
    assert backend._cdp is None
    assert backend._cdp_attached is False
    assert backend.cdp_target is None


def test_cdp_attach_invalid_url_raises_invalid_argument(attach_env, monkeypatch):
    backend, _ = make_backend(monkeypatch, cdp_url="ftp://127.0.0.1:9222")
    with pytest.raises(ToolError) as info:
        backend.open()
    assert info.value.code == "invalid_argument"
    assert attach_env.start_calls == []
    assert attach_env.chrome_calls == []
    assert backend._cdp is None
    assert backend._cdp_attached is False


def test_cdp_attach_post_connect_error_cleans_up(attach_env, monkeypatch):
    attach_env.tabs = [make_tab("file:///app/index.html", "LibrePen", "main")]
    backend, _ = make_backend(monkeypatch, cdp_url="http://127.0.0.1:9222")

    def fail_dialog():
        raise RuntimeError("handler boom")

    monkeypatch.setattr(backend, "_install_cdp_dialog_handlers", fail_dialog)
    with pytest.raises(ToolError) as info:
        backend.open()
    assert info.value.code == "cdp_attach_failed"
    assert "handler boom" in info.value.message
    assert attach_env.cdp_instances[0].quit_calls == 1
    assert backend._cdp is None
    assert backend._cdp_attached is False
    assert backend.cdp_target is None
    assert attach_env.start_calls[0]["loop"].is_closed() is True


def test_cdp_attach_capture_logs_installs_log_handlers(attach_env, monkeypatch):
    attach_env.tabs = [make_tab("file:///app/index.html", "LibrePen", "main")]
    backend = BrowserBackend(
        "cdp", "", True, capture_logs=True, cdp_url="http://127.0.0.1:9222"
    )
    calls = []
    monkeypatch.setattr(
        backend, "_install_cdp_dialog_handlers", lambda: calls.append("dialog")
    )
    monkeypatch.setattr(backend, "_install_cdp_log_handlers", lambda: calls.append("logs"))
    backend.open()
    assert calls == ["dialog", "logs"]
    backend.quit()


def test_cdp_attach_refreshes_targets_when_initially_empty(attach_env, monkeypatch):
    tab = make_tab("file:///app/index.html", "LibrePen", "main")
    attach_env.tabs = []
    attach_env.on_update = lambda driver: setattr(driver, "tabs", [tab])
    backend, _ = make_backend(monkeypatch, cdp_url="http://127.0.0.1:9222")
    backend.open()
    assert attach_env.driver.update_calls == 1
    assert backend.cdp_target["target_id"] == "main"
    assert backend._cdp.page is tab
    backend.quit()


def test_quit_on_attached_detaches_without_touching_driver(attach_env, monkeypatch):
    attach_env.tabs = [make_tab("file:///app/index.html", "LibrePen", "main")]
    backend, _ = make_backend(monkeypatch, cdp_url="http://127.0.0.1:9222")
    backend.open()
    cdp = backend._cdp
    driver = attach_env.driver
    sentinel = SimpleNamespace(
        quit=lambda: pytest.fail("driver quit must not be touched"),
        stop=lambda: pytest.fail("driver stop must not be touched"),
    )
    backend._driver = sentinel
    backend.quit()
    assert cdp.quit_calls == 1
    assert driver.stop_calls == 0
    assert driver.quit_calls == 0
    assert backend._cdp is None
    assert backend._cdp_attached is False
    assert backend.cdp_target is None
    assert backend._driver is sentinel
    assert attach_env.start_calls[0]["loop"].is_closed() is True
    backend._driver = None
    backend.quit()
    assert cdp.quit_calls == 1


def test_quit_on_attached_clears_state_when_detach_raises(attach_env, monkeypatch):
    attach_env.tabs = [make_tab("file:///app/index.html", "LibrePen", "main")]
    backend, _ = make_backend(monkeypatch, cdp_url="http://127.0.0.1:9222")
    backend.open()
    cdp = backend._cdp
    cdp.quit_error = RuntimeError("already detached")
    backend.quit()
    assert cdp.quit_calls == 1
    assert backend._cdp is None
    assert backend._cdp_attached is False
    assert backend.cdp_target is None
    assert attach_env.start_calls[0]["loop"].is_closed() is True


def test_backend_without_cdp_url_is_not_attached():
    backend = BrowserBackend("cdp", "", True)
    assert backend.cdp_url is None
    assert backend.target_url_contains is None
    assert backend.target_title_contains is None
    assert backend._cdp_attached is False
    assert backend.cdp_target is None
    blank = BrowserBackend("cdp", "", True, cdp_url="   ")
    assert blank.cdp_url is None
    assert blank._cdp_attached is False
