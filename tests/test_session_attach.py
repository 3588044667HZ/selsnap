import inspect

import pytest

from selsnap import server, sessions
from selsnap.config import Settings
from selsnap.errors import ToolError
from selsnap.sessions import SessionActor, SessionRegistry, profile_owner_path


class FakeBackend:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.quit_count = 0
        self.cdp_target = None

    def open(self):
        return "fake-1"

    def quit(self):
        self.quit_count += 1

    def poll_logs(self):
        return None


def make_actor(**kwargs):
    settings = Settings(idle_timeout=0)
    return SessionActor("s", "standard", True, settings, owner="a", **kwargs)


def test_actor_passes_cdp_kwargs_only_when_attached():
    captured = []

    class CaptureBackend(FakeBackend):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            captured.append(kwargs)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(sessions, "BrowserBackend", CaptureBackend)
    try:
        make_actor()
        assert "cdp_url" not in captured[-1]
        assert "target_url_contains" not in captured[-1]
        assert "target_title_contains" not in captured[-1]

        make_actor(
            cdp_url=" http://127.0.0.1:9222 ",
            target_url_contains="example",
            target_title_contains="Demo",
        )
        kwargs = captured[-1]
        assert kwargs["cdp_url"] == "http://127.0.0.1:9222"
        assert kwargs["target_url_contains"] == "example"
        assert kwargs["target_title_contains"] == "Demo"
    finally:
        monkeypatch.undo()


def test_actor_info_and_suspend_when_attached():
    actor = make_actor(
        cdp_url="ws://127.0.0.1:9222/devtools/page/ABC",
        target_url_contains="foo",
    )
    target = {"target_id": "ABC", "url": "http://x/foo", "title": "Foo"}
    actor.backend.cdp_target = target
    info = actor.info()
    assert info["attached"] is True
    assert info["cdp_url"] == "ws://127.0.0.1:9222/devtools/page/ABC"
    assert info["target"] == target
    assert actor.suspend() is False
    assert actor.suspend(if_idle_for=0) is False
    assert actor.suspended is False


def test_actor_info_defaults_not_attached():
    actor = make_actor()
    actor.backend = FakeBackend()
    info = actor.info()
    assert info["attached"] is False
    assert info["cdp_url"] is None
    assert info["target"] is None


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"mode": "standard", "cdp_url": "http://127.0.0.1:9222"}, "invalid_argument"),
        ({"mode": "uc", "cdp_url": "http://127.0.0.1:9222"}, "invalid_argument"),
        ({"mode": "cdp", "cdp_url": "http://192.168.1.10:9222"}, "policy_blocked"),
        ({"mode": "cdp", "cdp_url": "http://example.com:9222"}, "policy_blocked"),
        ({"mode": "cdp", "cdp_url": ""}, "invalid_argument"),
        ({"mode": "cdp", "cdp_url": "   "}, "invalid_argument"),
        ({"mode": "cdp", "cdp_url": "ftp://127.0.0.1:9222"}, "invalid_argument"),
        ({"mode": "cdp", "target_url_contains": "x"}, "invalid_argument"),
        ({"mode": "cdp", "target_title_contains": "x"}, "invalid_argument"),
        ({"mode": "standard", "target_url_contains": "x"}, "invalid_argument"),
        (
            {
                "mode": "cdp",
                "cdp_url": "http://127.0.0.1:9222",
                "target_url_contains": "  ",
            },
            "invalid_argument",
        ),
        (
            {
                "mode": "cdp",
                "cdp_url": "http://127.0.0.1:9222",
                "target_title_contains": "",
            },
            "invalid_argument",
        ),
    ],
)
def test_registry_validation_before_launch(kwargs, code, monkeypatch):
    def boom(*args, **kw):
        raise AssertionError("不应创建 backend")

    monkeypatch.setattr(sessions, "BrowserBackend", boom)
    registry = SessionRegistry(Settings(idle_timeout=0))
    with pytest.raises(ToolError) as info:
        registry.open("s", **kwargs)
    assert info.value.code == code


def test_registry_attached_open_skips_pool_and_profile(monkeypatch):
    captured = []

    class CaptureBackend(FakeBackend):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            captured.append(kwargs)

    monkeypatch.setattr(sessions, "BrowserBackend", CaptureBackend)
    settings = Settings(idle_timeout=0)
    registry = SessionRegistry(settings)
    info = registry.open(
        "att",
        mode="cdp",
        cdp_url="http://127.0.0.1:9222",
        target_url_contains="foo",
    )
    assert info["attached"] is True
    assert info["cdp_url"] == "http://127.0.0.1:9222"
    assert info["reused"] is False
    assert "att" not in registry._permit_held
    assert "att" not in registry._profile_owners
    assert not profile_owner_path(settings, "att").exists()
    assert captured[-1]["cdp_url"] == "http://127.0.0.1:9222"
    assert captured[-1]["target_url_contains"] == "foo"

    reused = registry.open(
        "att",
        mode="cdp",
        cdp_url="  http://127.0.0.1:9222  ",
        target_url_contains="bar",
    )
    assert reused["reused"] is True
    assert len(captured) == 1

    with pytest.raises(ToolError) as info:
        registry.open(
            "att", mode="cdp", cdp_url="http://127.0.0.1:9333"
        )
    assert info.value.code == "invalid_argument"

    closed = registry.close("att")
    assert closed["closed"] is True
    assert registry._pool._value == settings.pool_size


def test_registry_attached_start_failure_cleans_up(monkeypatch):
    class FailBackend(FakeBackend):
        def open(self):
            raise ToolError("cdp_target_not_found", "未找到匹配的 CDP page 目标")

    monkeypatch.setattr(sessions, "BrowserBackend", FailBackend)
    settings = Settings(idle_timeout=0)
    registry = SessionRegistry(settings)
    with pytest.raises(ToolError) as info:
        registry.open("att", mode="cdp", cdp_url="http://127.0.0.1:9222")
    assert info.value.code == "cdp_target_not_found"
    assert registry.peek("att") is None
    assert "att" not in registry._permit_held
    assert registry._pool._value == settings.pool_size


def test_server_session_open_signature_and_forwarding(monkeypatch):
    params = inspect.signature(server.session_open).parameters
    for name in ("cdp_url", "target_url_contains", "target_title_contains"):
        assert name in params

    calls = []

    class FakeRegistry:
        def open(self, *args, **kwargs):
            calls.append((args, kwargs))
            return {"name": args[0] if args else kwargs.get("name")}

    monkeypatch.setattr(server, "_settings", Settings(idle_timeout=0))
    monkeypatch.setattr(server, "_get_registry", lambda: FakeRegistry())
    result = server.session_open(
        "att",
        mode="cdp",
        cdp_url="http://127.0.0.1:9222",
        target_url_contains="foo",
        target_title_contains="Bar",
    )
    assert result["ok"] is True
    args, kwargs = calls[-1]
    assert args[:2] == ("att", "cdp")
    assert kwargs["cdp_url"] == "http://127.0.0.1:9222"
    assert kwargs["target_url_contains"] == "foo"
    assert kwargs["target_title_contains"] == "Bar"

    server.session_open("plain")
    _, kwargs = calls[-1]
    assert kwargs["cdp_url"] is None
    assert kwargs["target_url_contains"] is None
    assert kwargs["target_title_contains"] is None
