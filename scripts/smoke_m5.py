from __future__ import annotations

import asyncio
import functools
import http.server
import json
import os
import re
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
PORT = 8786
URL = f"http://{HOST}:{PORT}/mcp"
FIXTURE_PORT = 8785
FIXTURE_BASE = f"http://{HOST}:{FIXTURE_PORT}"
PROFILE_DIR = VAR / "m5-smoke-profiles"
ARTIFACT_DIR = VAR / "m5-smoke-artifacts"

SLOW_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>M5 Slow</title></head>
<body>
  <div id="app"></div>
  <script>
    setTimeout(function () {
      document.getElementById("app").innerHTML =
        '<button id="lateBtn">Late Button</button>' +
        '<div id="zh">资料范围</div>';
    }, 1200);
  </script>
</body></html>
"""

LOGIN_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>M5 Login</title></head>
<body>
  <h1 id="status">CHECKING</h1>
  <script>
    if (!document.cookie.includes("sess_cookie")) {
      document.cookie = "sess_cookie=1; path=/";
    }
    if (!localStorage.getItem("sess_ls")) {
      localStorage.setItem("sess_ls", "1");
    }
    var ok = document.cookie.includes("sess_cookie") && localStorage.getItem("sess_ls");
    document.getElementById("status").textContent = ok ? "LOGGED-IN" : "NO-LOGIN";
  </script>
</body></html>
"""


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
    directory = VAR / "m5-smoke-fixtures"
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    (directory / "slow.html").write_text(SLOW_HTML, encoding="utf-8")
    (directory / "login.html").write_text(LOGIN_HTML, encoding="utf-8")


async def call(session: ClientSession, tool: str, args: dict) -> dict:
    return payload(await session.call_tool(tool, args))


def start_server() -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["SELSNAP_AUDIT"] = "0"
    env["SELSNAP_ARTIFACT_DIR"] = str(ARTIFACT_DIR)
    env["SELSNAP_PROFILE_ROOT"] = str(PROFILE_DIR)
    env.pop("SELSNAP_JS_EVAL", None)
    stdout_log = VAR / "smoke_m5.stdout.log"
    stderr_log = VAR / "smoke_m5.stderr.log"
    stdout_file = open(stdout_log, "a", encoding="utf-8")
    stderr_file = open(stderr_log, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "selsnap.server", "--port", str(PORT)],
        cwd=str(ROOT),
        env=env,
        stdout=stdout_file,
        stderr=stderr_file,
    )
    proc._selsnap_files = (stdout_file, stderr_file)  # type: ignore[attr-defined]
    if not wait_port(PORT, 30.0, proc):
        raise RuntimeError("服务未在 30 秒内监听端口")
    return proc


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    for handle in getattr(proc, "_selsnap_files", ()):
        try:
            handle.close()
        except Exception:
            pass


