import base64

import pytest

from selsnap.backend import (
    BrowserBackend,
    CLICK_JS,
    FILL_JS,
    FORM_STATE_JS,
    decode_response_body,
)
from selsnap.errors import ToolError
from selsnap.logs import LogCollector


def backend() -> BrowserBackend:
    return BrowserBackend("standard", "", True)


class TimeoutException(Exception):
    pass


class FakeDriver:
    def __init__(self, error=None):
        self.error = error
        self.url = None

    def get(self, url):
        if self.error is not None:
            raise self.error
        self.url = url


class FakeAlert:
    text = "confirm?"

    def __init__(self):
        self.accepted = False
        self.dismissed = False
        self.keys = []

    def accept(self):
        self.accepted = True

    def dismiss(self):
        self.dismissed = True

    def send_keys(self, text):
        self.keys.append(text)


class FakeSwitchTo:
    def __init__(self):
        self.open = False
        self.alert_obj = FakeAlert()

    @property
    def alert(self):
        if not self.open:
            raise RuntimeError("no such alert")
        return self.alert_obj


class FakeDriverWithAlert:
    def __init__(self):
        self.switch_to = FakeSwitchTo()


def test_decode_response_body_plain_and_base64():
    assert decode_response_body("hello") == "hello"
    assert decode_response_body(None) == ""
    encoded = base64.b64encode('{"ok": true}'.encode("utf-8")).decode("ascii")
    assert decode_response_body(encoded, True) == '{"ok": true}'
    assert decode_response_body("not-base64", True) == "not-base64"


def test_navigate_success_returns_full_result():
    instance = backend()
    instance._driver = FakeDriver()
    result = instance.navigate("https://example.test/")
    assert result == {
        "partial": False,
        "timed_out": False,
        "reason": None,
        "message": None,
    }
    assert instance._driver.url == "https://example.test/"


def test_navigate_timeout_returns_partial_without_raising():
    instance = backend()
    instance._driver = FakeDriver(TimeoutException("load timeout"))
    calls = []

    def ready(timeout):
        calls.append(timeout)
        return {"ready": "loading"}

    instance.wait_document_ready = ready
    result = instance.navigate("https://slow.test/")
    assert result["partial"] is True
    assert result["timed_out"] is True
    assert result["reason"] == "page_load"
    assert "slow.test" in result["message"]
    assert calls == [2.0]


def test_navigate_non_timeout_raises_navigation_failed():
    instance = backend()
    instance._driver = FakeDriver(RuntimeError("boom"))
    with pytest.raises(ToolError) as info:
        instance.navigate("https://bad.test/")
    assert info.value.code == "navigation_failed"


def test_auto_dialog_defaults():
    instance = backend()
    assert instance.auto_dialog == "off"
    custom = BrowserBackend("standard", "", True, auto_dialog="dismiss")
    assert custom.auto_dialog == "dismiss"


def test_translate_error_dialog_mapping_is_narrow():
    instance = backend()
    overlay = instance._translate_error(
        RuntimeError("custom dialog overlay covers the target"), "e1"
    )
    assert overlay.code == "action_failed"
    marker = instance._translate_error(
        RuntimeError("unexpected alert open: x"), "e1"
    )
    assert marker.code == "dialog_open"

    class UnexpectedAlertPresentException(Exception):
        pass

    named = instance._translate_error(
        UnexpectedAlertPresentException("blocked"), "e1"
    )
    assert named.code == "dialog_open"


def test_wait_dialog_polls_until_present():
    instance = backend()
    calls = {"count": 0}

    def has_dialog():
        calls["count"] += 1
        return calls["count"] >= 3

    instance.has_dialog = has_dialog
    instance.dialog_info = lambda: {"type": "native", "message": "hi"}
    assert instance.wait_dialog(1.0) == {"type": "native", "message": "hi"}
    assert calls["count"] == 3


def test_wait_dialog_returns_none_on_empty():
    instance = backend()
    instance.has_dialog = lambda: False
    assert instance.wait_dialog(0.1) is None


def test_selenium_dialog_cache_and_lost_distinction():
    instance = backend()
    driver = FakeDriverWithAlert()
    instance._driver = driver
    assert instance.has_dialog() is False
    assert instance.dialog_info() is None
    driver.switch_to.open = True
    assert instance.has_dialog() is True
    driver.switch_to.open = False
    assert instance.dialog_info() == {"type": "native", "message": "confirm?"}
    driver.switch_to.open = True
    info = instance.handle_dialog("accept")
    assert info == {"type": "native", "message": "confirm?"}
    assert driver.switch_to.alert_obj.accepted is True
    assert instance._dialog_info is None
    driver.switch_to.open = False
    assert instance.dialog_info() is None


