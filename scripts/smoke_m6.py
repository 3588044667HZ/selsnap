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
PORT = 8783
URL = f"http://{HOST}:{PORT}/mcp"
FIXTURE_PORT = 8782
FIXTURE_BASE = f"http://{HOST}:{FIXTURE_PORT}"
AUDIT_DIR = VAR / "m6-smoke-audit"
ARTIFACT_DIR = VAR / "m6-smoke-artifacts"
PROFILE_DIR = VAR / "m6-smoke-profiles"
DOWNLOAD_DIR = VAR / "m6-smoke-downloads"
UPLOAD_ROOT = VAR / "m6-smoke-uploads"

EXTRACT_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Extract</title></head>
<body>
  <h1>Extract Page</h1>
  <div id="content">正文 资料范围</div>
  <table id="tbl">
    <caption>Demo Table</caption>
    <thead><tr><th>Name</th><th>Qty</th></tr></thead>
    <tbody><tr><td>A</td><td>1</td></tr><tr><td>B</td><td>2</td></tr></tbody>
  </table>
  <a id="one" href="/one.html">One</a>
  <a id="two" href="/two.html">Two</a>
  <a id="dl" href="/download">Download</a>
  <a id="popup" href="/popup.html" target="_blank">Popup</a>
  <button id="fetchBtn" onclick="fetch('/api/slow')">Fetch</button>
  <input type="file" id="file" multiple>
  <div id="picked"></div>
  <script>
    document.cookie = "m6page=v0; path=/";
    document.getElementById("file").addEventListener("change", function (event) {
      document.getElementById("picked").textContent =
        Array.from(event.target.files).map(function (f) { return f.name; }).join(",");
    });
  </script>
</body></html>
"""

ONE_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>One</title></head>
<body><h1>One</h1><a href="/popup.html">Popup</a></body></html>"""