async def phase_one(checks: list[dict], info: dict) -> None:
    async with httpx2.AsyncClient(
        timeout=httpx2.Timeout(30.0, read=240.0)
    ) as http_client:
        async with streamable_http_client(URL, http_client=http_client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                opened = await call(
                    session, "session_open", {"name": "fix", "mode": "standard"}
                )
                check(checks, "打开会话", opened.get("ok") is True, opened)

                nav = await call(
                    session,
                    "navigate",
                    {"session": "fix", "url": f"{FIXTURE_BASE}/slow.html", "wait_until": "load"},
                )
                snap = await call(session, "snapshot", {"session": "fix"})
                info["snapshot_auto_wait"] = {
                    "nav_chars": len(nav.get("snapshot") or ""),
                    "snap_chars": len(snap.get("snapshot") or ""),
                    "auto_wait": bool(snap.get("auto_wait")),
                }
                check(
                    checks,
                    "navigate 后首次 snapshot 自动等待渲染",
                    snap.get("ok") is True
                    and "Late Button" in (snap.get("snapshot") or "")
                    and bool(snap.get("auto_wait")),
                    info["snapshot_auto_wait"],
                )

                text_query = await call(
                    session,
                    "query",
                    {"session": "fix", "selector": "text=资料范围"},
                )
                text_info = await call(
                    session,
                    "element_info",
                    {"session": "fix", "selector": "text=资料范围"},
                )
                text_wait = await call(
                    session,
                    "wait_for",
                    {"session": "fix", "selector": "text=资料范围", "timeout": 2},
                )
                info["text_locator"] = {
                    "query_count": text_query.get("count"),
                    "query_text": (text_query.get("refs") or [{}])[0].get("text"),
                    "info_ok": text_info.get("ok"),
                    "wait_ok": text_wait.get("ok"),
                }
                check(
                    checks,
                    "text= 定位支持 query/element_info/wait_for",
                    text_query.get("count") == 1
                    and "资料范围" in str(
                        (text_query.get("refs") or [{}])[0].get("text")
                    )
                    and text_info.get("ok") is True
                    and text_wait.get("ok") is True,
                    info["text_locator"],
                )

                js_read = await call(
                    session,
                    "js_eval",
                    {"session": "fix", "expression": "1 + 1"},
                )
                js_blocked = await call(
                    session,
                    "js_eval",
                    {
                        "session": "fix",
                        "expression": "document.querySelector('#lateBtn').click()",
                    },
                )
                info["js_eval_default"] = {
                    "read": js_read.get("result"),
                    "mode": js_read.get("mode"),
                    "blocked": (js_blocked.get("error") or {}).get("code"),
                }
                check(
                    checks,
                    "js_eval 默认 readonly 且仍可拦截写操作",
                    js_read.get("ok") is True
                    and js_read.get("result") == 2
                    and js_read.get("mode") == "readonly"
                    and (js_blocked.get("error") or {}).get("code")
                    == "policy_blocked",
                    info["js_eval_default"],
                )

                await call(session, "session_close", {"name": "fix"})

                login_open = await call(
                    session,
                    "session_open",
                    {"name": "login", "mode": "standard", "profile": "persist"},
                )
                login_nav = await call(
                    session,
                    "navigate",
                    {"session": "login", "url": f"{FIXTURE_BASE}/login.html"},
                )
                info["login_first"] = {
                    "open": login_open.get("ok"),
                    "logged_in": "LOGGED-IN" in (login_nav.get("snapshot") or ""),
                }
                check(
                    checks,
                    "首次登录页写入会话状态",
                    login_open.get("ok") is True
                    and "LOGGED-IN" in (login_nav.get("snapshot") or ""),
                    info["login_first"],
                )
                await call(session, "session_close", {"name": "login"})


async def phase_two(checks: list[dict], info: dict) -> None:
    async with httpx2.AsyncClient(
        timeout=httpx2.Timeout(30.0, read=240.0)
    ) as http_client:
        async with streamable_http_client(URL, http_client=http_client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                reopened = await call(
                    session,
                    "session_open",
                    {"name": "login2", "mode": "standard", "profile": "persist"},
                )
                nav = await call(
                    session,
                    "navigate",
                    {"session": "login2", "url": f"{FIXTURE_BASE}/login.html"},
                )
                info["login_second"] = {
                    "open": reopened.get("ok"),
                    "profile": reopened.get("profile"),
                    "logged_in": "LOGGED-IN" in (nav.get("snapshot") or ""),
                }
                check(
                    checks,
                    "服务重启后同 profile 恢复登录态（session cookie + localStorage）",
                    reopened.get("ok") is True
                    and reopened.get("profile") == "persist"
                    and "LOGGED-IN" in (nav.get("snapshot") or ""),
                    info["login_second"],
                )
                await call(session, "session_close", {"name": "login2"})


def main() -> int:
    VAR.mkdir(exist_ok=True)
    shutil.rmtree(PROFILE_DIR, ignore_errors=True)
    shutil.rmtree(ARTIFACT_DIR, ignore_errors=True)
    write_fixtures()

    result: dict = {"checks": [], "info": {}}
    fixture = None
    proc: subprocess.Popen | None = None
    try:
        if not port_is_free(FIXTURE_PORT):
            raise RuntimeError(f"fixture 端口 {FIXTURE_PORT} 被占用")
        handler = functools.partial(
            QuietHandler, directory=str(VAR / "m5-smoke-fixtures")
        )
        fixture = QuietServer((HOST, FIXTURE_PORT), handler)
        threading.Thread(target=fixture.serve_forever, daemon=True).start()

        proc = start_server()
        asyncio.run(phase_one(result["checks"], result["info"]))
        stop_server(proc)
        time.sleep(1.0)

        proc = start_server()
        asyncio.run(phase_two(result["checks"], result["info"]))
        stop_server(proc)
    except Exception as exc:
        result["fatal_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if proc is not None:
            stop_server(proc)
        if fixture is not None:
            fixture.shutdown()
            fixture.server_close()
        result["port_released"] = wait_port_closed(PORT, 15.0)
        result["stderr_tail"] = (
            (VAR / "smoke_m5.stderr.log")
            .read_text(encoding="utf-8", errors="replace")
            .splitlines()[-20:]
            if (VAR / "smoke_m5.stderr.log").exists()
            else []
        )
        (VAR / "smoke_m5.json").write_text(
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
