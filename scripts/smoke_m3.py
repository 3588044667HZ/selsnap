from __future__ import annotations

import asyncio
import base64
import functools
import http.server
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
VAR = ROOT / "var"
HOST = "127.0.0.1"
PORT = 8790
URL = f"http://{HOST}:{PORT}/mcp"
FIXTURE_PORT = 8789
FIXTURE_BASE = f"http://{HOST}:{FIXTURE_PORT}"
ARTIFACT_DIR = VAR / "m3-smoke-artifacts"
PROFILE_DIR = VAR / "m3-smoke-profiles"

SLOW_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>M3 Slow</title></head>
<body>
  <div id="app"></div>
  <div style="height: 1200px"></div>
  <script>
    setTimeout(function () {
      document.getElementById("app").innerHTML =
        '<button id="lateBtn" style="position:absolute;left:20px;top:20px" ' +
        'onclick="this.textContent=\\'Late Clicked\\'">Late Button</button>' +
        '<input id="lateInput" type="text" style="position:absolute;left:20px;top:70px">' +
        '<div id="box" style="position:absolute;left:50px;top:140px;width:200px;height:80px;background:#ff0000">Box</div>';
    }, 1500);
  </script>
</body></html>
"""

BLANK_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Blank</title></head>
<body></body></html>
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


def image_bytes(result) -> bytes | None:
    for block in result.content:
        if getattr(block, "type", None) == "image":
            return base64.b64decode(block.data)
    return None


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        return


class QuietServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        return


def write_fixtures() -> None:
    directory = VAR / "m3-smoke-fixtures"
    if directory.exists():
        import shutil

        shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    (directory / "slow.html").write_text(SLOW_HTML, encoding="utf-8")
    (directory / "blank.html").write_text(BLANK_HTML, encoding="utf-8")


async def call(session: ClientSession, tool: str, args: dict) -> dict:
    return payload(await session.call_tool(tool, args))


def ref_of(pattern: str, snapshot: str) -> str | None:
    match = re.search(pattern, snapshot or "", re.M)
    return match.group(1) if match else None


async def run_checks(checks: list[dict], info: dict) -> None:
    async with httpx2.AsyncClient(
        timeout=httpx2.Timeout(30.0, read=240.0)
    ) as http_client:
        async with streamable_http_client(URL, http_client=http_client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                names = {tool.name for tool in (await session.list_tools()).tools}
                expected = {
                    "navigate",
                    "screenshot",
                    "element_info",
                    "query",
                    "wait_for",
                    "snapshot",
                }
                check(checks, "工具面包含 dev-tools", expected <= names, sorted(names))

                opened = await call(
                    session, "session_open", {"name": "m3", "mode": "standard"}
                )
                check(checks, "打开会话", opened.get("ok") is True, opened)

                nav = await call(
                    session,
                    "navigate",
                    {
                        "session": "m3",
                        "url": f"{FIXTURE_BASE}/slow.html",
                        "wait_until": "load",
                    },
                )
                info["empty_nav"] = {
                    "chars": len(nav.get("snapshot") or ""),
                    "diagnostics": nav.get("diagnostics"),
                    "wait": nav.get("wait"),
                }
                check(
                    checks,
                    "wait_until=load 时空快照返回 diagnostics",
                    nav.get("ok") is True
                    and len(nav.get("snapshot") or "") == 0
                    and (nav.get("diagnostics") or {}).get("empty") is True,
                    info["empty_nav"],
                )

                shot = await session.call_tool(
                    "screenshot",
                    {
                        "session": "m3",
                        "clip": {"x": 50, "y": 140, "width": 200, "height": 80},
                    },
                )
                meta = payload(shot)
                data = image_bytes(shot)
                info["first_screenshot"] = {
                    k: meta.get(k)
                    for k in ("scope", "width", "height", "format", "sha256", "wait")
                }
                pixel = None
                if data:
                    img = Image.open(io.BytesIO(data))
                    pixel = img.convert("RGB").getpixel((10, 10))
                check(
                    checks,
                    "首次截图默认等待渲染并命中 clip",
                    meta.get("ok") is True
                    and meta.get("width") == 200
                    and meta.get("height") == 80
                    and len(meta.get("sha256") or "") == 64
                    and data is not None
                    and pixel == (255, 0, 0),
                    {**info["first_screenshot"], "pixel": pixel},
                )

                jpeg = await session.call_tool(
                    "screenshot",
                    {"session": "m3", "format": "jpeg", "wait_until": "none"},
                )
                jmeta = payload(jpeg)
                jdata = image_bytes(jpeg)
                info["jpeg"] = {
                    k: jmeta.get(k)
                    for k in ("format", "mime_type", "bytes", "sha256", "path")
                }
                check(
                    checks,
                    "JPEG 截图与 hash",
                    jmeta.get("format") == "jpeg"
                    and jmeta.get("mime_type") == "image/jpeg"
                    and (jdata or b"")[:2] == b"\xff\xd8"
                    and str(jmeta.get("path", "")).endswith(".jpg")
                    and len(jmeta.get("sha256") or "") == 64,
                    info["jpeg"],
                )

                waited = await call(
                    session, "wait_for", {"session": "m3", "text": "Late Button", "timeout": 5}
                )
                check(
                    checks,
                    "wait_for text 命中延迟渲染内容",
                    waited.get("ok") is True and waited.get("elapsed_ms", 9999) < 5000,
                    waited,
                )

                snap = await call(session, "snapshot", {"session": "m3"})
                text = snap.get("snapshot") or ""
                button_ref = ref_of(r'^\s*- button "Late Button" \[(e\d+)\]', text)
                info["snapshot"] = {"chars": len(text), "button": button_ref}
                check(
                    checks,
                    "等待后快照包含延迟按钮",
                    button_ref is not None and "diagnostics" not in snap,
                    info["snapshot"],
                )

                info_ref = await call(
                    session, "element_info", {"session": "m3", "ref": button_ref}
                )
                info["element_info"] = {
                    k: info_ref.get(k)
                    for k in ("tag", "rect", "style", "document_rect", "ancestors", "visible")
                }
                check(
                    checks,
                    "element_info 返回 rect/style/祖先",
                    info_ref.get("ok") is True
                    and info_ref.get("tag") == "button"
                    and (info_ref.get("rect") or {}).get("width", 0) > 0
                    and (info_ref.get("style") or {}).get("position") == "absolute"
                    and bool(info_ref.get("document_rect"))
                    and len(info_ref.get("ancestors") or []) >= 2,
                    info["element_info"],
                )

                info_sel = await call(
                    session,
                    "element_info",
                    {"session": "m3", "selector": "#lateBtn"},
                )
                check(
                    checks,
                    "element_info 支持 selector",
                    info_sel.get("ok") is True
                    and info_sel.get("selector") == "#lateBtn"
                    and (info_sel.get("rect") or {}).get("width", 0) > 0,
                    info_sel,
                )

                q_box = await call(
                    session, "query", {"session": "m3", "selector": "#box"}
                )
                box = (q_box.get("refs") or [{}])[0]
                info["query_box"] = {"count": q_box.get("count"), "rect": box.get("rect")}
                check(
                    checks,
                    "query CSS 返回 ref 与 rect",
                    q_box.get("ok") is True
                    and q_box.get("count") == 1
                    and abs(float(box.get("rect", {}).get("width", 0)) - 200) <= 1
                    and abs(float(box.get("rect", {}).get("height", 0)) - 80) <= 1,
                    info["query_box"],
                )

                q_xpath = await call(
                    session,
                    "query",
                    {
                        "session": "m3",
                        "selector": "//button[@id='lateBtn']",
                        "kind": "xpath",
                    },
                )
                xref = (q_xpath.get("refs") or [{}])[0].get("ref")
                info["query_xpath"] = q_xpath
                check(
                    checks,
                    "query XPath 返回可操作 ref",
                    q_xpath.get("ok") is True
                    and q_xpath.get("count") == 1
                    and bool(xref),
                    q_xpath,
                )

                clicked = await call(
                    session, "click", {"session": "m3", "ref": xref}
                )
                check(
                    checks,
                    "query 返回的 ref 可直接动作",
                    clicked.get("ok") is True
                    and "Late Clicked" in "\n".join(
                        (clicked.get("diff") or {}).get("updated") or []
                    ),
                    clicked,
                )

                waited_ref = await call(
                    session,
                    "wait_for",
                    {
                        "session": "m3",
                        "ref": xref,
                        "state": "visible",
                        "timeout": 2,
                    },
                )
                check(
                    checks,
                    "wait_for ref 可见",
                    waited_ref.get("ok") is True,
                    waited_ref,
                )

                waited_net = await call(
                    session,
                    "wait_for",
                    {
                        "session": "m3",
                        "url": "slow.html",
                        "selector": "#box",
                        "network_quiet": 0.3,
                        "timeout": 5,
                    },
                )
                check(
                    checks,
                    "wait_for url+selector+network_quiet",
                    waited_net.get("ok") is True
                    and (waited_net.get("matched") or {}).get("network_quiet") == 0.3,
                    waited_net,
                )

                missing = await call(
                    session,
                    "wait_for",
                    {"session": "m3", "selector": "#missing", "timeout": 0.4},
                )
                check(
                    checks,
                    "wait_for 超时返回 timeout",
                    missing.get("ok") is False
                    and (missing.get("error") or {}).get("code") == "timeout",
                    missing,
                )

                bad_query = await call(
                    session,
                    "query",
                    {"session": "m3", "selector": "#bad("},
                )
                check(
                    checks,
                    "query 非法 selector 返回 invalid_argument",
                    bad_query.get("ok") is False
                    and (bad_query.get("error") or {}).get("code") == "invalid_argument",
                    bad_query,
                )

                blank = await call(
                    session,
                    "navigate",
                    {
                        "session": "m3",
                        "url": f"{FIXTURE_BASE}/blank.html",
                        "wait_until": "render",
                    },
                )
                info["blank"] = blank.get("diagnostics")
                check(
                    checks,
                    "空白页返回空快照诊断",
                    blank.get("ok") is True
                    and (blank.get("diagnostics") or {}).get("empty") is True
                    and (blank.get("diagnostics") or {}).get("reason")
                    in ("no_dom", "all_hidden", "no_meaningful_nodes"),
                    info["blank"],
                )

                bad_clip = await session.call_tool(
                    "screenshot",
                    {
                        "session": "m3",
                        "clip": {"x": 99999, "y": 99999, "width": 10, "height": 10},
                        "wait_until": "none",
                    },
                )
                bad_payload = payload(bad_clip)
                check(
                    checks,
                    "越界 clip 返回 invalid_argument",
                    bad_payload.get("ok") is False
                    and (bad_payload.get("error") or {}).get("code")
                    == "invalid_argument",
                    bad_payload,
                )

                closed = await call(session, "session_close", {"name": "m3"})
                check(checks, "关闭会话", closed.get("ok") is True, closed)

                cdp_open = await call(
                    session, "session_open", {"name": "m3-cdp", "mode": "cdp"}
                )
                cdp_nav = await call(
                    session,
                    "navigate",
                    {"session": "m3-cdp", "url": f"{FIXTURE_BASE}/slow.html"},
                )
                cdp_query = await call(
                    session,
                    "query",
                    {"session": "m3-cdp", "selector": "#lateBtn"},
                )
                cdp_ref = (cdp_query.get("refs") or [{}])[0].get("ref")
                cdp_info = await call(
                    session,
                    "element_info",
                    {"session": "m3-cdp", "ref": cdp_ref},
                )
                cdp_close = await call(
                    session, "session_close", {"name": "m3-cdp"}
                )
                info["cdp"] = {
                    "open": cdp_open.get("ok"),
                    "nav": bool(cdp_nav.get("snapshot")),
                    "query": cdp_query.get("count"),
                    "rect": (cdp_info.get("rect") or {}),
                }
                check(
                    checks,
                    "cdp 下 query/element_info 可用",
                    cdp_open.get("ok") is True
                    and bool(cdp_nav.get("snapshot"))
                    and cdp_query.get("count") == 1
                    and cdp_info.get("ok") is True
                    and (cdp_info.get("rect") or {}).get("width", 0) > 0
                    and cdp_close.get("ok") is True,
                    info["cdp"],
                )


def main() -> int:
    VAR.mkdir(exist_ok=True)
    import shutil

    for path in (ARTIFACT_DIR, PROFILE_DIR):
        shutil.rmtree(path, ignore_errors=True)
    write_fixtures()

    result: dict = {"checks": [], "info": {}}
    fixture = None
    proc = None
    stdout_file = None
    stderr_file = None
    try:
        if not port_is_free(FIXTURE_PORT):
            raise RuntimeError(f"fixture 端口 {FIXTURE_PORT} 被占用")
        handler = functools.partial(QuietHandler, directory=str(VAR / "m3-smoke-fixtures"))
        fixture = QuietServer((HOST, FIXTURE_PORT), handler)
        threading.Thread(target=fixture.serve_forever, daemon=True).start()

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
        env["SELSNAP_AUDIT"] = "0"
        env["SELSNAP_ARTIFACT_DIR"] = str(ARTIFACT_DIR)
        env["SELSNAP_PROFILE_ROOT"] = str(PROFILE_DIR)
        stdout_log = VAR / "smoke_m3.stdout.log"
        stderr_log = VAR / "smoke_m3.stderr.log"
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
            (VAR / "smoke_m3.stderr.log")
            .read_text(encoding="utf-8", errors="replace")
            .splitlines()[-20:]
            if (VAR / "smoke_m3.stderr.log").exists()
            else []
        )
        (VAR / "smoke_m3.json").write_text(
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
