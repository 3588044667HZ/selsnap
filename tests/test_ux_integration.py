import pytest

from selsnap.actions import ActionRunner
from selsnap.backend import BrowserBackend
from selsnap.config import Settings
from selsnap.errors import ToolError
from selsnap.server import _public_snapshot


def _flat_tree():
    return {
        "type": "element",
        "role": "document",
        "name": "Login",
        "ref": "",
        "attrs": {},
        "children": [
            {
                "type": "element",
                "role": "textbox",
                "name": "Username",
                "ref": "e1",
                "attrs": {"type": "text"},
                "children": [],
            },
            {
                "type": "element",
                "role": "button",
                "name": "Sign in",
                "ref": "e2",
                "attrs": {},
                "children": [],
            },
        ],
    }


class SnapshotBackend(BrowserBackend):
    def __init__(self):
        super().__init__("standard", "", True)
        self.expressions = []

    def execute_script(self, expression):
        self.expressions.append(expression)
        if "const PREFER_INTERACTIVE" in expression:
            return {
                "doc_id": "d1",
                "url": "https://spa.test/login",
                "title": "Login",
                "stats": {
                    "total_elements": 20,
                    "visible_elements": 12,
                    "included_nodes": 2,
                    "max_nodes": 100,
                    "truncated": False,
                    "ref_counter": 2,
                    "interactive_count": 2,
                    "mode": "dom",
                },
                "tree": _flat_tree(),
            }
        return {
            "doc_id": "d1",
            "url": "https://spa.test/login",
            "title": "Login",
            "stats": {
                "total_elements": 20,
                "visible_elements": 12,
                "included_nodes": 0,
                "max_nodes": 100,
                "truncated": False,
                "ref_counter": 0,
            },
            "tree": None,
        }


def test_snapshot_auto_falls_back_to_dom():
    backend = SnapshotBackend()

    result = backend.snapshot(100, 4000, ref_base=0, mode="auto")

    assert result["mode"] == "dom"
    assert result["requested_mode"] == "auto"
    assert result["interactive_count"] == 2
    assert result["stats"]["mode"] == "dom"
    assert 'button "Sign in" [e2]' in result["snapshot"]
    assert len(backend.expressions) == 2


class WeakSemanticBackend(SnapshotBackend):
    def execute_script(self, expression):
        self.expressions.append(expression)
        if "const PREFER_INTERACTIVE" in expression:
            return {
                "doc_id": "d1",
                "url": "https://spa.test/",
                "title": "SPA",
                "stats": {
                    "total_elements": 10,
                    "visible_elements": 8,
                    "included_nodes": 2,
                    "max_nodes": 100,
                    "truncated": False,
                    "ref_counter": 2,
                    "interactive_count": 2,
                },
                "tree": _flat_tree(),
            }
        return {
            "doc_id": "d1",
            "url": "https://spa.test/",
            "title": "SPA",
            "stats": {
                "total_elements": 10,
                "visible_elements": 8,
                "included_nodes": 1,
                "max_nodes": 100,
                "truncated": False,
                "ref_counter": 1,
            },
            "tree": {
                "type": "element",
                "role": "document",
                "name": "",
                "ref": "",
                "attrs": {},
                "children": [
                    {
                        "type": "element",
                        "role": "heading",
                        "name": "Welcome",
                        "ref": "e1",
                        "attrs": {"level": 1},
                        "children": [],
                    }
                ],
            },
        }


def test_snapshot_auto_falls_back_when_semantic_has_no_controls():
    backend = WeakSemanticBackend()

    result = backend.snapshot(100, 4000, ref_base=0, mode="auto")

    assert result["mode"] == "dom"
    assert result["interactive_count"] == 2
    assert len(backend.expressions) == 2


def test_snapshot_auto_keeps_semantic_when_dom_is_not_richer():
    class TextOnlyBackend(WeakSemanticBackend):
        def execute_script(self, expression):
            data = super().execute_script(expression)
            if "const PREFER_INTERACTIVE" in expression:
                data["stats"]["interactive_count"] = 0
                data["tree"] = {
                    "type": "element",
                    "role": "document",
                    "name": "",
                    "ref": "",
                    "attrs": {},
                    "children": [
                        {"type": "element", "role": "div", "name": "hello", "ref": "e1", "attrs": {}, "children": []}
                    ],
                }
            return data

    backend = TextOnlyBackend()

    result = backend.snapshot(100, 4000, ref_base=0, mode="auto")

    assert result["mode"] == "semantic"
    assert result["interactive_count"] == 0
    assert 'heading "Welcome" [e1]' in result["snapshot"]
    assert len(backend.expressions) == 2


