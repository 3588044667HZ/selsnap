import pytest

from selsnap.errors import ToolError
from selsnap.snapshot import (
    SNAPSHOT_MODES,
    count_interactive_nodes,
    flatten_refs,
    render_snapshot,
    snapshot_diagnostics,
    snapshot_js,
    validate_snapshot_mode,
)


def test_renders_elements_text_and_attributes():
    data = {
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
                },
                {
                    "type": "element",
                    "role": "link",
                    "name": "Home",
                    "ref": "e2",
                    "attrs": {"href": "/home"},
                    "children": [],
                },
                {"type": "text", "text": "hello world"},
            ],
        }
    }

    text, stats = render_snapshot(data, max_chars=4000)

    assert '- heading "Welcome" [e1] level=1' in text
    assert '- link "Home" [e2] href="/home"' in text
    assert '- text "hello world"' in text
    assert stats["truncated"] is False
    assert stats["rendered_nodes"] == 4


def test_renders_nested_children_with_indentation():
    data = {
        "tree": {
            "type": "element",
            "role": "document",
            "name": "",
            "ref": "",
            "attrs": {},
            "children": [
                {
                    "type": "element",
                    "role": "list",
                    "name": "",
                    "ref": "e1",
                    "attrs": {},
                    "children": [
                        {
                            "type": "element",
                            "role": "listitem",
                            "name": "",
                            "ref": "e2",
                            "attrs": {},
                            "children": [
                                {
                                    "type": "element",
                                    "role": "link",
                                    "name": "Item",
                                    "ref": "e3",
                                    "attrs": {},
                                    "children": [],
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    }

    text, _ = render_snapshot(data, max_chars=4000)

    assert '- list [e1]:' in text
    assert '  - listitem [e2]:' in text
    assert '    - link "Item" [e3]' in text


def test_quotes_are_escaped():
    data = {
        "tree": {
            "type": "element",
            "role": "button",
            "name": 'He said "hi"',
            "ref": "e1",
            "attrs": {"value": 'a"b'},
            "children": [],
        }
    }

    text, _ = render_snapshot(data, max_chars=4000)

    assert '- button "He said \\"hi\\"" [e1] value="a\\"b"' in text


def test_truncates_at_char_budget():
    children = [
        {
            "type": "element",
            "role": "link",
            "name": f"item-{index}",
            "ref": f"e{index}",
            "attrs": {},
            "children": [],
        }
        for index in range(1, 50)
    ]
    data = {
        "tree": {
            "type": "element",
            "role": "document",
            "name": "",
            "ref": "",
            "attrs": {},
            "children": children,
        }
    }

    text, stats = render_snapshot(data, max_chars=300)

    assert stats["truncated"] is True
    assert "[truncated: rendered" in text
    assert len(text) < 400


def test_empty_tree_returns_empty_text():
    text, stats = render_snapshot({"tree": None}, max_chars=4000)

    assert text == ""
    assert stats["rendered_nodes"] == 0
    assert stats["truncated"] is False


def test_count_interactive_nodes_by_role():
    tree = {
        "type": "element",
        "role": "document",
        "children": [
            {"type": "element", "role": "button", "children": []},
            {
                "type": "element",
                "role": "form",
                "children": [
                    {"type": "element", "role": "textbox", "children": []},
                    {"type": "element", "role": "heading", "children": []},
                    {"type": "text", "text": "hi"},
                ],
            },
            {"type": "element", "role": "link", "children": []},
        ],
    }

    assert count_interactive_nodes(tree) == 3
    assert count_interactive_nodes(None) == 0


def test_validate_snapshot_mode_accepts():
    assert SNAPSHOT_MODES == ("auto", "semantic", "dom")
    assert validate_snapshot_mode(None) == "auto"
    assert validate_snapshot_mode("auto") == "auto"
    assert validate_snapshot_mode(" SEMANTIC ") == "semantic"
    assert validate_snapshot_mode("Dom") == "dom"


def test_validate_snapshot_mode_rejects():
    for value in ("", "js", "dom2", 3):
        with pytest.raises(ToolError) as info:
            validate_snapshot_mode(value)  # type: ignore[arg-type]
        assert info.value.code == "invalid_argument"
        hint = info.value.hint or ""
        assert "auto" in hint
        assert "semantic" in hint
        assert "dom" in hint


def test_snapshot_js_semantic_substitutes_placeholders():
    script = snapshot_js(42, 100)
    assert "const MAX_NODES = 42;" in script
    assert "const REF_BASE = 100;" in script
    assert "__MAX_NODES__" not in script
    assert "__REF_BASE__" not in script
    assert "data-mcp-doc" in script
    assert "data-mcp-ref-counter" in script


def test_snapshot_js_dom_substitutes_placeholders():
    script = snapshot_js(7, 3, mode="dom", prefer="interactive")
    assert "const MAX_NODES = 7;" in script
    assert "const REF_BASE = 3;" in script
    assert "const PREFER_INTERACTIVE = true;" in script
    assert "__MAX_NODES__" not in script
    assert "__REF_BASE__" not in script
    assert "__PREFER_INTERACTIVE__" not in script
    assert 'mode: "dom"' in script
    for keyword in ("interactive_count", "cursor", "tabindex", "role"):
        assert keyword in script


def test_snapshot_js_dom_prefer_defaults_false():
    script = snapshot_js(5, 0, mode="dom")
    assert "const PREFER_INTERACTIVE = false;" in script


def test_snapshot_js_ignores_prefer_in_semantic_mode():
    assert snapshot_js(5, 0, "semantic", "interactive") == snapshot_js(5, 0, "semantic")


def test_snapshot_js_auto_raises_value_error():
    with pytest.raises(ValueError):
        snapshot_js(10, 0, mode="auto")


def test_snapshot_js_rejects_invalid_mode():
    with pytest.raises(ToolError) as info:
        snapshot_js(10, 0, mode="bogus")
    assert info.value.code == "invalid_argument"


def test_snapshot_js_rejects_invalid_prefer():
    for value in ("text", "buttons", 1):
        with pytest.raises(ToolError) as info:
            snapshot_js(10, 0, "dom", value)  # type: ignore[arg-type]
        assert info.value.code == "invalid_argument"


def test_snapshot_diagnostics_no_meaningful_nodes_suggests_dom_mode():
    diag = snapshot_diagnostics(
        {
            "snapshot": "",
            "stats": {
                "total_elements": 5,
                "visible_elements": 5,
                "included_nodes": 0,
            },
        }
    )
    assert diag["reason"] == "no_meaningful_nodes"
    assert 'mode="dom"' in diag["hint"]


def test_snapshot_diagnostics_dom_without_interactive_nodes():
    diag = snapshot_diagnostics(
        {
            "snapshot": "",
            "stats": {
                "mode": "dom",
                "total_elements": 5,
                "visible_elements": 5,
                "included_nodes": 0,
                "interactive_count": 0,
            },
        }
    )
    assert diag["empty"] is True
    assert diag["reason"] == "no_meaningful_nodes"
    assert "interactive_count=0" in diag["hint"]


def test_renders_flat_dom_tree_and_refs():
    tree = {
        "type": "element",
        "role": "document",
        "name": "Demo",
        "ref": "",
        "attrs": {},
        "children": [
            {
                "type": "element",
                "role": "button",
                "name": "Save",
                "ref": "e101",
                "attrs": {"type": "submit"},
                "children": [],
            },
            {
                "type": "element",
                "role": "link",
                "name": "Docs",
                "ref": "e102",
                "attrs": {"href": "/docs"},
                "children": [],
            },
            {
                "type": "element",
                "role": "div",
                "name": "Hello",
                "ref": "e103",
                "attrs": {},
                "children": [],
            },
        ],
    }

    text, stats = render_snapshot({"tree": tree})

    assert '- document "Demo":' in text
    assert '- button "Save" [e101] type="submit"' in text
    assert '- link "Docs" [e102] href="/docs"' in text
    assert '- div "Hello" [e103]' in text
    assert stats["rendered_nodes"] == 4
    refs = flatten_refs(tree)
    assert list(refs) == ["e101", "e102", "e103"]
