import re

import pytest

from selsnap.elements import (
    PAGE_STATS_JS,
    page_stats_js,
    query_js,
    validate_kind,
    validate_prefer,
)
from selsnap.errors import ToolError

PLACEHOLDER_RE = re.compile(r"__[A-Z0-9_]+__")


def test_query_js_resolves_all_placeholders():
    script = query_js(
        "Applications",
        "text",
        5,
        3,
        prefer="interactive",
        visible_only=True,
        exact=True,
    )
    assert PLACEHOLDER_RE.search(script) is None
    assert 'const SELECTOR = "Applications";' in script
    assert 'const KIND = "text";' in script
    assert "const LIMIT = 5;" in script
    assert "const REF_BASE = 3;" in script
    assert 'const PREFER = "interactive";' in script
    assert "const VISIBLE_ONLY = true;" in script
    assert "const EXACT = true;" in script


def test_query_js_backward_compatible_call():
    script = query_js("#app", "css", 10, 0)
    assert PLACEHOLDER_RE.search(script) is None
    assert "const PREFER = null;" in script
    assert "const VISIBLE_ONLY = false;" in script
    assert "const EXACT = false;" in script


def test_query_js_exact_uses_equality_on_innertext_and_aria():
    script = query_js("Applications", "text", 10, 0, exact=True)
    assert "const hit = EXACT" in script
    assert "content === needle" in script
    assert "aria === needle" in script
    assert "content.includes(needle)" in script
    assert "aria.includes(needle)" in script


def test_query_js_text_matches_associated_labels_and_placeholders():
    script = query_js("Username", "text", 10, 0)
    assert "el.labels" in script
    assert 'getAttribute("placeholder")' in script
    assert 'getAttribute("name")' in script
    assert "labels.includes(needle)" in script
    assert "placeholder.includes(needle)" in script


def test_query_js_primary_controls_outrank_labels():
    script = query_js("Username", "text", 10, 0, prefer="interactive")
    assert "const primary = " in script
    assert "if (primary) score += 10;" in script
    assert 'getAttribute("aria-label") || el.getAttribute("placeholder")' in script


def test_query_js_ranking_and_counters():
    script = query_js("Applications", "text", 10, 0, prefer="interactive")
    assert 'PREFER === "interactive"' in script
    assert "VISIBLE_ONLY" in script
    assert "score += 30" in script
    assert "score += 10" in script
    assert "score += 100" in script
    assert "score += 20" in script
    assert "score -= 40" in script
    assert "score -= 30" in script
    assert "visible_count" in script
    assert "interactive_count" in script
    assert "matched: rawCount" in script


def test_query_js_validates_kind():
    assert 'const KIND = "css";' in query_js("#a", "CSS", 1, 0)
    assert 'const KIND = "xpath";' in query_js("//a", "xpath", 1, 0)
    assert 'const KIND = "text";' in query_js("hi", "text", 1, 0)
    with pytest.raises(ToolError) as info:
        query_js("#a", "css2", 1, 0)
    assert info.value.code == "invalid_argument"


def test_validate_prefer():
    assert validate_prefer(None) is None
    assert validate_prefer("interactive") == "interactive"
    assert validate_prefer(" INTERACTIVE ") == "interactive"
    for value in ("", "visible", "clickable"):
        with pytest.raises(ToolError) as info:
            validate_prefer(value)
        assert info.value.code == "invalid_argument"
        assert "css/xpath/text" in (info.value.hint or "")


def test_query_js_rejects_invalid_prefer():
    with pytest.raises(ToolError) as info:
        query_js("#a", "css", 1, 0, prefer="visible")
    assert info.value.code == "invalid_argument"
    assert "css/xpath/text" in (info.value.hint or "")


def test_page_stats_js_payload():
    script = page_stats_js()
    assert isinstance(script, str)
    assert script == PAGE_STATS_JS
    assert PLACEHOLDER_RE.search(script) is None
    for field in (
        "url",
        "title",
        "doc_id",
        "ready_state",
        "node_count",
        "visible_text_len",
        "interactive_count",
        "visible_interactive_count",
    ):
        assert field in script
    assert '(body.innerText || "").trim().length' in script
    assert "INTERACTIVE_SELECTOR" in script
