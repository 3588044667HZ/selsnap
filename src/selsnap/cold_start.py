from __future__ import annotations

import hashlib
import json
import socket
from pathlib import Path
from typing import Any, Sequence

from .performance import summarize_trace

MAX_STARTUP_TRACE_EVENTS = 400000
LONG_TASK_MIN_US = 50000.0
MAX_TRACE_LONG_TASKS = 100
STARTUP_TRACE_WAIT_SECONDS = 10.0


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def build_launch_command(
    executable: str,
    args: Sequence[str] | None,
    port: int,
    *,
    trace_path: str | None = None,
    trace_duration_s: int = 0,
) -> list[str]:
    command = [str(executable), f"--remote-debugging-port={int(port)}"]
    if trace_path:
        command.extend(
            [
                "--trace-startup",
                f"--trace-startup-file={trace_path}",
                f"--trace-startup-duration={max(1, int(trace_duration_s or 1))}",
                "--trace-startup-format=json",
            ]
        )
    command.extend(str(item) for item in (args or []))
    return command


def summarize_startup_trace_file(
    path: str | Path,
    *,
    max_events: int = MAX_STARTUP_TRACE_EVENTS,
) -> dict[str, Any]:
    target = Path(path)
    raw = target.read_bytes()
    if not raw:
        raise ValueError("startup trace file is empty")
    data = json.loads(raw.decode("utf-8", errors="replace"))
    if isinstance(data, dict):
        events = data.get("traceEvents")
        if not isinstance(events, list):
            raise ValueError("startup trace JSON has no traceEvents list")
        trace_format = "traceEvents"
    elif isinstance(data, list):
        events = data
        trace_format = "array"
    else:
        raise ValueError("unsupported startup trace JSON shape")
    event_count = len(events)
    summary = summarize_trace(events[:max_events])
    return {
        "available": True,
        "format": trace_format,
        "event_count": event_count,
        "truncated": event_count > max_events,
        "top_events": summary.get("top_events") or [],
        "timeline": extract_startup_timeline(events),
        "artifact": {
            "path": str(target.resolve()),
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        },
    }


def extract_startup_timeline(events: list[Any]) -> dict[str, Any]:
    evs = [item for item in (events or []) if isinstance(item, dict)]
    main_nav: dict[str, Any] | None = None
    for item in evs:
        if item.get("name") != "navigationStart" or item.get("ts") is None:
            continue
        args = item.get("args") if isinstance(item.get("args"), dict) else {}
        data = args.get("data") if isinstance(args.get("data"), dict) else {}
        if data.get("documentLoaderURL"):
            main_nav = item
            break
    if main_nav is None:
        main_nav = next(
            (
                item
                for item in evs
                if item.get("name") == "navigationStart" and item.get("ts") is not None
            ),
            None,
        )
    if main_nav is None:
        return {"available": False}
    nav_ts = float(main_nav.get("ts") or 0.0)
    pid = main_nav.get("pid")
    tid = main_nav.get("tid")
    args = main_nav.get("args") if isinstance(main_nav.get("args"), dict) else {}
    data = args.get("data") if isinstance(args.get("data"), dict) else {}

    main_events = [
        item
        for item in evs
        if item.get("pid") == pid
        and item.get("tid") == tid
        and isinstance(item.get("ts"), (int, float))
    ]

    def _last_mark(name: str) -> float | None:
        found: float | None = None
        for item in main_events:
            if item.get("name") != name:
                continue
            ts = float(item.get("ts") or 0.0)
            if ts >= nav_ts:
                found = ts
        return found

    dcl_ts = _last_mark("domContentLoadedEventEnd")
    load_ts = _last_mark("loadEventEnd")
    raw_tasks = [
        item
        for item in main_events
        if item.get("name") == "ThreadControllerImpl::RunTask"
        and item.get("ph") == "X"
        and isinstance(item.get("dur"), (int, float))
        and float(item["dur"]) >= LONG_TASK_MIN_US
        and float(item.get("ts") or 0.0) + float(item["dur"]) >= nav_ts
    ]
    raw_tasks.sort(key=lambda item: float(item.get("ts") or 0.0))
    long_tasks: list[dict[str, Any]] = []
    for task in raw_tasks[:MAX_TRACE_LONG_TASKS]:
        start = float(task.get("ts") or 0.0)
        end = start + float(task.get("dur") or 0.0)
        attribution: dict[str, float] = {}
        for child in main_events:
            if child is task:
                continue
            child_ts = float(child.get("ts") or 0.0)
            child_dur = float(child.get("dur") or 0.0)
            if child_dur <= 0 or child_ts < start - 200 or child_ts + child_dur > end + 200:
                continue
            cat = str(child.get("cat") or "")
            name = str(child.get("name") or "")
            if "devtools.timeline" not in cat or not name or name.endswith("::RunTask"):
                continue
            child_ms = round(child_dur / 1000.0, 1)
            if child_ms > attribution.get(name, 0.0):
                attribution[name] = child_ms
        top_attr = sorted(attribution.items(), key=lambda pair: -pair[1])[:4]
        dur_ms = round(float(task.get("dur") or 0.0) / 1000.0, 1)
        long_tasks.append(
            {
                "start_ms": round((start - nav_ts) / 1000.0, 1),
                "dur_ms": dur_ms,
                "blocking_ms": round(max(0.0, dur_ms - 50.0), 1),
                "attribution": [
                    {"name": name, "dur_ms": value} for name, value in top_attr
                ],
            }
        )
    return {
        "available": True,
        "document_url": str(data.get("documentLoaderURL") or ""),
        "renderer_pid": pid,
        "renderer_tid": tid,
        "dom_content_loaded_ms": (
            round((dcl_ts - nav_ts) / 1000.0, 1) if dcl_ts is not None else None
        ),
        "load_ms": (
            round((load_ts - nav_ts) / 1000.0, 1) if load_ts is not None else None
        ),
        "long_task_count": len(raw_tasks),
        "long_tasks_truncated": len(raw_tasks) > len(long_tasks),
        "long_tasks": long_tasks,
    }