def test_fill_ref_masks_password_and_shapes_result():
    instance = backend()
    instance.execute_script = lambda expression: {
        "found": True,
        "editable": True,
        "tag": "input",
        "type": "password",
        "value": "secret-value",
        "verified": True,
        "validation_message": "",
        "form_error": "密码太短",
        "doc_id": "d1",
    }
    result = instance.fill_ref("e1", "secret-value")
    assert result["found"] is True
    assert result["editable"] is True
    assert result["tag"] == "input"
    assert result["type"] == "password"
    assert result["value"] == "•••"
    assert result["value_len"] == len("secret-value")
    assert result["verified"] is True
    assert result["form_error"] == "密码太短"
    assert result["doc_id"] == "d1"


def test_fill_ref_clips_non_password_value():
    instance = backend()
    instance.execute_script = lambda expression: {
        "found": True,
        "editable": True,
        "tag": "input",
        "type": "text",
        "value": "y" * 300,
        "verified": False,
        "doc_id": "d1",
    }
    result = instance.fill_ref("e1", "y" * 300)
    assert len(result["value"]) == 200
    assert result["value_len"] == 300
    assert result["verified"] is False


def test_fill_ref_not_found_returns_shape():
    instance = backend()
    instance.execute_script = lambda expression: {
        "found": False,
        "reason": "not_found",
        "doc_id": "d1",
    }
    result = instance.fill_ref("missing", "x")
    assert result["found"] is False
    assert result["editable"] is False
    assert result["value"] == ""
    assert result["value_len"] == 0


def test_form_state_passthrough_and_type_guard():
    instance = backend()
    payload = {
        "doc_id": "d1",
        "url": "https://x/form",
        "count": 0,
        "fields": [],
        "errors": [],
    }
    instance.execute_script = lambda expression: payload
    assert instance.form_state() == payload
    instance.execute_script = lambda expression: None
    with pytest.raises(ToolError) as info:
        instance.form_state()
    assert info.value.code == "action_failed"


def test_click_ref_js_fallback_success():
    instance = backend()
    instance._driver = object()

    def fail(ref, fn):
        raise ToolError("not_actionable", "covered")

    instance._run_native = fail
    instance.execute_script = lambda expression: {
        "clicked": True,
        "reason": None,
    }
    assert instance.click_ref("e1") == {"via": "js"}


def test_click_ref_js_fallback_failure_reraises_original():
    instance = backend()
    instance._driver = object()

    def fail(ref, fn):
        raise ToolError("action_failed", "boom")

    instance._run_native = fail
    instance.execute_script = lambda expression: {
        "clicked": False,
        "reason": "disabled",
    }
    with pytest.raises(ToolError) as info:
        instance.click_ref("e1")
    assert info.value.code == "action_failed"


def test_click_ref_stale_ref_skips_js_fallback():
    instance = backend()
    instance._driver = object()
    calls = []

    def fail(ref, fn):
        raise ToolError("stale_ref", "gone")

    def script(expression):
        calls.append(expression)
        return {"clicked": True}

    instance._run_native = fail
    instance.execute_script = script
    with pytest.raises(ToolError) as info:
        instance.click_ref("e1")
    assert info.value.code == "stale_ref"
    assert calls == []


def test_js_constants_use_native_setters_and_dispatch():
    assert "HTMLInputElement.prototype" in FILL_JS
    assert "HTMLTextAreaElement.prototype" in FILL_JS
    assert "contenteditable" in FILL_JS
    assert "contextmenu" in CLICK_JS
    assert "data-mcp-ref" in FORM_STATE_JS
    assert "100" in FORM_STATE_JS


def test_backend_network_logs_forwards_include_flags():
    instance = backend()
    instance.poll_logs = lambda: None
    instance.logs = LogCollector()
    instance.logs.on_request("1", "GET", "https://x/err", "Fetch", None, 1.0)
    instance.logs.on_response("1", 500, "text/plain", 1.1, {"X-Trace": "t"})
    instance.logs.on_body("1", '{"token": "abc"}')
    default = instance.network_logs()[0]
    assert "headers" not in default
    assert "•••" in default["body"]
    hidden = instance.network_logs(include_body=False, include_headers=True)[0]
    assert "body" not in hidden
    assert hidden["headers"]["X-Trace"] == "t"
