import json

from selsnap.logs import LogCollector, mask_sensitive, redact_headers


def test_console_filter_limit_and_clear():
    logs = LogCollector()
    logs.add_console("info", "hello")
    logs.add_console("error", "bad thing")
    logs.add_console("warn", "careful")
    assert [item["text"] for item in logs.console_logs(level="error")] == [
        "bad thing"
    ]
    assert [item["text"] for item in logs.console_logs(text_contains="hello")] == [
        "hello"
    ]
    assert len(logs.console_logs(limit=2)) == 2
    assert len(logs.console_logs(clear=True)) == 3
    assert logs.console_logs() == []


def test_network_pairs_request_response_and_finish():
    logs = LogCollector()
    logs.on_request("1", "GET", "https://x/api", "Fetch", 100.0, 10.0)
    logs.on_response("1", 200, "application/json", 10.05)
    logs.on_finished("1", 10.10)
    items = logs.network_logs()
    assert len(items) == 1
    item = items[0]
    assert item["method"] == "GET"
    assert item["status"] == 200
    assert item["mime"] == "application/json"
    assert item["ms"] == 100.0
    assert "_started" not in item
    assert "_request_id" not in item
    assert "_appended" not in str(item)


def test_network_failure_and_filter():
    logs = LogCollector()
    logs.on_request("2", "POST", "https://x/upload", "XHR", None, 5.0)
    logs.on_failed("2", "net::ERR_FAILED", 5.2, canceled=True)
    items = logs.network_logs(url_contains="upload")
    assert len(items) == 1
    assert "ERR_FAILED" in items[0]["error"]
    assert "(canceled)" in items[0]["error"]
    assert logs.network_logs(url_contains="nope") == []


def test_network_clear():
    logs = LogCollector()
    logs.on_request("1", "GET", "https://x/a", "Fetch", None, 1.0)
    logs.on_response("1", 200, "text/html", 1.1)
    assert len(logs.network_logs(clear=True)) == 1
    assert logs.network_logs() == []


def test_network_pending_not_returned():
    logs = LogCollector()
    logs.on_request("1", "GET", "https://x/a", "Fetch", None, 1.0)
    assert logs.network_logs() == []


def test_network_body_is_masked_json():
    logs = LogCollector()
    logs.on_request("1", "POST", "https://x/login", "Fetch", None, 1.0)
    logs.on_response("1", 200, "application/json", 1.1)
    logs.on_body(
        "1",
        json.dumps(
            {
                "ok": True,
                "password": "hunter2",
                "Token": "abc",
                "nested": {"api_key": "k-1", "keep": "yes"},
                "items": [{"secret": "s"}],
            }
        ),
    )
    logs.on_finished("1", 1.2)
    item = logs.network_logs()[0]
    assert item["body_truncated"] is False
    assert "hunter2" not in item["body"]
    assert "abc" not in item["body"]
    parsed = json.loads(item["body"])
    assert parsed["password"] == "•••"
    assert parsed["Token"] == "•••"
    assert parsed["nested"]["api_key"] == "•••"
    assert parsed["nested"]["keep"] == "yes"
    assert parsed["items"][0]["secret"] == "•••"


def test_network_body_truncates_plain_text():
    logs = LogCollector()
    logs.on_request("1", "GET", "https://x/big.txt", "Fetch", None, 1.0)
    logs.on_response("1", 500, "text/plain", 1.1)
    logs.on_body("1", "x" * 5000)
    item = logs.network_logs()[0]
    assert len(item["body"]) == 4096
    assert item["body_truncated"] is True


def test_network_body_attaches_after_response_appended():
    logs = LogCollector()
    logs.on_request("1", "GET", "https://x/a", "Fetch", None, 1.0)
    logs.on_response("1", 500, "application/json", 1.1)
    logs.on_body("1", '{"session": "s1"}')
    item = logs.network_logs()[0]
    assert item["body"] == '{"session": "•••"}'
    assert logs.response_status("1") == 500


def test_network_headers_only_for_errors():
    logs = LogCollector()
    logs.on_request("1", "GET", "https://x/ok", "Fetch", None, 1.0)
    logs.on_response(
        "1", 200, "text/html", 1.1, {"Set-Cookie": "sid=1", "X-Trace": "t"}
    )
    logs.on_request("2", "GET", "https://x/bad", "Fetch", None, 2.0)
    logs.on_response(
        "2",
        500,
        "text/html",
        2.1,
        {"Set-Cookie": "sid=1", "X-Trace": "t"},
    )
    items = logs.network_logs(include_headers=True)
    assert "headers" not in items[0]
    assert items[1]["headers"]["Set-Cookie"] == "•••"
    assert items[1]["headers"]["X-Trace"] == "t"


def test_network_includes_flags():
    logs = LogCollector()
    logs.on_request("1", "GET", "https://x/bad", "Fetch", None, 1.0)
    logs.on_response("1", 500, "text/plain", 1.1, {"X-Trace": "t"})
    logs.on_body("1", "boom")
    default = logs.network_logs()[0]
    assert default["body"] == "boom"
    assert "headers" not in default
    no_body = logs.network_logs(include_body=False, include_headers=True)[0]
    assert "body" not in no_body
    assert "body_truncated" not in no_body
    assert no_body["headers"]["X-Trace"] == "t"


def test_response_status_and_unknown():
    logs = LogCollector()
    logs.on_request("1", "GET", "https://x/a", "Fetch", None, 1.0)
    assert logs.response_status("1") is None
    logs.on_response("1", 404, "text/html", 1.1)
    assert logs.response_status("1") == 404
    assert logs.response_status("missing") is None


def test_mask_sensitive_and_redact_headers_limits():
    masked = mask_sensitive(
        {"Password": "p", "deep": [{"AUTHORIZATION": "a"}, {"n": 1}]}
    )
    assert masked["Password"] == "•••"
    assert masked["deep"][0]["AUTHORIZATION"] == "•••"
    assert masked["deep"][1]["n"] == 1
    headers = {"Authorization": "Bearer secret"}
    headers.update({f"X-{index}": "v" * 100 for index in range(30)})
    redacted = redact_headers(headers)
    assert len(redacted) <= 16
    assert sum(len(key) + len(value) for key, value in redacted.items()) <= 2048
    assert redacted.get("Authorization") == "•••"

