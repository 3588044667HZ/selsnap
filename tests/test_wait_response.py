import pytest

from selsnap.errors import ToolError
from selsnap.waits import wait_for_response


class NetBackend:
    def __init__(self, entries):
        self.entries = entries
        self.cleared = False
        self.calls = []

    def network_logs(
        self, limit=500, clear=False, include_body=True, include_headers=False
    ):
        self.calls.append(
            {
                "limit": limit,
                "clear": clear,
                "include_body": include_body,
                "include_headers": include_headers,
            }
        )
        return list(self.entries)

    def clear_network_logs(self):
        self.cleared = True


def test_wait_for_response_matches_buffered_entry():
    backend = NetBackend(
        [
            {"method": "GET", "url": "https://x/a", "status": 404},
            {"method": "POST", "url": "https://x/api/save", "status": 200},
        ]
    )
    result = wait_for_response(
        object(), backend, url_contains="/api/", method="post", status=200
    )
    assert result["response"]["url"].endswith("/api/save")
    assert result["elapsed_ms"] >= 0


def test_wait_for_response_clear_and_regex():
    backend = NetBackend(
        [{"method": "GET", "url": "https://x/v1/users/42", "status": 200}]
    )
    result = wait_for_response(
        object(), backend, url_regex=r"/v1/users/\d+", clear=True
    )
    assert backend.cleared is True
    assert result["response"]["status"] == 200


def test_wait_for_response_invalid_regex():
    backend = NetBackend([])
    with pytest.raises(ToolError) as info:
        wait_for_response(object(), backend, url_regex="(")
    assert info.value.code == "invalid_argument"


def test_wait_for_response_timeout():
    backend = NetBackend([])
    with pytest.raises(ToolError) as info:
        wait_for_response(
            object(), backend, url_contains="nope", timeout=0.2, poll=0.05
        )
    assert info.value.code == "timeout"
    assert info.value.details["network_count"] == 0


def test_wait_for_response_forwards_body_and_header_flags():
    backend = NetBackend(
        [
            {
                "method": "GET",
                "url": "https://x/api/items",
                "status": 200,
                "body": "{}",
            }
        ]
    )
    result = wait_for_response(
        object(), backend, url_contains="/api/", include_body=False
    )
    assert backend.calls[-1]["limit"] == 500
    assert backend.calls[-1]["include_body"] is False
    assert backend.calls[-1]["include_headers"] is False
    assert result["response"]["body"] == "{}"
    assert result["filters"]["include_body"] is False
    assert result["filters"]["include_headers"] is False


def test_wait_for_response_include_headers_forwarded():
    backend = NetBackend(
        [{"method": "GET", "url": "https://x/api/items", "status": 500}]
    )
    result = wait_for_response(
        object(), backend, url_contains="/api/", include_headers=True
    )
    assert backend.calls[-1]["include_body"] is True
    assert backend.calls[-1]["include_headers"] is True
    assert result["response"]["status"] == 500
