from types import SimpleNamespace

import pytest

from selsnap.cdp_attach import (
    CdpEndpoint,
    is_devtools_target,
    normalize_target_filter,
    parse_cdp_url,
    select_target,
    target_info,
)
from selsnap.errors import ToolError


def tab(url, title="", target_id="id1", type_="page"):
    return SimpleNamespace(
        target=SimpleNamespace(type_=type_, url=url, title=title, target_id=target_id)
    )


def test_parse_cdp_url_http_forms():
    assert parse_cdp_url("http://127.0.0.1:9222") == CdpEndpoint(
        host="127.0.0.1", port=9222, target_id=None, raw="http://127.0.0.1:9222"
    )
    assert parse_cdp_url("http://localhost:9333/") == CdpEndpoint(
        host="localhost", port=9333, target_id=None, raw="http://localhost:9333/"
    )
    endpoint = parse_cdp_url("http://127.0.0.1:9222/json/list")
    assert endpoint.host == "127.0.0.1" and endpoint.port == 9222
    assert endpoint.target_id is None
    assert parse_cdp_url("http://127.0.0.1").port == 9222
    assert parse_cdp_url("http://[::1]:9222").host == "::1"


def test_parse_cdp_url_websocket_forms():
    page = parse_cdp_url("ws://127.0.0.1:9222/devtools/page/ABC123")
    assert page.host == "127.0.0.1" and page.port == 9222
    assert page.target_id == "ABC123"
    browser = parse_cdp_url("ws://localhost:9222/devtools/browser/xyz")
    assert browser.target_id is None
    plain = parse_cdp_url("ws://127.0.0.1:9222")
    assert plain.target_id is None


@pytest.mark.parametrize(
    "value,code",
    [
        (None, "invalid_argument"),
        ("", "invalid_argument"),
        ("ftp://127.0.0.1:9222", "invalid_argument"),
        ("https://127.0.0.1:9222", "invalid_argument"),
        ("http://192.168.1.10:9222", "policy_blocked"),
        ("http://example.com:9222", "policy_blocked"),
        ("http://127.0.0.1:99999", "invalid_argument"),
        ("ws://127.0.0.1/devtools/page/x", "invalid_argument"),
        ("http://:9222", "invalid_argument"),
    ],
)
def test_parse_cdp_url_rejects_invalid(value, code):
    with pytest.raises(ToolError) as info:
        parse_cdp_url(value)
    assert info.value.code == code


def test_normalize_target_filter():
    assert normalize_target_filter(None, "f") is None
    assert normalize_target_filter(" index.html ", "f") == "index.html"
    with pytest.raises(ToolError) as info:
        normalize_target_filter("", "f")
    assert info.value.code == "invalid_argument"
    with pytest.raises(ToolError):
        normalize_target_filter("x" * 201, "f")
    with pytest.raises(ToolError):
        normalize_target_filter(123, "f")


def test_target_info_and_devtools_detection():
    info = target_info(tab("file:///app/index.html", "LibrePen", "t1"))
    assert info == {
        "target_id": "t1",
        "type": "page",
        "url": "file:///app/index.html",
        "title": "LibrePen",
    }
    assert is_devtools_target({"url": "devtools://devtools/bundled/inspector.html", "title": ""})
    assert is_devtools_target({"url": "chrome-devtools://x", "title": ""})
    assert is_devtools_target({"url": "http://x", "title": "DevTools - foo"})
    assert not is_devtools_target({"url": "file:///app/index.html", "title": "LibrePen"})
    dict_tab = {"type": "page", "url": "http://a", "title": "A", "targetId": "t9"}
    assert target_info(dict_tab)["target_id"] == "t9"


def test_select_target_unique_and_filters():
    tabs = [
        tab("devtools://devtools/bundled/inspector.html", "DevTools", "dev"),
        tab("file:///app/index.html", "LibrePen", "main"),
        tab("file:///app/settings.html", "Settings", "settings"),
    ]
    endpoint = CdpEndpoint("127.0.0.1", 9222, raw="http://127.0.0.1:9222")
    selected, info = select_target(tabs, endpoint, target_url_contains="index.html")
    assert info["target_id"] == "main"
    assert selected.target.target_id == "main"
    _, info2 = select_target(tabs, endpoint, target_title_contains="librepen")
    assert info2["target_id"] == "main"
    by_id = CdpEndpoint("127.0.0.1", 9222, target_id="settings", raw="ws://...")
    _, info3 = select_target(tabs, by_id)
    assert info3["target_id"] == "settings"


def test_select_target_ambiguous_not_found_and_devtools_only():
    tabs = [
        tab("devtools://devtools/bundled/inspector.html", "DevTools", "dev"),
        tab("file:///app/a.html", "A", "a"),
        tab("file:///app/b.html", "B", "b"),
    ]
    endpoint = CdpEndpoint("127.0.0.1", 9222, raw="http://127.0.0.1:9222")
    with pytest.raises(ToolError) as info:
        select_target(tabs, endpoint)
    assert info.value.code == "cdp_target_ambiguous"
    assert len(info.value.details["candidates"]) == 2

    with pytest.raises(ToolError) as info:
        select_target(tabs, endpoint, target_url_contains="missing")
    assert info.value.code == "cdp_target_not_found"
    assert len(info.value.details["available"]) == 2

    only_devtools = [tab("devtools://devtools/bundled/inspector.html", "DevTools", "dev")]
    with pytest.raises(ToolError) as info:
        select_target(only_devtools, endpoint)
    assert info.value.code == "cdp_target_not_found"
    assert info.value.details["available"] == []