POPUP_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>Popup</title></head>
<body><h1>Popup Two</h1></body></html>"""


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
        if getattr(block, "type", "text") == "text":
            texts.append(block.text)
    try:
        return json.loads("\n".join(texts))
    except Exception:
        return {"text": "\n".join(texts)}


def check(checks: list[dict], name: str, ok: bool, detail=None) -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})


def ref_of(result: dict, selector: str) -> str | None:
    refs = result.get("refs") or []
    return refs[0].get("ref") if refs else None


async def call(session: ClientSession, tool: str, args: dict) -> dict:
    return payload(await session.call_tool(tool, args))


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/download"):
            body = b"hello download"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Disposition", 'attachment; filename="report.txt"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/slow"):
            time.sleep(0.5)
            body = b'{"ok": true, "data": "slow"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return super().do_GET()

    def log_message(self, format, *args):
        return


class QuietServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        return


def write_fixtures() -> None:
    directory = VAR / "m6-smoke-fixtures"
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    (directory / "extract.html").write_text(EXTRACT_HTML, encoding="utf-8")
    (directory / "one.html").write_text(ONE_HTML, encoding="utf-8")
    (directory / "popup.html").write_text(POPUP_HTML, encoding="utf-8")
    upload = UPLOAD_ROOT
    shutil.rmtree(upload, ignore_errors=True)
    upload.mkdir(parents=True)
    (upload / "up1.txt").write_text("one", encoding="utf-8")
    (upload / "up2.txt").write_text("two", encoding="utf-8")


async def run_checks(checks: list[dict], info: dict) -> None:
    async with httpx2.AsyncClient(
        timeout=httpx2.Timeout(30.0, read=240.0)
    ) as http_client:
        async with streamable_http_client(URL, http_client=http_client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                names = {tool.name for tool in (await session.list_tools()).tools}
                expected = {
                    "extract",
                    "download",
                    "upload",
                    "tabs",
                    "cookies",
                    "wait_for_response",
                    "print_to_pdf",
                }
                check(checks, "工具面包含 M6 工具", expected <= names, sorted(names))

                opened = await call(
                    session, "session_open", {"name": "m6", "mode": "standard"}
                )
                check(checks, "打开会话", opened.get("ok") is True, opened)
                nav = await call(
                    session,
                    "navigate",
                    {"session": "m6", "url": f"{FIXTURE_BASE}/extract.html"},
                )
                check(
                    checks,
                    "导航 extract fixture",
                    nav.get("ok") is True and "Extract Page" in (nav.get("snapshot") or ""),
                    {k: nav.get(k) for k in ("ok", "doc_id")},
                )

                text = await call(
                    session,
                    "extract",
                    {"session": "m6", "mode": "text", "selector": "#content"},
                )
                table = await call(
                    session,
                    "extract",
                    {"session": "m6", "mode": "table", "selector": "#tbl"},
                )
                links = await call(
                    session,
                    "extract",
                    {"session": "m6", "mode": "links", "limit": 20},
                )
                text_locator = await call(
                    session,
                    "extract",
                    {"session": "m6", "mode": "text", "selector": "text=资料范围"},
                )
                info["extract"] = {
                    "text": text.get("text"),
                    "headers": table.get("headers"),
                    "rows": table.get("rows"),
                    "link_count": links.get("link_count"),
                    "text_locator": text_locator.get("text"),
                }
                check(
                    checks,
                    "extract text/table/links/text=",
                    text.get("ok") is True
                    and "资料范围" in (text.get("text") or "")
                    and table.get("headers") == ["Name", "Qty"]
                    and table.get("rows") == [["A", "1"], ["B", "2"]]
                    and links.get("link_count", 0) >= 4
                    and "资料范围" in (text_locator.get("text") or ""),
                    info["extract"],
                )

                q_dl = await call(
                    session, "query", {"session": "m6", "selector": "#dl"}
                )
                q_fetch = await call(
                    session, "query", {"session": "m6", "selector": "#fetchBtn"}
                )
                q_file = await call(
                    session, "query", {"session": "m6", "selector": "#file"}
                )
                q_popup = await call(
                    session, "query", {"session": "m6", "selector": "#popup"}
                )
                check(
                    checks,
                    "query 定位 M6 元素",
                    all(
                        item.get("count") == 1
                        for item in (q_dl, q_fetch, q_file, q_popup)
                    ),
                    {
                        "dl": q_dl.get("count"),
                        "fetch": q_fetch.get("count"),
                        "file": q_file.get("count"),
                        "popup": q_popup.get("count"),
                    },
                )

                await call(session, "network_logs", {"session": "m6", "clear": True})
                await call(
                    session, "click", {"session": "m6", "ref": ref_of(q_fetch, "#fetchBtn")}
                )
                response = await call(
                    session,
                    "wait_for_response",
                    {
                        "session": "m6",
                        "url_contains": "/api/slow",
                        "status": 200,
                        "timeout": 5,
                    },
                )
                info["wait_for_response"] = response
                check(
                    checks,
                    "wait_for_response 等待接口响应",
                    response.get("ok") is True
                    and (response.get("response") or {}).get("status") == 200
                    and "/api/slow" in (response.get("response") or {}).get("url", ""),
                    response,
                )

                downloaded = await call(
                    session,
                    "download",
                    {"session": "m6", "ref": ref_of(q_dl, "#dl"), "timeout": 10},
                )
                file_path = Path(((downloaded.get("files") or [{}])[0]).get("path") or "")
                info["download"] = downloaded
                check(
                    checks,
                    "download 触发并返回文件",
                    downloaded.get("ok") is True
                    and downloaded.get("count", 0) >= 1
                    and file_path.is_file()
                    and file_path.read_text(encoding="utf-8") == "hello download",
                    downloaded,
                )

                uploaded = await call(
                    session,
                    "upload",
                    {
                        "session": "m6",
                        "ref": ref_of(q_file, "#file"),
                        "paths": [str(UPLOAD_ROOT / "up1.txt"), str(UPLOAD_ROOT / "up2.txt")],
                    },
                )
                picked = await call(
                    session,
                    "extract",
                    {"session": "m6", "mode": "text", "selector": "#picked"},
                )
                info["upload"] = {"upload": uploaded, "picked": picked.get("text")}
                check(
                    checks,
                    "upload 多文件到 file input",
                    uploaded.get("ok") is True
                    and uploaded.get("count") == 2
                    and picked.get("ok") is True
                    and "up1.txt" in (picked.get("text") or "")
                    and "up2.txt" in (picked.get("text") or ""),
                    info["upload"],
                )

                new_tab = await call(
                    session,
                    "tabs",
                    {
                        "session": "m6",
                        "action": "new",
                        "url": f"{FIXTURE_BASE}/one.html",
                    },
                )
                info["tabs_new"] = new_tab
                check(
                    checks,
                    "tabs new/switch/close",
                    new_tab.get("ok") is True
                    and new_tab.get("count") == 2
                    and "one.html" in (new_tab.get("url") or "")
                    and (new_tab.get("active") or {}).get("index") == 1,
                    new_tab,
                )
                await call(session, "tabs", {"session": "m6", "action": "switch", "index": 0})
                closed_tab = await call(
                    session, "tabs", {"session": "m6", "action": "close", "index": 1}
                )
                check(
                    checks,
                    "tabs 关闭后只剩一个",
                    closed_tab.get("ok") is True and closed_tab.get("count") == 1,
                    closed_tab,
                )

                q_popup_again = await call(
                    session, "query", {"session": "m6", "selector": "#popup"}
                )
                popup_click = await call(
                    session,
                    "click",
                    {
                        "session": "m6",
                        "ref": ref_of(q_popup_again, "#popup"),
                    },
                )
                popup_tabs = await call(session, "tabs", {"session": "m6", "action": "list"})
                info["popup"] = {
                    "click": popup_click.get("ok"),
                    "count": popup_tabs.get("count"),
                    "urls": [item.get("url") for item in popup_tabs.get("tabs") or []],
                }
                check(
                    checks,
                    "弹窗/新标签可被 tabs 接管",
                    popup_tabs.get("count", 0) >= 2
                    and any(
                        "popup.html" in (item.get("url") or "")
                        for item in popup_tabs.get("tabs") or []
                    ),
                    info["popup"],
                )
                popup_index = next(
                    (
                        item["index"]
                        for item in popup_tabs.get("tabs") or []
                        if "popup.html" in (item.get("url") or "")
                    ),
                    None,
                )
                if popup_index is not None:
                    await call(
                        session,
                        "tabs",
                        {"session": "m6", "action": "close", "index": popup_index},
                    )

                exported = await call(
                    session,
                    "cookies",
                    {"session": "m6", "action": "export"},
                )
                imported = await call(
                    session,
                    "cookies",
                    {
                        "session": "m6",
                        "action": "import",
                        "cookies": [
                            {
                                "name": "imported_cookie",
                                "value": "secret-cookie-value",
                                "url": f"{FIXTURE_BASE}/",
                                "path": "/",
                            }
                        ],
                    },
                )
                listed = await call(
                    session, "cookies", {"session": "m6", "action": "list"}
                )
                cleared = await call(
                    session, "cookies", {"session": "m6", "action": "clear"}
                )
                info["cookies"] = {
                    "export_path": Path(exported.get("path") or "").exists(),
                    "export_count": exported.get("count"),
                    "imported": imported.get("count"),
                    "listed": [
                        item.get("name") for item in listed.get("cookies") or []
                    ],
                    "cleared": cleared.get("count"),
                }
                check(
                    checks,
                    "cookies export/import/list/clear",
                    bool(info["cookies"]["export_path"])
                    and imported.get("count") == 1
                    and "imported_cookie" in info["cookies"]["listed"]
                    and cleared.get("ok") is True
                    and cleared.get("count", 0) >= 1,
                    info["cookies"],
                )

                pdf = await call(
                    session, "print_to_pdf", {"session": "m6"}
                )
                pdf_path = Path(pdf.get("path") or "")
                info["pdf"] = {
                    "path": str(pdf_path),
                    "bytes": pdf.get("bytes"),
                    "sha256": pdf.get("sha256"),
                }
                check(
                    checks,
                    "print_to_pdf 生成 PDF",
                    pdf.get("ok") is True
                    and pdf_path.is_file()
                    and pdf_path.read_bytes()[:4] == b"%PDF"
                    and len(pdf.get("sha256") or "") == 64,
                    info["pdf"],
                )

                await call(session, "session_close", {"name": "m6"})


def check_audit(checks: list[dict], info: dict) -> None:
    files = sorted(AUDIT_DIR.glob("audit-*.jsonl"))
    raw = "\n".join(path.read_text(encoding="utf-8") for path in files)
    info["audit"] = {
        "files": len(files),
        "cookie_value_leaked": "secret-cookie-value" in raw,
    }
    check(
        checks,
        "审计不记录 cookie value",
        bool(files) and "secret-cookie-value" not in raw,
        info["audit"],
    )


def main() -> int:
    VAR.mkdir(exist_ok=True)
    for path in (AUDIT_DIR, ARTIFACT_DIR, PROFILE_DIR, DOWNLOAD_DIR):
        shutil.rmtree(path, ignore_errors=True)
    write_fixtures()

    result: dict = {"checks": [], "info": {}}
    proc: subprocess.Popen | None = None
    fixture = None
    stdout_file = None
    stderr_file = None
    try:
        if not port_is_free(FIXTURE_PORT):
            raise RuntimeError(f"fixture 端口 {FIXTURE_PORT} 被占用")
        handler = functools.partial(
            Handler, directory=str(VAR / "m6-smoke-fixtures")
        )
        fixture = QuietServer((HOST, FIXTURE_PORT), handler)
        threading.Thread(target=fixture.serve_forever, daemon=True).start()

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
        env["SELSNAP_AUDIT_DIR"] = str(AUDIT_DIR)
        env["SELSNAP_ARTIFACT_DIR"] = str(ARTIFACT_DIR)
        env["SELSNAP_PROFILE_ROOT"] = str(PROFILE_DIR)
        env["SELSNAP_DOWNLOAD_DIR"] = str(DOWNLOAD_DIR)
        env["SELSNAP_UPLOAD_ROOT"] = str(UPLOAD_ROOT)
        stdout_log = VAR / "smoke_m6.stdout.log"
        stderr_log = VAR / "smoke_m6.stderr.log"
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
        check_audit(result["checks"], result["info"])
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
            (VAR / "smoke_m6.stderr.log")
            .read_text(encoding="utf-8", errors="replace")
            .splitlines()[-20:]
            if (VAR / "smoke_m6.stderr.log").exists()
            else []
        )
        (VAR / "smoke_m6.json").write_text(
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
