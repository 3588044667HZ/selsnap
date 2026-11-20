import pytest

from selsnap.extract import (
    build_extract_js,
    validate_limit,
    validate_max_chars,
    validate_mode,
)
from selsnap.errors import ToolError


def test_extract_validators():
    assert validate_mode(None) == "text"
    assert validate_mode("TABLE") == "table"
    assert validate_limit(1) == 1
    assert validate_max_chars(256) == 256
    for value in ("bad", "", "links2"):
        with pytest.raises(ToolError):
            validate_mode(value)
    for value in (0, 1001, True, "2"):
        with pytest.raises(ToolError):
            validate_limit(value)  # type: ignore[arg-type]
    for value in (100, 100001, True, "8000"):
        with pytest.raises(ToolError):
            validate_max_chars(value)  # type: ignore[arg-type]


def test_extract_js_contains_parameters():
    script = build_extract_js("table", "#tbl", "css", 10, 500)
    assert '"table"' in script
    assert '"#tbl"' in script
    assert "10" in script
    assert "500" in script
