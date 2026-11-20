import pytest

from selsnap.errors import ToolError
from selsnap.js_eval import (
    build_expression,
    check_readonly,
    parse_result,
    validate_expression,
    validate_max_chars,
    validate_timeout,
)


@pytest.mark.parametrize(
    "expression",
    [
        "document.querySelector('#x').getBoundingClientRect()",
        "({width: innerWidth, height: innerHeight})",
        "Array.from(document.querySelectorAll('a')).map(a => a.href)",
        "document.body.innerText.length",
        "const rect = document.querySelector('#x').getBoundingClientRect(); rect.width",
    ],
)
def test_readonly_allows_read_expressions(expression):
    check_readonly(expression)


@pytest.mark.parametrize(
    "expression",
    [
        "document.querySelector('#x').click()",
        "element.value = 'x'",
        "document.cookie",
        "localStorage.getItem('a')",
        "fetch('/api')",
        "setTimeout(() => 1, 10)",
        "window.location = '/x'",
        "el.innerHTML = '<b>x</b>'",
        "el.style.color = 'red'",
        "el.classList.add('x')",
        "history.pushState({}, '', '/x')",
        "while (true) {}",
    ],
)
def test_readonly_blocks_common_mutations(expression):
    with pytest.raises(ToolError) as info:
        check_readonly(expression)
    assert info.value.code == "policy_blocked"


def test_validation():
    assert validate_expression("1 + 1") == "1 + 1"
    with pytest.raises(ToolError):
        validate_expression("   ")
    with pytest.raises(ToolError):
        validate_expression("x" * 20001)
    assert validate_timeout(5) == 5.0
    for value in (0, 31, "x"):
        with pytest.raises(ToolError):
            validate_timeout(value)  # type: ignore[arg-type]
    assert validate_max_chars(8192) == 8192
    for value in (100, 999999, True):
        with pytest.raises(ToolError):
            validate_max_chars(value)  # type: ignore[arg-type]


def test_build_expression_escapes_input():
    script = build_expression("1 + 1", False, 1024)
    assert "1 + 1" in script
    assert "1024" in script
    assert "false" in script


def test_parse_result_json_and_text():
    assert parse_result({"ok": True, "json": '{"a":1}', "truncated": False})[
        "result"
    ] == {"a": 1}
    text = parse_result(
        {"ok": True, "json": "not-json", "truncated": True}
    )
    assert text["result"] == "not-json"
    assert text["result_type"] == "text"
    assert text["truncated"] is True
    with pytest.raises(ToolError) as info:
        parse_result({"ok": False, "error": "boom"})
    assert info.value.code == "js_error"
