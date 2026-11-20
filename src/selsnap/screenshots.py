from __future__ import annotations

import hashlib
import io
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw, ImageFont

from .actions import normalize_ref
from .errors import ToolError
from .snapshot import flatten_refs, ref_order

if TYPE_CHECKING:
    from .config import Settings
    from .sessions import SessionActor

MAX_IMAGE_PIXELS = 40_000_000
VALID_FORMATS = ("png", "jpeg", "jpg")


def _normalize_format(image_format: str | None) -> str:
    value = (image_format or "png").strip().lower()
    if value not in VALID_FORMATS:
        raise ToolError(
            "invalid_argument", f"不支持的图片格式：{image_format}", hint="png / jpeg"
        )
    return "jpeg" if value == "jpg" else value


def _validate_clip(
    clip: Any, image: Image.Image, scale_x: float, scale_y: float
) -> tuple[int, int, int, int]:
    if not isinstance(clip, dict):
        raise ToolError("invalid_argument", "clip 必须是 {x,y,width,height} 对象")
    try:
        x = float(clip["x"])
        y = float(clip["y"])
        width = float(clip["width"])
        height = float(clip["height"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ToolError(
            "invalid_argument", "clip 需要数字字段 x/y/width/height"
        ) from exc
    if width <= 0 or height <= 0:
        raise ToolError("invalid_argument", "clip.width / clip.height 必须大于 0")
    left = int(round(x * scale_x))
    top = int(round(y * scale_y))
    right = int(round((x + width) * scale_x))
    bottom = int(round((y + height) * scale_y))
    if right <= 0 or bottom <= 0 or left >= image.width or top >= image.height:
        raise ToolError(
            "invalid_argument",
            "clip 区域完全在截图之外",
            details={
                "clip": clip,
                "image": {"width": image.width, "height": image.height},
            },
        )
    left = max(0, min(left, image.width - 1))
    top = max(0, min(top, image.height - 1))
    right = max(left + 1, min(right, image.width))
    bottom = max(top + 1, min(bottom, image.height))
    return left, top, right, bottom


def _load_font(scale: float) -> ImageFont.ImageFont:
    size = max(11, int(round(13 * max(1.0, scale))))
    try:
        return ImageFont.truetype("arial.ttf", size)
    except Exception:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()


def _draw_annotation(
    image: Image.Image,
    rects: list[dict[str, Any]],
    *,
    scale_x: float,
    scale_y: float,
    offset_x: float,
    offset_y: float,
) -> None:
    draw = ImageDraw.Draw(image)
    font = _load_font(max(scale_x, scale_y))
    for item in rects:
        ref = str(item.get("ref") or "")
        if not ref:
            continue
        x = (float(item["x"]) + offset_x) * scale_x
        y = (float(item["y"]) + offset_y) * scale_y
        width = float(item["width"]) * scale_x
        height = float(item["height"]) * scale_y
        if width < 4 or height < 4:
            continue
        left, top = int(round(x)), int(round(y))
        right, bottom = int(round(x + width)), int(round(y + height))
        if right <= 0 or bottom <= 0 or left >= image.width or top >= image.height:
            continue
        draw.rectangle(
            [left, top, min(right, image.width - 1), min(bottom, image.height - 1)],
            outline=(255, 40, 40),
            width=max(1, int(round(scale_x))),
        )
        label = ref
        try:
            text_box = draw.textbbox((0, 0), label, font=font)
            text_w = text_box[2] - text_box[0]
            text_h = text_box[3] - text_box[1]
        except Exception:
            text_w, text_h = 6 * len(label), 10
        pad = 3
        label_x = min(max(left, 0), max(0, image.width - text_w - 2 * pad))
        label_y = top - text_h - 2 * pad
        if label_y < 0:
            label_y = min(bottom + 1, max(0, image.height - text_h - 2 * pad))
        draw.rectangle(
            [
                label_x,
                label_y,
                min(label_x + text_w + 2 * pad, image.width - 1),
                min(label_y + text_h + 2 * pad, image.height - 1),
            ],
            fill=(0, 0, 0),
        )
        draw.text((label_x + pad, label_y + pad), label, fill=(255, 230, 0), font=font)


def _scope_refs(actor: "SessionActor", current_doc: str | None) -> list[str]:
    if not actor.last_tree or (current_doc and actor.last_doc_id != current_doc):
        return []
    return sorted(flatten_refs(actor.last_tree).keys(), key=ref_order)


def capture_screenshot(
    actor: "SessionActor",
    settings: "Settings",
    ref: str | None = None,
    full_page: bool = False,
    annotate: bool = False,
    clip: dict[str, float] | None = None,
    image_format: str | None = "png",
    quality: int = 85,
    wait_until: str = "render",
    settle_timeout: float | None = None,
    min_nodes: int = 0,
) -> tuple[bytes, dict[str, Any]]:
    backend = actor.backend
    if backend.has_dialog():
        raise ToolError(
            "dialog_open",
            "页面上有未处理的对话框，无法截图",
            hint="先用 dialog 工具 accept/dismiss 处理对话框",
        )
    ref = normalize_ref(ref) if ref is not None else None
    if ref is not None and clip is not None:
        raise ToolError("invalid_argument", "ref 与 clip 不能同时使用")
    fmt = _normalize_format(image_format)
    if isinstance(quality, bool) or not isinstance(quality, int) or not 1 <= quality <= 100:
        raise ToolError("invalid_argument", "quality 必须是 1..100 的整数")
    if wait_until:
        wait_info = backend.wait_until(
            wait_until,
            timeout=settle_timeout if settle_timeout is not None else settings.settle_timeout,
            min_nodes=min_nodes,
        )
    else:
        wait_info = {"wait_until": "none", "skipped": True, "elapsed_ms": 0.0}
    if ref is not None:
        current = backend.doc_id()
        if actor.last_doc_id and current != actor.last_doc_id:
            raise ToolError(
                "stale_ref",
                "页面已变化：ref 属于旧文档",
                hint="重新调用 snapshot 后使用新的 ref",
                details={"doc_id": current, "expected_doc_id": actor.last_doc_id},
            )
        scroll = backend.scroll_ref_into_view(ref)
        if not scroll.get("found"):
            raise ToolError(
                "stale_ref",
                "元素已不存在于当前页面",
                hint="重新调用 snapshot 获取最新 ref",
                details={"ref": ref},
            )
        probe = backend.probe_ref(ref)
        if not probe.get("found"):
            raise ToolError(
                "stale_ref",
                "元素已不存在于当前页面",
                hint="重新调用 snapshot 获取最新 ref",
                details={"ref": ref},
            )
        if not probe.get("visible"):
            raise ToolError(
                "not_actionable",
                "元素不可见，无法截图",
                details={"ref": ref, "reason": "offscreen"},
            )

    scope = "element" if ref else ("full_page" if full_page else "viewport")
    need_full = bool(full_page or ref)
    png = backend.screenshot_png(full_page=need_full)
    try:
        image = Image.open(io.BytesIO(png))
        image.load()
    except Exception as exc:
        raise ToolError(
            "screenshot_failed",
            f"截图数据无法解析：{type(exc).__name__}",
        ) from exc
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise ToolError(
            "screenshot_failed",
            "页面过大，截图超过像素上限",
            details={"width": image.width, "height": image.height},
        )
    image = image.convert("RGB")

    current_doc = backend.doc_id()
    refs = _scope_refs(actor, current_doc)
    metrics = backend.collect_ref_rects(refs) if refs else {}
    inner_width = float(metrics.get("inner_width") or image.width)
    inner_height = float(metrics.get("inner_height") or image.height)
    scroll_width = float(metrics.get("scroll_width") or inner_width)
    scroll_height = float(metrics.get("scroll_height") or inner_height)

    if need_full:
        scale_x = image.width / max(scroll_width, 1.0)
        scale_y = image.height / max(scroll_height, 1.0)
    else:
        scale_x = image.width / max(inner_width, 1.0)
        scale_y = image.height / max(inner_height, 1.0)

    rects = list(metrics.get("refs") or [])
    offset_x = float(metrics.get("scroll_x") or 0.0) if need_full else 0.0
    offset_y = float(metrics.get("scroll_y") or 0.0) if need_full else 0.0
    if annotate and rects and actor.last_doc_id == current_doc:
        _draw_annotation(
            image,
            rects,
            scale_x=scale_x,
            scale_y=scale_y,
            offset_x=offset_x,
            offset_y=offset_y,
        )

    if ref is not None:
        target = next((item for item in rects if item.get("ref") == ref), None)
        if target is None:
            raise ToolError(
                "screenshot_failed",
                "无法计算元素截图区域",
                details={"ref": ref},
            )
        left = int(round((float(target["x"]) + float(metrics.get("scroll_x") or 0))
                         * scale_x))
        top = int(round((float(target["y"]) + float(metrics.get("scroll_y") or 0))
                        * scale_y))
        right = int(round(left + float(target["width"]) * scale_x))
        bottom = int(round(top + float(target["height"]) * scale_y))
        left = max(0, min(left, image.width - 1))
        top = max(0, min(top, image.height - 1))
        right = max(left + 1, min(right, image.width))
        bottom = max(top + 1, min(bottom, image.height))
        image = image.crop((left, top, right, bottom))

    if clip is not None:
        left, top, right, bottom = _validate_clip(clip, image, scale_x, scale_y)
        image = image.crop((left, top, right, bottom))

    buffer = io.BytesIO()
    if fmt == "jpeg":
        image.convert("RGB").save(buffer, format="JPEG", quality=quality)
    else:
        image.save(buffer, format="PNG")
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    target_dir = Path(settings.artifact_dir) / actor.name
    target_dir.mkdir(parents=True, exist_ok=True)
    extension = "jpg" if fmt == "jpeg" else "png"
    path = target_dir / f"screenshot-{stamp}.{extension}"
    path.write_bytes(data)
    try:
        current_url = backend.current_url
    except Exception:
        current_url = actor.last_url

    meta = {
        "ok": True,
        "session": actor.name,
        "scope": scope,
        "ref": ref,
        "annotated": bool(annotate),
        "full_page": bool(need_full),
        "format": fmt,
        "mime_type": "image/jpeg" if fmt == "jpeg" else "image/png",
        "quality": quality if fmt == "jpeg" else None,
        "clip": clip,
        "width": image.width,
        "height": image.height,
        "bytes": len(data),
        "sha256": digest,
        "path": str(path.resolve()),
        "doc_id": current_doc,
        "url": current_url,
        "wait": wait_info,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_ms": 0,
    }
    return data, meta
