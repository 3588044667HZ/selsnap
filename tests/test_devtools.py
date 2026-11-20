import pytest
from PIL import Image

from selsnap.backend import BrowserBackend
from selsnap.elements import (
    normalize_selector,
    validate_kind,
    validate_limit,
    validate_ref,
    validate_selector,
)
from selsnap.errors import ToolError
from selsnap.screenshots import _normalize_format, _validate_clip
from selsnap.snapshot import snapshot_diagnostics
from selsnap.waits import wait_for


def test_snapshot_diagnostics_no_dom():
    result = {"snapshot": "", "stats": {"total_elements": 0}}
    diag = snapshot_diagnostics(result)
    assert diag["empty"] is True
    assert diag["reason"] == "no_dom"


def test_snapshot_diagnostics_all_hidden():
    result = {
        "snapshot": "",
        "stats": {"total_elements": 5, "visible_elements": 0},
    }
    assert snapshot_diagnostics(result)["reason"] == "all_hidden"


def test_snapshot_diagnostics_no_meaningful_nodes():
    result = {
        "snapshot": "",
        "stats": {
            "total_elements": 5,
            "visible_elements": 5,
            "included_nodes": 0,
        },
    }
    assert snapshot_diagnostics(result)["reason"] == "no_meaningful_nodes"


def test_snapshot_diagnostics_render_budget():
    result = {
        "snapshot": "",
        "stats": {
            "total_elements": 5,
            "visible_elements": 5,
            "included_nodes": 3,
            "rendered_nodes": 0,
        },
    }
    assert snapshot_diagnostics(result)["reason"] == "render_budget"


def test_snapshot_diagnostics_non_empty():
    assert snapshot_diagnostics({"snapshot": "- button [e1]", "stats": {}})[
        "empty"
    ] is False


def test_selector_validators():
    assert validate_kind(None) == "css"
    assert validate_kind("XPATH") == "xpath"
    assert validate_kind("TEXT") == "text"
    with pytest.raises(ToolError):
        validate_kind("css2")
    assert validate_selector("#a") == "#a"
    with pytest.raises(ToolError):
        validate_selector("")
    with pytest.raises(ToolError):
        validate_selector("x" * 501)
    assert validate_limit(None) == 20
    assert validate_limit(50) == 50
    for value in (0, 51, True, "3"):
        with pytest.raises(ToolError):
            validate_limit(value)  # type: ignore[arg-type]


def test_normalize_text_selector():
    assert normalize_selector("text=资料范围") == ("资料范围", "text")
    assert normalize_selector('text="Hello World"') == ("Hello World", "text")
    assert normalize_selector("text='a b'") == ("a b", "text")
    assert normalize_selector("#id", "css") == ("#id", "css")
    assert normalize_selector("//a", "xpath") == ("//a", "xpath")
    assert normalize_selector("plain", "text") == ("plain", "text")
    with pytest.raises(ToolError):
        normalize_selector("text=")


def test_ref_validator():
    assert validate_ref(" e12 ") == "e12"
    for value in ("e", "12", "e1a"):
        with pytest.raises(ToolError):
            validate_ref(value)


def test_normalize_format():
    assert _normalize_format(None) == "png"
    assert _normalize_format("jpg") == "jpeg"
    assert _normalize_format("JPEG") == "jpeg"
    with pytest.raises(ToolError):
        _normalize_format("webp")


def test_validate_clip_crops_and_rejects():
    image = Image.new("RGB", (200, 100))
    assert _validate_clip(
        {"x": 10, "y": 10, "width": 50, "height": 20}, image, 1.0, 1.0
    ) == (10, 10, 60, 30)
    with pytest.raises(ToolError):
        _validate_clip({"x": 500, "y": 500, "width": 10, "height": 10}, image, 1.0, 1.0)
    with pytest.raises(ToolError):
        _validate_clip({"x": 0, "y": 0, "width": 0, "height": 10}, image, 1.0, 1.0)
    with pytest.raises(ToolError):
        _validate_clip("bad", image, 1.0, 1.0)


def test_wait_until_none_and_invalid():
    backend = BrowserBackend("standard", "", True)
    result = backend.wait_until("none")
    assert result["skipped"] is True
    with pytest.raises(ToolError):
        backend.wait_until("bogus")


class ListBackend:
    def __init__(self, result):
        self.result = result

    def execute_script(self, expression):
        return self.result


class FakeActor:
    last_doc_id = "d1"


def test_wait_for_text_success():
    backend = ListBackend(
        {
            "text_match": True,
            "selector_match": True,
            "ref_match": True,
            "url": "https://x/y",
            "ready": "complete",
            "resource_count": 1,
            "doc_id": "d1",
        }
    )
    result = wait_for(FakeActor(), backend, text="hello", timeout=0.5, poll=0.05)
    assert result["matched"]["text"] == "hello"
    assert result["state"]["url"] == "https://x/y"


def test_wait_for_requires_condition():
    backend = ListBackend({})
    with pytest.raises(ToolError):
        wait_for(FakeActor(), backend)


def test_wait_for_timeout():
    backend = ListBackend(
        {
            "text_match": False,
            "selector_match": True,
            "ref_match": True,
            "url": "https://x",
            "ready": "complete",
            "doc_id": "d1",
        }
    )
    with pytest.raises(ToolError) as info:
        wait_for(FakeActor(), backend, text="nope", timeout=0.2, poll=0.05)
    assert info.value.code == "timeout"
    assert info.value.details["last_state"]["url"] == "https://x"


def test_wait_for_invalid_selector_error():
    class BadBackend:
        def execute_script(self, expression):
            raise ValueError("Failed to execute querySelectorAll: not a valid selector")

    with pytest.raises(ToolError) as info:
        wait_for(FakeActor(), BadBackend(), selector="#bad(", timeout=0.5)
    assert info.value.code == "invalid_argument"
