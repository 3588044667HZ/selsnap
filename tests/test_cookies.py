import json

import pytest

from selsnap.audit import sanitize_arguments
from selsnap.errors import ToolError
from selsnap.server import _clean_cookie, _resolve_within, _validate_cookies


def test_clean_cookie_and_validation():
    cookie = _clean_cookie(
        {
            "name": "sid",
            "value": "v",
            "domain": ".example.com",
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "sameSite": "Lax",
            "expires": 123.5,
        }
    )
    assert cookie["name"] == "sid"
    assert cookie["sameSite"] == "Lax"
    assert cookie["httpOnly"] is True
    with pytest.raises(ToolError):
        _clean_cookie({"name": "", "value": "v"})
    with pytest.raises(ToolError):
        _clean_cookie({"name": "a", "value": 1})
    with pytest.raises(ToolError):
        _clean_cookie({"name": "a", "value": "v", "sameSite": "Bad"})
    with pytest.raises(ToolError):
        _clean_cookie({"name": "a", "value": "v", "expires": "soon"})
    with pytest.raises(ToolError):
        _validate_cookies("nope")
    with pytest.raises(ToolError):
        _validate_cookies([{}] * 501)


def test_cookie_values_redacted_in_audit():
    args = sanitize_arguments(
        "cookies",
        {
            "session": "s",
            "action": "import",
            "cookies": [
                {"name": "sid", "value": "super-secret", "domain": "x"}
            ],
        },
    )
    rendered = json.dumps(args)
    assert "super-secret" not in rendered
    assert "sid" in rendered
    assert "x" in rendered


def test_resolve_within_sandbox(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    target = allowed / "a.txt"
    target.write_text("x", encoding="utf-8")
    assert _resolve_within(str(target), [str(allowed)]) == target.resolve()
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(ToolError) as info:
        _resolve_within(str(outside), [str(allowed)])
    assert info.value.code == "policy_blocked"
