from __future__ import annotations

import asyncio
import functools
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]
VAR = ROOT / "var"
HOST = "127.0.0.1"
PORT = 8788
URL = f"http://{HOST}:{PORT}/mcp"
FIXTURE_PORT = 8787
FIXTURE_BASE = f"http://{HOST}:{FIXTURE_PORT}"
AUDIT_DIR = VAR / "m4-smoke-audit"
ARTIFACT_DIR = VAR / "m4-smoke-artifacts"
PROFILE_DIR = VAR / "m4-smoke-profiles"
TOKENS = {"tok-a": "agent-a", "tok-b": "agent-b"}

ONE_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Page One</title></head>
<body>
  <h1>Page One</h1>
  <a id="toTwo" href="/two.html">Next</a>
  <button id="btn">Button</button>
  <input id="inp">
  <script>
    console.info("hello-log");
    console.error("err-log");
    fetch("/data.json").then(r => r.json()).then(d => {
      document.getElementById("btn").textContent = "Fetched";
    });
    setTimeout(() => console.warn("late-warn"), 300);
  </script>
</body></html>
"""

TWO_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Page Two</title></head>
<body><h1>Page Two</h1><a id="backOne" href="/one.html">Back</a></body></html>
"""

DATA_JSON = '{"ok": true, "value": 42}'