def test_snapshot_semantic_mode_does_not_fall_back():
    backend = SnapshotBackend()

    result = backend.snapshot(100, 4000, ref_base=0, mode="semantic")

    assert result["mode"] == "semantic"
    assert result["snapshot"] == ""
    assert result["requested_mode"] == "semantic"
    assert len(backend.expressions) == 1


def test_public_snapshot_surfaces_mode_and_interactive_count():
    payload = _public_snapshot(
        {
            "doc_id": "d1",
            "url": "https://spa.test/",
            "title": "SPA",
            "mode": "dom",
            "interactive_count": 3,
            "snapshot": '- button "Go" [e1]',
            "stats": {"mode": "dom", "interactive_count": 3},
            "tree": {"type": "element"},
        }
    )

    assert payload["mode"] == "dom"
    assert payload["interactive_count"] == 3
    assert "tree" not in payload
    assert "diagnostics" not in payload


class FakeActor:
    def __init__(self, backend, auto_dialog="off"):
        self.backend = backend
        self.auto_dialog = auto_dialog
        self.last_doc_id = "d1"
        self.last_tree = None
        self.last_snapshot_text = ""
        self.last_url = ""
        self.ref_counter = 0

    @property
    def next_ref_base(self):
        return self.ref_counter

    def record_snapshot(self, result):
        self.last_doc_id = result.get("doc_id")
        self.last_tree = result.get("tree")
        self.last_snapshot_text = result.get("snapshot") or ""
        self.last_url = result.get("url") or ""


class FormBackend:
    def __init__(self):
        self.dialog_open = False
        self.handled = []

    def doc_id(self):
        return "d1"

    def scroll_ref_into_view(self, ref):
        return {"found": True}

    def probe_ref(self, ref):
        return {
            "found": True,
            "visible": True,
            "in_viewport": True,
            "disabled": False,
            "covered": False,
            "editable": True,
            "tag": "input",
            "rect": {"x": 0, "y": 0, "width": 100, "height": 20},
        }

    def has_dialog(self):
        return self.dialog_open

    def dialog_info(self):
        if not self.dialog_open:
            return None
        return {"type": "confirm", "message": "Delete item?"}

    def wait_dialog(self, timeout=1.5):
        return self.dialog_info()

    def handle_dialog(self, action, text=None):
        info = self.dialog_info() or {"type": "native", "message": ""}
        self.handled.append(action)
        self.dialog_open = False
        return info

    def fill_ref(self, ref, value, clear=True, verify=True):
        return {
            "found": True,
            "editable": True,
            "tag": "input",
            "type": "text",
            "value": value,
            "value_len": len(value),
            "verified": True,
            "validation_message": "",
            "form_error": "",
            "doc_id": "d1",
        }

    def click_ref(self, ref, button="left", count=1):
        self.dialog_open = True
        return {"via": "js"}

    def settle(self, timeout):
        return {"settled": True}

    def snapshot(self, max_nodes, max_chars, ref_base=0, mode="auto", prefer=None):
        return {
            "doc_id": "d1",
            "url": "https://spa.test/form",
            "title": "Form",
            "mode": "dom",
            "requested_mode": "auto",
            "interactive_count": 2,
            "snapshot": '- textbox "Name" [e1]',
            "stats": {"ref_counter": 2, "interactive_count": 2, "mode": "dom"},
            "tree": _flat_tree(),
        }


def test_action_fill_returns_verification_and_form_error():
    backend = FormBackend()
    runner = ActionRunner(FakeActor(backend), Settings())

    result = runner.fill("e1", "stockuser")

    assert result["action"] == "fill"
    assert result["value"] == "stockuser"
    assert result["verified"] is True
    assert result["form_error"] is None


def test_action_dialog_off_reports_dialog_details():
    backend = FormBackend()
    runner = ActionRunner(FakeActor(backend, auto_dialog="off"), Settings())

    with pytest.raises(ToolError) as info:
        runner.click("e1")

    assert info.value.code == "dialog_open"
    assert info.value.details["dialog"]["message"] == "Delete item?"
    assert info.value.details["action_performed"] is True


def test_action_dialog_auto_accept_returns_dialog_info():
    backend = FormBackend()
    runner = ActionRunner(FakeActor(backend, auto_dialog="accept"), Settings())

    result = runner.click("e1")

    assert backend.handled == ["accept"]
    assert result["auto"] is True
    assert result["dialog_action"] == "accept"
    assert result["dialog"]["message"] == "Delete item?"