def port_is_free(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.5)
        sock.bind((HOST, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def wait_port(port: int, timeout: float, proc: subprocess.Popen | None = None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        if not port_is_free(port):
            return True
        time.sleep(0.15)
    return False


def wait_port_closed(port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_is_free(port):
            return True
        time.sleep(0.15)
    return False


def payload(result) -> dict:
    structured = result.structured_content
    if isinstance(structured, dict):
        if set(structured.keys()) == {"result"}:
            value = structured["result"]
            return value if isinstance(value, dict) else {"result": value}
        return structured
    texts = []
    for block in result.content:
        if getattr(block, "type", None) == "text":
            texts.append(block.text)
    try:
        return json.loads("\n".join(texts))
    except Exception:
        return {"text": "\n".join(texts)}


def check(checks: list[dict], name: str, ok: bool, detail=None) -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        return


class QuietServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        return


def write_fixtures() -> None:
    directory = VAR / "m4-smoke-fixtures"
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    (directory / "one.html").write_text(ONE_HTML, encoding="utf-8")
    (directory / "two.html").write_text(TWO_HTML, encoding="utf-8")
    (directory / "data.json").write_text(DATA_JSON, encoding="utf-8")


async def call(session: ClientSession, tool: str, args: dict) -> dict:
    return payload(await session.call_tool(tool, args))


def client_for(token: str | None) -> httpx2.AsyncClient:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx2.AsyncClient(
        headers=headers, timeout=httpx2.Timeout(30.0, read=240.0)
    )


def console_texts(data: dict) -> str:
    return "\n".join(item.get("text", "") for item in data.get("logs") or [])


async def run_checks(checks: list[dict], info: dict) -> None:
    http_a = client_for("tok-a")
    http_b = client_for("tok-b")
    try:
        async with streamable_http_client(URL, http_client=http_a) as (read, write):
            async with ClientSession(read, write) as a:
                await a.initialize()
                names = {tool.name for tool in (await a.list_tools()).tools}
                expected = {
                    "console_logs",
                    "network_logs",
                    "js_eval",
                    "reload",
                    "back",
                    "forward",
                    "viewport",
                }
                check(
                    checks,
                    "工具面包含 M4 工具",
                    expected <= names,
                    sorted(names),
                )

                opened = await call(
                    a,
                    "session_open",
                    {
                        "name": "m4",
                        "mode": "standard",
                        "profile": "login",
                    },
                )
                info["open"] = {
                    "ok": opened.get("ok"),
                    "owner": opened.get("owner"),
                    "profile": opened.get("profile"),
                }
                check(
                    checks,
                    "打开带 profile 的会话",
                    opened.get("ok") is True
                    and opened.get("owner") == "agent-a"
                    and opened.get("profile") == "login",
                    info["open"],
                )

                nav = await call(
                    a, "navigate", {"session": "m4", "url": f"{FIXTURE_BASE}/one.html"}
                )
                check(
                    checks,
                    "导航 fixture",
                    nav.get("ok") is True and "Page One" in (nav.get("snapshot") or ""),
                    {k: nav.get(k) for k in ("ok", "doc_id", "wait")},
                )
                fetched = await call(
                    a, "wait_for", {"session": "m4", "text": "Fetched", "timeout": 5}
                )
                check(checks, "fetch 完成", fetched.get("ok") is True, fetched)

                console = await call(
                    a, "console_logs", {"session": "m4", "limit": 50}
                )
                console_all = console_texts(console)
                info["console"] = {
                    "count": console.get("count"),
                    "enabled": console.get("enabled"),
                    "has_info": "hello-log" in console_all,
                    "has_error": "err-log" in console_all,
                    "has_warn": "late-warn" in console_all,
                }
                check(
                    checks,
                    "console_logs 采集 info/error/warn",
                    console.get("ok") is True
                    and console.get("enabled") is True
                    and "hello-log" in console_all
                    and "err-log" in console_all
                    and "late-warn" in console_all,
                    info["console"],
                )

                errors = await call(
                    a,
                    "console_logs",
                    {"session": "m4", "level": "error", "limit": 50},
                )
                check(
                    checks,
                    "console_logs level 过滤",
                    errors.get("ok") is True
                    and errors.get("count", 0) >= 1
                    and "err-log" in console_texts(errors),
                    errors,
                )

                network = await call(
                    a,
                    "network_logs",
                    {"session": "m4", "url_contains": "data.json", "limit": 20},
                )
                requests = network.get("logs") or []
                info["network"] = {
                    "count": network.get("count"),
                    "requests": [
                        {k: item.get(k) for k in ("method", "url", "status", "mime")}
                        for item in requests
                    ],
                }
                check(
                    checks,
                    "network_logs 记录 fetch 请求",
                    network.get("ok") is True
                    and any(
                        item.get("status") == 200
                        and "data.json" in item.get("url", "")
                        for item in requests
                    ),
                    info["network"],
                )

                cleared = await call(
                    a, "console_logs", {"session": "m4", "clear": True}
                )
                after_clear = await call(a, "console_logs", {"session": "m4"})
                check(
                    checks,
                    "console_logs clear",
                    cleared.get("count", 0) >= 1
                    and after_clear.get("count") == 0,
                    {"cleared": cleared.get("count"), "after": after_clear.get("count")},
                )

                js_rect = await call(
                    a,
                    "js_eval",
                    {
                        "session": "m4",
                        "expression": "document.querySelector('#btn').getBoundingClientRect().width",
                    },
                )
                js_promise = await call(
                    a,
                    "js_eval",
                    {
                        "session": "m4",
                        "expression": "Promise.resolve({a: 1, b: 'x'})",
                        "await_promise": True,
                    },
                )
                js_blocked = await call(
                    a,
                    "js_eval",
                    {
                        "session": "m4",
                        "expression": "document.querySelector('#btn').click()",
                    },
                )
                info["js_eval"] = {
                    "rect": js_rect.get("result"),
                    "promise": js_promise.get("result"),
                    "blocked": (js_blocked.get("error") or {}).get("code"),
                }
                check(
                    checks,
                    "js_eval readonly 可用且拦截写操作",
                    js_rect.get("ok") is True
                    and isinstance(js_rect.get("result"), (int, float))
                    and js_rect.get("result", 0) > 0
                    and js_promise.get("result") == {"a": 1, "b": "x"}
                    and (js_blocked.get("error") or {}).get("code")
                    == "policy_blocked",
                    info["js_eval"],
                )

                viewport = await call(
                    a, "viewport", {"session": "m4", "width": 900, "height": 600}
                )
                actual = (viewport.get("viewport") or {})
                info["viewport"] = viewport
                check(
                    checks,
                    "viewport 设置并返回实际尺寸",
                    viewport.get("ok") is True
                    and 800 <= int(actual.get("width") or 0) <= 920
                    and 400 <= int(actual.get("height") or 0) <= 650,
                    info["viewport"],
                )

                await call(
                    a, "navigate", {"session": "m4", "url": f"{FIXTURE_BASE}/two.html"}
                )
                backed = await call(a, "back", {"session": "m4"})
                forwarded = await call(a, "forward", {"session": "m4"})
                reloaded = await call(a, "reload", {"session": "m4"})
                info["history"] = {
                    "back": "Page One" in (backed.get("snapshot") or ""),
                    "forward": "Page Two" in (forwarded.get("snapshot") or ""),
                    "reload": "Page Two" in (reloaded.get("snapshot") or ""),
                }
                check(
                    checks,
                    "back/forward/reload 正常",
                    all(info["history"].values()),
                    info["history"],
                )

                busy = await call(
                    a,
                    "session_open",
                    {"name": "m4b", "mode": "standard", "profile": "login"},
                )
                check(
                    checks,
                    "同一 profile 不能被两个会话并发占用",
                    (busy.get("error") or {}).get("code") == "profile_busy",
                    busy,
                )

                closed = await call(a, "session_close", {"name": "m4"})
                check(checks, "关闭 m4", closed.get("ok") is True, closed)

                async with streamable_http_client(URL, http_client=http_b) as (rb, wb):
                    async with ClientSession(rb, wb) as b:
                        await b.initialize()
                        cross = await call(
                            b,
                            "session_open",
                            {"name": "m4c", "mode": "standard", "profile": "login"},
                        )
                        check(
                            checks,
                            "其他 agent 不能复用私有 profile",
                            (cross.get("error") or {}).get("code") == "forbidden",
                            cross,
                        )

                reopen = await call(
                    a,
                    "session_open",
                    {"name": "m4d", "mode": "standard", "profile": "login"},
                )
                reclose = await call(a, "session_close", {"name": "m4d"})
                owner_file = PROFILE_DIR / "login.owner"
                info["profile_reuse"] = {
                    "reopen": reopen.get("ok"),
                    "profile": reopen.get("profile"),
                    "owner_file": owner_file.exists(),
                }
                check(
                    checks,
                    "owner 可顺序复用 profile",
                    reopen.get("ok") is True
                    and reopen.get("profile") == "login"
                    and reclose.get("ok") is True
                    and owner_file.exists()
                    and owner_file.read_text(encoding="utf-8").strip() == "agent-a",
                    info["profile_reuse"],
                )

                cdp_open = await call(
                    a, "session_open", {"name": "m4-cdp", "mode": "cdp"}
                )
                cdp_nav = await call(
                    a,
                    "navigate",
                    {"session": "m4-cdp", "url": f"{FIXTURE_BASE}/one.html"},
                )
                await call(
                    a, "wait_for", {"session": "m4-cdp", "text": "Fetched", "timeout": 5}
                )
                cdp_console = await call(
                    a, "console_logs", {"session": "m4-cdp"}
                )
                cdp_network = await call(
                    a,
                    "network_logs",
                    {"session": "m4-cdp", "url_contains": "data.json"},
                )
                cdp_js = await call(
                    a,
                    "js_eval",
                    {
                        "session": "m4-cdp",
                        "expression": "document.querySelector('#btn').textContent",
                    },
                )
                cdp_close = await call(a, "session_close", {"name": "m4-cdp"})
                info["cdp"] = {
                    "nav": bool(cdp_nav.get("snapshot")),
                    "console": "hello-log" in console_texts(cdp_console),
                    "network": cdp_network.get("count", 0) >= 1,
                    "js": cdp_js.get("result"),
                }
                check(
                    checks,
                    "CDP 日志与 js_eval",
                    cdp_open.get("ok") is True
                    and bool(cdp_nav.get("snapshot"))
                    and "hello-log" in console_texts(cdp_console)
                    and cdp_network.get("count", 0) >= 1
                    and cdp_js.get("result") == "Fetched"
                    and cdp_close.get("ok") is True,
                    info["cdp"],
                )
    finally:
        await http_a.aclose()
        await http_b.aclose()


def main() -> int:
    VAR.mkdir(exist_ok=True)
    for path in (AUDIT_DIR, ARTIFACT_DIR, PROFILE_DIR):
        shutil.rmtree(path, ignore_errors=True)
    write_fixtures()

    result: dict = {"checks": [], "info": {}}
    proc = None
    fixture = None
    stdout_file = None
    stderr_file = None
    try:
        if not port_is_free(FIXTURE_PORT):
            raise RuntimeError(f"fixture 端口 {FIXTURE_PORT} 被占用")
        handler = functools.partial(
            QuietHandler, directory=str(VAR / "m4-smoke-fixtures")
        )
        fixture = QuietServer((HOST, FIXTURE_PORT), handler)
        threading.Thread(target=fixture.serve_forever, daemon=True).start()

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
        env["SELSNAP_TOKENS"] = json.dumps(TOKENS)
        env["SELSNAP_JS_EVAL"] = "readonly"
        env["SELSNAP_CAPTURE_LOGS"] = "1"
        env["SELSNAP_AUDIT_DIR"] = str(AUDIT_DIR)
        env["SELSNAP_ARTIFACT_DIR"] = str(ARTIFACT_DIR)
        env["SELSNAP_PROFILE_ROOT"] = str(PROFILE_DIR)
        stdout_log = VAR / "smoke_m4.stdout.log"
        stderr_log = VAR / "smoke_m4.stderr.log"
        stdout_file = open(stdout_log, "w", encoding="utf-8")
        stderr_file = open(stderr_log, "w", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "selsnap.server", "--port", str(PORT)],
            cwd=str(ROOT),
            env=env,
            stdout=stdout_file,
            stderr=stderr_file,
        )
        if not wait_port(PORT, 30.0, proc):
            raise RuntimeError("服务未在 30 秒内监听端口")
        asyncio.run(run_checks(result["checks"], result["info"]))
    except Exception as exc:
        result["fatal_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if stdout_file is not None:
            stdout_file.close()
        if stderr_file is not None:
            stderr_file.close()
        if fixture is not None:
            fixture.shutdown()
            fixture.server_close()
        result["port_released"] = wait_port_closed(PORT, 15.0)
        result["stderr_tail"] = (
            (VAR / "smoke_m4.stderr.log")
            .read_text(encoding="utf-8", errors="replace")
            .splitlines()[-20:]
            if (VAR / "smoke_m4.stderr.log").exists()
            else []
        )
        (VAR / "smoke_m4.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    failed = [item for item in result.get("checks", []) if not item["ok"]]
    summary = {
        "checks": len(result.get("checks", [])),
        "failed": [item["name"] for item in failed],
        "fatal_error": result.get("fatal_error"),
        "port_released": result.get("port_released"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not failed and not result.get("fatal_error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
