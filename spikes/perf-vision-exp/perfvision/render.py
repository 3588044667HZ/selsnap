from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .facts import detail_facts, overview_facts
from .model import CATEGORY_ORDER, Recording, Task, fmt_num


@dataclass
class Rendered:
    text: str | None
    image: Image.Image | None
    facts_shown: set[str]


_FONT_FILES = {
    "ui": ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"),
    "ui_bold": ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"),
    "mono": ("consola.ttf", "cour.ttf", "DejaVuSansMono.ttf"),
    "mono_bold": ("consolab.ttf", "courbd.ttf", "DejaVuSansMono-Bold.ttf"),
}
_FONT_DIRS = (
    Path(r"C:\Windows\Fonts"),
    Path("/usr/share/fonts/truetype/msttcorefonts"),
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts/truetype/liberation"),
)


@lru_cache(maxsize=None)
def _font(kind: str, size: int) -> ImageFont.ImageFont:
    for directory in _FONT_DIRS:
        for name in _FONT_FILES[kind]:
            path = directory / name
            if path.is_file():
                try:
                    return ImageFont.truetype(str(path), size)
                except OSError:
                    continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


_SCRATCH = ImageDraw.Draw(Image.new("RGB", (8, 8)))


def _tw(text: str, font: ImageFont.ImageFont) -> float:
    return _SCRATCH.textlength(text, font=font)


def _fit_font(kind: str, text: str, max_width: float, start_size: int, min_size: int = 8) -> ImageFont.ImageFont:
    size = start_size
    while size > min_size:
        font = _font(kind, size)
        if _tw(text, font) <= max_width:
            return font
        size -= 1
    return _font(kind, min_size)


def _wrap(
    text: str,
    font: ImageFont.ImageFont,
    max_width: float,
) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split(" ")
        cur = ""
        for word in words:
            candidate = word if not cur else f"{cur} {word}"
            if _tw(candidate, font) <= max_width:
                cur = candidate
                continue
            if cur:
                lines.append(cur)
                cur = ""
            if _tw(word, font) <= max_width:
                cur = word
                continue
            chunk = ""
            for ch in word:
                if chunk and _tw(chunk + ch, font) > max_width:
                    lines.append(chunk)
                    chunk = ch
                else:
                    chunk += ch
            cur = chunk
        lines.append(cur)
    return lines


def _vtop(top: float, height: float, text: str, font: ImageFont.ImageFont) -> float:
    bbox = _SCRATCH.textbbox((0, 0), text or "Ag", font=font)
    th = bbox[3] - bbox[1]
    return top + (height - th) / 2 - bbox[1]


def _put(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font, fill) -> None:
    draw.text((x, y), text, font=font, fill=fill)


def _put_right(draw: ImageDraw.ImageDraw, right_x: float, y: float, text: str, font, fill) -> None:
    draw.text((right_x - _tw(text, font), y), text, font=font, fill=fill)


def _put_centered_y(draw: ImageDraw.ImageDraw, x: float, top: float, height: float, text: str, font, fill) -> None:
    draw.text((x, _vtop(top, height, text, font)), text, font=font, fill=fill)


def _put_right_centered_y(
    draw: ImageDraw.ImageDraw, right_x: float, top: float, height: float, text: str, font, fill
) -> None:
    draw.text((right_x - _tw(text, font), _vtop(top, height, text, font)), text, font=font, fill=fill)


def _panel(draw: ImageDraw.ImageDraw, box: list[float], fill, outline, radius: int = 6) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=1)


HUMAN_BG = (30, 31, 34)
HUMAN_PANEL = (38, 40, 44)
HUMAN_PANEL_ALT = (43, 45, 50)
HUMAN_BORDER = (62, 66, 72)
HUMAN_TEXT = (232, 234, 237)
HUMAN_MUTED = (152, 158, 168)
HUMAN_GRID = (54, 57, 63)

HUMAN_CAT_COLORS = {
    "script": (242, 185, 75),
    "system": (154, 160, 166),
    "render": (179, 157, 219),
    "load": (94, 158, 255),
    "paint": (109, 213, 140),
    "message": (255, 138, 101),
}

LLM_BG = (255, 255, 255)
LLM_PANEL = (247, 248, 250)
LLM_PANEL_ALT = (240, 242, 246)
LLM_BORDER = (204, 208, 215)
LLM_TEXT = (16, 19, 24)
LLM_MUTED = (76, 83, 94)
LLM_GRID = (222, 226, 232)

LLM_CAT_COLORS = {
    "script": (180, 105, 0),
    "system": (71, 78, 90),
    "render": (109, 53, 196),
    "load": (29, 78, 216),
    "paint": (4, 120, 87),
    "message": (185, 28, 28),
}


def _human_cat(category: str) -> tuple[int, int, int]:
    return HUMAN_CAT_COLORS.get(category, (140, 144, 152))


def _llm_cat(category: str) -> tuple[int, int, int]:
    return LLM_CAT_COLORS.get(category, (90, 96, 106))


def render_text_overview(rec: Recording) -> Rendered:
    facts = overview_facts(rec)
    lines = ["PERFTRACE OVERVIEW (scope=overview)"]
    for fact in facts:
        lines.append(f"[F:{fact.id}] {fact.text}")
    return Rendered(
        text="\n".join(lines),
        image=None,
        facts_shown={fact.id for fact in facts},
    )


def render_text_detail(rec: Recording, token: str) -> Rendered:
    facts = detail_facts(rec, token)
    lines = [f"PERFTRACE DETAIL (scope=detail:{token})"]
    for fact in facts:
        lines.append(f"[F:{fact.id}] {fact.text}")
    return Rendered(
        text="\n".join(lines),
        image=None,
        facts_shown={fact.id for fact in facts},
    )


def render_human_overview(rec: Recording) -> Rendered:
    facts = overview_facts(rec)
    by_id = {fact.id: fact for fact in facts}

    W = 1680
    pad = 14
    gap = 12
    header_h = 108
    timeline_h = 236
    LW = 620
    xR = pad + LW + gap
    RW = W - pad - xR

    summary_h = 28 + len(CATEGORY_ORDER) * 26 + 12
    groups = rec.summary_by_source()
    groups_h = 28 + len(groups) * 25 + 12

    res_font = _font("mono", 12)
    res_lines = [
        _wrap(by_id[f"resource.{item.token}"].text, res_font, LW - 24)
        for item in rec.resources
    ]
    res_h = 28 + sum(len(lines) * 17 + 8 for lines in res_lines) + 4
    left_total = summary_h + gap + groups_h + gap + res_h

    tasks_default_h = 28 + 24 + len(rec.tasks) * 28 + 10
    row_b_h = max(left_total, tasks_default_h)
    row_h = max(26, min(36, (row_b_h - 66) // max(1, len(rec.tasks))))

    shift_font = _font("mono", 12)
    shift_lines = [
        _wrap(by_id[f"shift.{item.token}"].text, shift_font, LW - 24)
        for item in rec.shifts
    ]
    shifts_h = 28 + sum(len(lines) * 16 + 8 for lines in shift_lines) + 8

    insight_font = _font("mono", 12)
    insight_lines = [
        _wrap(by_id[f"insight.{item.token}"].text, insight_font, RW - 28)
        for item in rec.insights
    ]
    insights_h = 28 + sum(len(lines) * 16 + 6 for lines in insight_lines) + 8
    row_c_h = max(shifts_h, insights_h, 100)

    H = pad + header_h + gap + timeline_h + gap + row_b_h + gap + row_c_h + pad
    img = Image.new("RGB", (W, H), HUMAN_BG)
    draw = ImageDraw.Draw(img)

    # Header
    hy = pad
    _panel(draw, [pad, hy, W - pad, hy + header_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(draw, pad + 14, hy + 11, by_id["meta.title"].text, _font("ui_bold", 21), HUMAN_TEXT)
    _put_right(
        draw, W - pad - 14, hy + 14, by_id["meta.range_ms"].text, _font("mono_bold", 16), HUMAN_MUTED
    )
    _put(draw, pad + 14, hy + 44, by_id["meta.url"].text, _font("mono", 13), HUMAN_MUTED)
    chips = [
        by_id[key].text
        for key in (
            "meta.fcp_ms",
            "meta.dcl_ms",
            "meta.lcp",
            "meta.load_ms",
            "meta.cls",
            "meta.insights_total",
        )
    ]
    chip_font = _font("mono_bold", 14)
    cx = pad + 14
    cy = hy + 72
    for chip in chips:
        cw = _tw(chip, chip_font) + 18
        if cx + cw > W - pad - 14:
            cx = pad + 14
            cy += 32
        draw.rounded_rectangle(
            [cx, cy, cx + cw, cy + 26], radius=5, fill=(50, 53, 59), outline=HUMAN_BORDER
        )
        _put_centered_y(draw, cx + 9, cy, 26, chip, chip_font, HUMAN_TEXT)
        cx += cw + 8

    # Timeline
    ty = pad + header_h + gap
    _panel(draw, [pad, ty, W - pad, ty + timeline_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(draw, pad + 14, ty + 9, "Timeline", _font("ui_bold", 15), HUMAN_TEXT)

    lx = W - pad - 14
    leg_font = _font("ui", 12)
    for cat in reversed(CATEGORY_ORDER):
        tw_leg = _tw(cat, leg_font)
        lx -= tw_leg
        _put(draw, lx, ty + 11, cat, leg_font, HUMAN_MUTED)
        lx -= 16
        draw.rectangle([lx, ty + 14, lx + 10, ty + 24], fill=_human_cat(cat))
        lx -= 16

    range_ms = max(float(rec.range_ms), 1.0)
    tx0 = pad + 86
    tx1 = W - pad - 18

    def hx(ms: float) -> float:
        clamped = max(0.0, min(range_ms, float(ms)))
        return tx0 + (clamped / range_ms) * (tx1 - tx0)

    tick = 0.0
    while tick <= range_ms + 1e-6:
        gx = hx(tick)
        draw.line([(gx, ty + 62), (gx, ty + 200)], fill=HUMAN_GRID, width=1)
        _put(draw, gx + 2, ty + 208, f"{fmt_num(tick)}ms", _font("mono", 10), HUMAN_MUTED)
        tick += 1000.0

    markers = [
        (f"DCL {fmt_num(rec.dcl_ms)}ms", rec.dcl_ms, (138, 180, 248)),
        (f"FCP {fmt_num(rec.fcp_ms)}ms", rec.fcp_ms, (109, 213, 140)),
        (f"LCP {fmt_num(rec.lcp_ms)}ms", rec.lcp_ms, (242, 139, 130)),
        (f"Load {fmt_num(rec.load_ms)}ms", rec.load_ms, (255, 214, 102)),
    ]
    tag_font = _font("mono_bold", 10)
    for index, (label, ms, color) in enumerate(markers):
        gx = hx(ms)
        for seg in range(int(ty + 60), int(ty + 200), 8):
            draw.line([(gx, seg), (gx, min(seg + 4, ty + 200))], fill=color, width=1)
        tw_tag = _tw(label, tag_font)
        tag_x = min(max(gx - tw_tag / 2 - 4, pad + 8), W - pad - 8 - tw_tag - 8)
        tag_y = ty + 29 + (index % 2) * 14
        draw.rounded_rectangle(
            [tag_x, tag_y, tag_x + tw_tag + 8, tag_y + 14], radius=3, fill=(48, 52, 59), outline=color
        )
        _put(draw, tag_x + 4, tag_y + 2, label, tag_font, color)

    _put(draw, pad + 12, ty + 74, "Network", _font("ui", 11), HUMAN_MUTED)
    for index, item in enumerate(rec.resources):
        ry = ty + 64 + index * 12
        bx0 = hx(item.start_ms)
        bx1 = max(hx(item.start_ms + item.dur_ms), bx0 + 2)
        draw.rounded_rectangle([bx0, ry, bx1, ry + 10], radius=2, fill=(66, 124, 214))
        _put_centered_y(draw, bx0 + 3, ry, 10, item.token, _font("mono_bold", 9), (14, 20, 30))

    _put(draw, pad + 12, ty + 114, "Main", _font("ui", 11), HUMAN_MUTED)
    _put(draw, pad + 12, ty + 128, "thread", _font("ui", 11), HUMAN_MUTED)
    chrono_tasks = sorted(rec.tasks, key=lambda t: (t.start_ms, t.token))
    for index, task in enumerate(chrono_tasks):
        lane_y = ty + (108 if index % 2 == 0 else 152)
        bx0 = hx(task.start_ms)
        bx1 = max(hx(task.end_ms()), bx0 + 2)
        bar_y = lane_y + 14
        color = _human_cat(task.category)
        draw.rounded_rectangle([bx0, bar_y, bx1, bar_y + 20], radius=3, fill=color)
        _put(draw, bx0 + 1, lane_y, task.token, _font("mono_bold", 11), HUMAN_TEXT)
        dur_label = f"{fmt_num(task.dur_ms)}ms"
        dur_font = _font("mono_bold", 10)
        if _tw(dur_label, dur_font) + 10 <= bx1 - bx0:
            _put_centered_y(draw, bx0 + 5, bar_y, 20, dur_label, dur_font, (22, 24, 28))
    draw.line([(pad + 8, ty + 204), (W - pad - 8, ty + 204)], fill=HUMAN_BORDER, width=1)
    _put(draw, pad + 12, ty + 208, "ms", _font("mono", 10), HUMAN_MUTED)

    # Row B: left column summaries / groups / resources
    yB = ty + timeline_h + gap
    px = pad
    _panel(draw, [px, yB, px + LW, yB + summary_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(draw, px + 12, yB + 8, "Summary", _font("ui_bold", 15), HUMAN_TEXT)
    totals = rec.summary_by_category()
    max_total = max(totals.values()) if totals else 0.0
    sf = _font("mono", 13)
    for index, cat in enumerate(CATEGORY_ORDER):
        row_y = yB + 28 + index * 26
        text = by_id[f"summary.{cat}"].text
        _put_centered_y(draw, px + 12, row_y, 26, text, sf, HUMAN_TEXT)
        bar_x = px + 196
        bar_w = LW - 196 - 16
        draw.rectangle([bar_x, row_y + 7, bar_x + bar_w, row_y + 19], fill=(50, 52, 58))
        value = float(totals.get(cat, 0.0))
        if max_total > 0 and value > 0:
            fill_w = max(3.0, bar_w * value / max_total)
            draw.rectangle([bar_x, row_y + 7, bar_x + fill_w, row_y + 19], fill=_human_cat(cat))

    gy = yB + summary_h + gap
    _panel(draw, [px, gy, px + LW, gy + groups_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(draw, px + 12, gy + 8, "Source groups", _font("ui_bold", 15), HUMAN_TEXT)
    gf = _font("mono", 13)
    for index, _group in enumerate(groups):
        row_y = gy + 28 + index * 25
        _put_centered_y(draw, px + 12, row_y, 25, by_id[f"group.{index}"].text, gf, HUMAN_TEXT)

    ry0 = gy + groups_h + gap
    _panel(draw, [px, ry0, px + LW, ry0 + res_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(draw, px + 12, ry0 + 8, "Resources", _font("ui_bold", 15), HUMAN_TEXT)
    item_y = ry0 + 28
    for index, lines in enumerate(res_lines):
        block_h = len(lines) * 17 + 4
        if index % 2 == 1:
            draw.rectangle([px + 6, item_y - 2, px + LW - 6, item_y - 2 + block_h], fill=HUMAN_PANEL_ALT)
        for line in lines:
            _put(draw, px + 12, item_y, line, res_font, HUMAN_TEXT)
            item_y += 17
        item_y += 8

    # Row B: right column task table
    _panel(draw, [xR, yB, W - pad, yB + row_b_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(
        draw,
        xR + 14,
        yB + 8,
        "Main thread tasks (top-level, chronological)",
        _font("ui_bold", 15),
        HUMAN_TEXT,
    )
    inner_x = xR + 14
    col_token = inner_x
    col_name = inner_x + 60
    col_dur_right = inner_x + 470
    col_start_right = inner_x + 586
    col_cat = inner_x + 604
    col_source = inner_x + 744
    head_font = _font("ui_bold", 11)
    hy2 = yB + 30
    _put(draw, col_token, hy2, "TOKEN", head_font, HUMAN_MUTED)
    _put(draw, col_name, hy2, "TASK NAME", head_font, HUMAN_MUTED)
    _put_right(draw, col_dur_right, hy2, "DURATION", head_font, HUMAN_MUTED)
    _put_right(draw, col_start_right, hy2, "START", head_font, HUMAN_MUTED)
    _put(draw, col_cat, hy2, "CATEGORY", head_font, HUMAN_MUTED)
    _put(draw, col_source, hy2, "SOURCE", head_font, HUMAN_MUTED)
    draw.line([(xR + 8, yB + 50), (W - pad - 8, yB + 50)], fill=HUMAN_BORDER, width=1)

    tok_font = _font("ui_bold", 13)
    name_font = _font("ui", 13)
    num_font = _font("mono", 12)
    source_font = _font("mono", 12)
    for index, task in enumerate(chrono_tasks):
        row_y = yB + 56 + index * row_h
        if index % 2 == 1:
            draw.rectangle([xR + 4, row_y, W - pad - 4, row_y + row_h], fill=HUMAN_PANEL_ALT)
        _put_centered_y(draw, col_token, row_y, row_h, task.token, tok_font, HUMAN_TEXT)
        nf = _fit_font("ui", task.name, col_dur_right - 70 - col_name, 13, 9)
        _put_centered_y(draw, col_name, row_y, row_h, task.name, nf, HUMAN_TEXT)
        _put_right_centered_y(
            draw, col_dur_right, row_y, row_h, f"{fmt_num(task.dur_ms)}ms", num_font, HUMAN_TEXT
        )
        _put_right_centered_y(
            draw, col_start_right, row_y, row_h, f"{fmt_num(task.start_ms)}ms", num_font, HUMAN_TEXT
        )
        dot_y = row_y + (row_h - 8) / 2
        draw.rounded_rectangle(
            [col_cat, dot_y, col_cat + 8, dot_y + 8], radius=2, fill=_human_cat(task.category)
        )
        _put_centered_y(draw, col_cat + 14, row_y, row_h, task.category, name_font, HUMAN_TEXT)
        sfnt = _fit_font("mono", task.source, W - pad - 14 - col_source, 12, 9)
        _put_centered_y(draw, col_source, row_y, row_h, task.source, sfnt, HUMAN_TEXT)
        if index > 0:
            draw.line([(xR + 8, row_y), (W - pad - 8, row_y)], fill=(48, 50, 55), width=1)

    # Row C: shifts + insights
    yC = yB + row_b_h + gap
    _panel(draw, [pad, yC, pad + LW, yC + row_c_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(draw, pad + 12, yC + 8, "Layout shifts", _font("ui_bold", 15), HUMAN_TEXT)
    item_y = yC + 28
    for index, lines in enumerate(shift_lines):
        for line in lines:
            _put(draw, pad + 12, item_y, line, shift_font, HUMAN_TEXT)
            item_y += 16
        item_y += 8

    _panel(draw, [xR, yC, W - pad, yC + row_c_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(draw, xR + 12, yC + 8, "Insights", _font("ui_bold", 15), HUMAN_TEXT)
    item_y = yC + 28
    for lines in insight_lines:
        for line in lines:
            _put(draw, xR + 12, item_y, line, insight_font, HUMAN_TEXT)
            item_y += 16
        item_y += 6

    return Rendered(text=None, image=img, facts_shown={fact.id for fact in facts})


def render_llm_overview(rec: Recording) -> Rendered:
    facts = overview_facts(rec)
    by_id = {fact.id: fact for fact in facts}

    W = 1760
    pad = 24
    gap = 12
    LW = 700
    inner_w = W - 2 * pad

    meta_chips = [
        by_id[key].text
        for key in (
            "meta.fcp_ms",
            "meta.dcl_ms",
            "meta.lcp",
            "meta.load_ms",
            "meta.cls",
            "meta.insights_total",
        )
    ]
    chip_font = _font("mono_bold", 19)
    chip_max = inner_w - 40
    chip_rows = 1
    cx_test = 0.0
    for chip in meta_chips:
        cw = _tw(chip, chip_font) + 24
        if cx_test + cw > chip_max and cx_test > 0:
            chip_rows += 1
            cx_test = 0.0
        cx_test += cw + 10
    header_h = 94 + chip_rows * 50 + 8

    task_rows = sorted(rec.tasks, key=lambda t: (-t.dur_ms, t.start_ms, t.token))
    task_row_h = 30
    tasks_panel_h = 64 + len(task_rows) * task_row_h + 12

    right_x = pad + LW + gap
    right_w = W - pad - right_x
    left_inner = LW - 32
    right_inner = right_w - 32

    summary_rows_h = 30
    summary_h = 48 + len(CATEGORY_ORDER) * summary_rows_h + 12

    shift_font = _font("mono", 16)
    shift_lines = [
        _wrap(by_id[f"shift.{item.token}"].text, shift_font, left_inner)
        for item in rec.shifts
    ]
    shifts_h = 48 + sum(len(lines) * 22 + 10 for lines in shift_lines) + 8

    groups = rec.summary_by_source()
    groups_h = 48 + len(groups) * 28 + 12

    res_font = _font("mono", 16)
    res_lines = [
        _wrap(by_id[f"resource.{item.token}"].text, res_font, right_inner)
        for item in rec.resources
    ]
    res_h = 48 + sum(len(lines) * 22 + 10 for lines in res_lines) + 8

    mid_h = max(summary_h + gap + shifts_h, groups_h + gap + res_h)

    insight_font = _font("mono", 16)
    insight_lines = [
        _wrap(by_id[f"insight.{item.token}"].text, insight_font, inner_w - 32)
        for item in rec.insights
    ]
    insights_h = 48 + sum(len(lines) * 22 + 8 for lines in insight_lines) + 8

    timeline_h = 122

    H = (
        pad
        + header_h
        + gap
        + tasks_panel_h
        + gap
        + mid_h
        + gap
        + insights_h
        + gap
        + timeline_h
        + pad
    )
    img = Image.new("RGB", (W, H), LLM_BG)
    draw = ImageDraw.Draw(img)

    # Header
    hy = pad
    _panel(draw, [pad, hy, W - pad, hy + header_h], LLM_PANEL, LLM_BORDER)
    _put(draw, pad + 20, hy + 14, by_id["meta.title"].text, _font("ui_bold", 28), LLM_TEXT)
    _put_right(draw, W - pad - 20, hy + 18, by_id["meta.range_ms"].text, _font("mono_bold", 21), LLM_TEXT)
    _put(draw, pad + 20, hy + 56, by_id["meta.url"].text, _font("mono", 17), LLM_MUTED)
    cx = pad + 20
    cy = hy + 90
    for chip in meta_chips:
        cw = _tw(chip, chip_font) + 24
        if cx + cw > W - pad - 20:
            cx = pad + 20
            cy += 50
        draw.rounded_rectangle(
            [cx, cy, cx + cw, cy + 40], radius=7, fill=(238, 241, 246), outline=LLM_BORDER
        )
        _put_centered_y(draw, cx + 12, cy, 40, chip, chip_font, LLM_TEXT)
        cx += cw + 10

    # Top tasks by duration
    ty = hy + header_h + gap
    _panel(draw, [pad, ty, W - pad, ty + tasks_panel_h], LLM_PANEL, LLM_BORDER)
    _put(draw, pad + 20, ty + 12, "Top-level tasks by duration (descending)", _font("ui_bold", 20), LLM_TEXT)
    t_inner = pad + 20
    col_token = t_inner + 22
    col_name = t_inner + 86
    col_dur = t_inner + 460
    col_start = t_inner + 610
    col_cat = t_inner + 740
    col_source = t_inner + 920
    col_bar = t_inner + 1260
    bar_w = (W - pad - 20) - col_bar
    head_font = _font("ui_bold", 14)
    head_y = ty + 42
    _put(draw, col_token, head_y, "TOKEN", head_font, LLM_MUTED)
    _put(draw, col_name, head_y, "TASK NAME", head_font, LLM_MUTED)
    _put(draw, col_dur, head_y, "DURATION", head_font, LLM_MUTED)
    _put(draw, col_start, head_y, "START", head_font, LLM_MUTED)
    _put(draw, col_cat, head_y, "CATEGORY", head_font, LLM_MUTED)
    _put(draw, col_source, head_y, "SOURCE", head_font, LLM_MUTED)
    _put(draw, col_bar, head_y, "DURATION BAR", head_font, LLM_MUTED)
    draw.line([(pad + 12, ty + 62), (W - pad - 12, ty + 62)], fill=LLM_BORDER, width=1)

    max_dur = max((t.dur_ms for t in task_rows), default=0.0)
    rows_y = ty + 64
    token_font = _font("mono_bold", 19)
    name_font = _font("ui_bold", 17)
    dur_font = _font("mono_bold", 16)
    mono16 = _font("mono", 16)
    for index, task in enumerate(task_rows):
        row_y = rows_y + index * task_row_h
        if index % 2 == 1:
            draw.rectangle([pad + 8, row_y, W - pad - 8, row_y + task_row_h], fill=LLM_PANEL_ALT)
        color = _llm_cat(task.category)
        sq_y = row_y + (task_row_h - 10) / 2
        draw.rounded_rectangle([t_inner, sq_y, t_inner + 10, sq_y + 10], radius=2, fill=color)
        _put_centered_y(draw, col_token, row_y, task_row_h, task.token, token_font, LLM_TEXT)
        nf = _fit_font("ui_bold", task.name, col_dur - 12 - col_name, 17, 13)
        _put_centered_y(draw, col_name, row_y, task_row_h, task.name, nf, LLM_TEXT)
        _put_centered_y(
            draw, col_dur, row_y, task_row_h, f"dur={fmt_num(task.dur_ms)}ms", dur_font, LLM_TEXT
        )
        _put_centered_y(
            draw, col_start, row_y, task_row_h, f"start={fmt_num(task.start_ms)}ms", mono16, LLM_TEXT
        )
        _put_centered_y(
            draw, col_cat, row_y, task_row_h, f"category={task.category}", mono16, LLM_TEXT
        )
        sfont = _fit_font("mono", f"source={task.source}", col_bar - 12 - col_source, 16, 12)
        _put_centered_y(draw, col_source, row_y, task_row_h, f"source={task.source}", sfont, LLM_TEXT)
        bar_y0 = row_y + (task_row_h - 16) / 2
        draw.rounded_rectangle([col_bar, bar_y0, col_bar + bar_w, bar_y0 + 16], radius=4, fill=(228, 232, 238))
        if max_dur > 0 and task.dur_ms > 0:
            bw = max(4.0, bar_w * task.dur_ms / max_dur)
            draw.rounded_rectangle([col_bar, bar_y0, col_bar + bw, bar_y0 + 16], radius=4, fill=color)

    # Mid row: left summary + shifts
    my = ty + tasks_panel_h + gap
    _panel(draw, [pad, my, pad + LW, my + summary_h], LLM_PANEL, LLM_BORDER)
    _put(draw, pad + 16, my + 12, "Summary by category", _font("ui_bold", 20), LLM_TEXT)
    totals = rec.summary_by_category()
    max_total = max(totals.values()) if totals else 0.0
    sum_font = _font("mono", 17)
    for index, cat in enumerate(CATEGORY_ORDER):
        row_y = my + 48 + index * summary_rows_h
        _put_centered_y(
            draw, pad + 16, row_y, summary_rows_h, by_id[f"summary.{cat}"].text, sum_font, LLM_TEXT
        )
        bar_x = pad + 246
        bar_w = LW - 246 - 16
        draw.rectangle([bar_x, row_y + 8, bar_x + bar_w, row_y + 24], fill=(228, 232, 238))
        value = float(totals.get(cat, 0.0))
        if max_total > 0 and value > 0:
            fw = max(4.0, bar_w * value / max_total)
            draw.rectangle([bar_x, row_y + 8, bar_x + fw, row_y + 24], fill=_llm_cat(cat))

    sy = my + summary_h + gap
    _panel(draw, [pad, sy, pad + LW, sy + shifts_h], LLM_PANEL, LLM_BORDER)
    _put(draw, pad + 16, sy + 12, "Layout shifts", _font("ui_bold", 20), LLM_TEXT)
    item_y = sy + 48
    for lines in shift_lines:
        for line in lines:
            _put(draw, pad + 16, item_y, line, shift_font, LLM_TEXT)
            item_y += 22
        item_y += 10

    # Mid row: right groups + resources (use mid_h for right column if needed)
    gx = right_x
    _panel(draw, [gx, my, W - pad, my + groups_h], LLM_PANEL, LLM_BORDER)
    _put(draw, gx + 16, my + 12, "Source groups", _font("ui_bold", 20), LLM_TEXT)
    grp_font = _font("mono", 16)
    max_main = max((g.main_ms for g in groups), default=0.0)
    max_group_text_w = max(
        (_tw(by_id[f"group.{index}"].text, grp_font) for index in range(len(groups))),
        default=0.0,
    )
    grp_bar_x = gx + 16 + max_group_text_w + 14
    grp_bar_w = (W - pad - 16) - grp_bar_x
    for index, group in enumerate(groups):
        row_y = my + 48 + index * 28
        _put_centered_y(
            draw, gx + 16, row_y, 28, by_id[f"group.{index}"].text, grp_font, LLM_TEXT
        )
        if grp_bar_w >= 60:
            draw.rectangle(
                [grp_bar_x, row_y + 8, grp_bar_x + grp_bar_w, row_y + 22], fill=(228, 232, 238)
            )
            if max_main > 0 and group.main_ms > 0:
                fw = max(4.0, grp_bar_w * group.main_ms / max_main)
                draw.rectangle(
                    [grp_bar_x, row_y + 8, grp_bar_x + fw, row_y + 22], fill=(55, 65, 81)
                )

    rsy = my + groups_h + gap
    _panel(draw, [gx, rsy, W - pad, rsy + res_h], LLM_PANEL, LLM_BORDER)
    _put(draw, gx + 16, rsy + 12, "Resources", _font("ui_bold", 20), LLM_TEXT)
    item_y = rsy + 48
    for lines in res_lines:
        for line in lines:
            _put(draw, gx + 16, item_y, line, res_font, LLM_TEXT)
            item_y += 22
        item_y += 10

    # Insights
    iy = my + mid_h + gap
    _panel(draw, [pad, iy, W - pad, iy + insights_h], LLM_PANEL, LLM_BORDER)
    _put(draw, pad + 16, iy + 12, "Insights", _font("ui_bold", 20), LLM_TEXT)
    item_y = iy + 48
    for lines in insight_lines:
        for line in lines:
            _put(draw, pad + 16, item_y, line, insight_font, LLM_TEXT)
            item_y += 22
        item_y += 8

    # Timeline strip
    ly = iy + insights_h + gap
    _panel(draw, [pad, ly, W - pad, ly + timeline_h], LLM_PANEL, LLM_BORDER)
    _put(draw, pad + 16, ly + 10, "Timeline", _font("ui_bold", 18), LLM_TEXT)
    ltx0 = pad + 28
    ltx1 = W - pad - 28
    range_ms = max(float(rec.range_ms), 1.0)

    def lx_of(ms: float) -> float:
        clamped = max(0.0, min(range_ms, float(ms)))
        return ltx0 + (clamped / range_ms) * (ltx1 - ltx0)

    for index, task in enumerate(sorted(rec.tasks, key=lambda t: (t.start_ms, t.token))):
        lane_y = ly + 44 + (index % 2) * 30
        bx0 = lx_of(task.start_ms)
        bx1 = max(lx_of(task.end_ms()), bx0 + 2)
        _put(draw, bx0, lane_y, task.token, _font("mono_bold", 13), LLM_TEXT)
        draw.rounded_rectangle([bx0, lane_y + 16, bx1, lane_y + 26], radius=2, fill=_llm_cat(task.category))
    _put(draw, pad + 16, ly + 104, "0ms", _font("mono", 11), LLM_MUTED)
    for tick in range(1000, int(range_ms) + 1, 1000):
        _put(draw, lx_of(tick) - 14, ly + 104, f"{tick}ms", _font("mono", 11), LLM_MUTED)

    return Rendered(text=None, image=img, facts_shown={fact.id for fact in facts})


def _detail_rows(rec: Recording, token: str) -> tuple[list[Task], list[tuple[Task, int]]]:
    path = rec.task_path(token)
    target = path[-1]
    rows: list[tuple[Task, int]] = []
    for index, ancestor in enumerate(path[:-1]):
        rows.append((ancestor, index))
    base = len(path) - 1

    def walk(task: Task, rel: int) -> None:
        rows.append((task, base + rel))
        for child in task.children:
            walk(child, rel + 1)

    walk(target, 0)
    return path, rows


_NICE_STEPS = (1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0, 200.0, 500.0, 1000.0, 2000.0, 5000.0, 10000.0)


def _tick_step(span: float, target_ticks: int = 6) -> float:
    for step in _NICE_STEPS:
        if span / step <= target_ticks:
            return step
    return _NICE_STEPS[-1] * (1 + int(span / (target_ticks * _NICE_STEPS[-1])))


def render_human_detail(rec: Recording, token: str) -> Rendered:
    facts = detail_facts(rec, token)
    path, rows = _detail_rows(rec, token)
    target = path[-1]
    max_depth = max(depth for _, depth in rows)

    W = 1500
    pad = 14
    gap = 10
    header_h = 68
    nrows = max_depth + 1
    flame_h = 36 + nrows * 40 + 34

    fact_font = _font("mono", 13)
    fact_lines = [(fact.id, _wrap(fact.text, fact_font, W - 2 * pad - 28)) for fact in facts]
    facts_h = 30 + sum(len(lines) * 18 + 6 for _, lines in fact_lines) + 8

    natural_h = pad + header_h + gap + flame_h + gap + facts_h + pad
    H = max(natural_h, 460)
    img = Image.new("RGB", (W, H), HUMAN_BG)
    draw = ImageDraw.Draw(img)

    hy = pad
    _panel(draw, [pad, hy, W - pad, hy + header_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(
        draw,
        pad + 14,
        hy + 10,
        f'Call chain detail: {target.token} "{target.name}"',
        _font("ui_bold", 20),
        HUMAN_TEXT,
    )
    _put(draw, pad + 14, hy + 40, f"scope=detail:{token}", _font("mono", 12), HUMAN_MUTED)

    fy = hy + header_h + gap
    _panel(draw, [pad, fy, W - pad, fy + flame_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(draw, pad + 14, fy + 9, "Call chain flame chart", _font("ui_bold", 15), HUMAN_TEXT)

    tmin = min(task.start_ms for task, _ in rows)
    tmax = max(task.end_ms() for task, _ in rows)
    span = max(tmax - tmin, 1.0)
    cx0 = pad + 18
    cx1 = W - pad - 18

    def sx(ms: float) -> float:
        return cx0 + ((float(ms) - tmin) / span) * (cx1 - cx0)

    axis_y = fy + 36 + nrows * 40 + 2
    step = _tick_step(span, 7)
    ticks = [tmin]
    tick = (int(tmin / step) + 1) * step
    while tick < tmax - 1e-9:
        ticks.append(float(tick))
        tick += step
    if tmax - ticks[-1] > 1e-6:
        ticks.append(tmax)
    label_font = _font("mono", 10)
    for value in ticks:
        gx = sx(value)
        draw.line([(gx, fy + 34), (gx, axis_y)], fill=HUMAN_GRID, width=1)
    tick_labels = []
    for value in ticks:
        text = f"{fmt_num(round(value, 2))}ms"
        w_label = _tw(text, label_font)
        if abs(value - tmin) < 1e-9:
            lx_text = cx0
        elif abs(value - tmax) < 1e-9:
            lx_text = cx1 - w_label
        else:
            lx_text = min(max(sx(value) - w_label / 2, cx0), cx1 - w_label)
        tick_labels.append((value, text, lx_text, w_label))
    drawn_labels = []
    regular = tick_labels[:-1] if len(tick_labels) > 1 else tick_labels
    for _value, text, lx_text, w_label in regular:
        if drawn_labels and lx_text < drawn_labels[-1][1] + drawn_labels[-1][2] + 10:
            continue
        drawn_labels.append((text, lx_text, w_label))
    if len(tick_labels) > 1:
        last = tick_labels[-1]
        while drawn_labels and drawn_labels[-1][1] + drawn_labels[-1][2] + 8 > last[2]:
            drawn_labels.pop()
        drawn_labels.append((last[1], last[2], last[3]))
    for text, lx_text, _w in drawn_labels:
        _put(draw, lx_text, axis_y + 4, text, label_font, HUMAN_MUTED)
    draw.line([(cx0, axis_y), (cx1, axis_y)], fill=HUMAN_BORDER, width=1)

    tok_font = _font("mono_bold", 11)
    dur_font_small = _font("mono_bold", 10)
    for task, depth in rows:
        row_y = fy + 36 + depth * 40
        bar_y = row_y + 6
        bx0 = sx(task.start_ms)
        bx1 = max(sx(task.end_ms()), bx0 + 2)
        color = _human_cat(task.category)
        draw.rounded_rectangle([bx0, bar_y, bx1, bar_y + 26], radius=3, fill=color)
        dark = (20, 22, 26)
        tok_w = _tw(task.token, tok_font)
        if bx1 - bx0 >= tok_w + 10:
            _put_centered_y(draw, bx0 + 5, bar_y, 26, task.token, tok_font, dark)
            dur_txt = f"{fmt_num(task.dur_ms)}ms"
            dur_w = _tw(dur_txt, dur_font_small)
            show_dur = bx1 - bx0 >= tok_w + dur_w + 22
            if show_dur:
                _put_right_centered_y(draw, bx1 - 5, bar_y, 26, dur_txt, dur_font_small, dark)
            avail_start = bx0 + 12 + tok_w
            avail_end = bx1 - 5 - (dur_w + 8 if show_dur else 0)
            if avail_end - avail_start > 30:
                nf = _fit_font("ui", task.name, avail_end - avail_start, 11, 8)
                _put_centered_y(draw, avail_start, bar_y, 26, task.name, nf, dark)
        else:
            tx_label = min(max(bx0, cx0), cx1 - tok_w)
            _put(draw, tx_label, bar_y - 13, task.token, tok_font, HUMAN_TEXT)

    fy2 = fy + flame_h + gap
    _panel(draw, [pad, fy2, W - pad, fy2 + facts_h], HUMAN_PANEL, HUMAN_BORDER)
    _put(draw, pad + 14, fy2 + 8, "Call chain facts", _font("ui_bold", 15), HUMAN_TEXT)
    item_y = fy2 + 30
    for fact_id, lines in fact_lines:
        fill = (172, 192, 218) if fact_id.startswith("path.") else HUMAN_TEXT
        for line in lines:
            _put(draw, pad + 14, item_y, line, fact_font, fill)
            item_y += 18
        item_y += 6

    return Rendered(text=None, image=img, facts_shown={fact.id for fact in facts})


def render_llm_detail(rec: Recording, token: str) -> Rendered:
    facts = detail_facts(rec, token)
    path, rows = _detail_rows(rec, token)
    target = path[-1]

    W = 1600
    pad = 24
    gap = 12
    inner_w = W - 2 * pad

    path_facts = [fact for fact in facts if fact.id.startswith("path.")]
    path_font = _font("mono", 17)
    path_lines = [(fact.id, _wrap(fact.text, path_font, inner_w - 28)) for fact in path_facts]
    path_h = 0
    if path_lines:
        path_h = 32 + sum(len(lines) * 24 + 12 for _, lines in path_lines) + 8

    task_rows = [(task, depth) for task, depth in rows if not any(task is a for a in path[:-1])]
    row_h = 50
    tasks_half = 36 + len(task_rows) * row_h + 10
    header_h = 92
    natural_h = pad + header_h + gap + path_h + (gap if path_h else 0) + tasks_half + pad
    H = max(natural_h, 440)
    img = Image.new("RGB", (W, H), LLM_BG)
    draw = ImageDraw.Draw(img)

    hy = pad
    _panel(draw, [pad, hy, W - pad, hy + header_h], LLM_PANEL, LLM_BORDER)
    _put(
        draw,
        pad + 20,
        hy + 14,
        f'DETAIL  focus={target.token}  "{target.name}"',
        _font("ui_bold", 27),
        LLM_TEXT,
    )
    _put(draw, pad + 20, hy + 56, f"scope=detail:{token}", _font("mono", 15), LLM_MUTED)

    cy = hy + header_h + gap
    if path_lines:
        _panel(draw, [pad, cy, W - pad, cy + path_h], (240, 243, 248), (150, 165, 190))
        _put(draw, pad + 16, cy + 8, "Ancestor path", _font("ui_bold", 15), LLM_MUTED)
        item_y = cy + 32
        for fact_id, lines in path_lines:
            draw.rectangle([pad + 10, item_y + 1, pad + 14, item_y + len(lines) * 24 - 3], fill=(109, 53, 196))
            for line in lines:
                _put(draw, pad + 24, item_y, line, path_font, LLM_TEXT)
                item_y += 24
            item_y += 12
        cy += path_h + gap

    _panel(draw, [pad, cy, W - pad, cy + tasks_half], LLM_PANEL, LLM_BORDER)
    _put(
        draw,
        pad + 20,
        cy + 8,
        "Call chain tasks (focus node and descendants)",
        _font("ui_bold", 18),
        LLM_TEXT,
    )
    rows_y = cy + 36
    max_dur = max((task.dur_ms for task, _ in task_rows), default=0.0)
    role_font = _font("mono", 15)
    tok_font = _font("mono_bold", 20)
    name_font = _font("ui", 18)
    dur_font = _font("mono_bold", 17)
    mono16 = _font("mono", 16)
    for index, (task, depth) in enumerate(task_rows):
        row_y = rows_y + index * row_h
        if index % 2 == 1:
            draw.rectangle([pad + 8, row_y, W - pad - 8, row_y + row_h - 2], fill=LLM_PANEL_ALT)
        indent = (depth - (len(path) - 1)) * 30
        if indent > 0:
            indent = min(indent, 120)
        rx = pad + 20 + indent
        color = _llm_cat(task.category)
        draw.rounded_rectangle([rx, row_y + 8, rx + 12, row_y + 20], radius=2, fill=color)
        if depth > len(path) - 1:
            guide_x = pad + 20 + (depth - (len(path) - 1)) * 30 - 12
            draw.line([(guide_x, row_y + 2), (guide_x, row_y + 36)], fill=(170, 176, 186), width=2)
        _put_centered_y(draw, rx + 20, row_y, 30, "task", role_font, LLM_MUTED)
        _put_centered_y(draw, rx + 70, row_y, 30, task.token, tok_font, LLM_TEXT)
        nf = _fit_font("ui", f'"{task.name}"', 360, 18, 13)
        _put_centered_y(draw, rx + 138, row_y, 30, f'"{task.name}"', nf, LLM_TEXT)
        _put_centered_y(
            draw, rx + 520, row_y, 30, f"dur={fmt_num(task.dur_ms)}ms", dur_font, LLM_TEXT
        )
        _put_centered_y(
            draw, rx + 670, row_y, 30, f"start={fmt_num(task.start_ms)}ms", mono16, LLM_TEXT
        )
        _put_centered_y(
            draw, rx + 830, row_y, 30, f"category={task.category}", mono16, LLM_TEXT
        )
        sfont = _fit_font("mono", f"source={task.source}", W - pad - 24 - (rx + 1030), 16, 12)
        _put_centered_y(
            draw, rx + 1030, row_y, 30, f"source={task.source}", sfont, LLM_TEXT
        )
        bar_y0 = row_y + 36
        bar_x0 = rx
        bar_x1 = W - pad - 24
        bar_w = bar_x1 - bar_x0
        draw.rounded_rectangle([bar_x0, bar_y0, bar_x1, bar_y0 + 8], radius=3, fill=(228, 232, 238))
        if max_dur > 0 and task.dur_ms > 0:
            bw = max(6.0, bar_w * task.dur_ms / max_dur)
            draw.rounded_rectangle([bar_x0, bar_y0, bar_x0 + bw, bar_y0 + 8], radius=3, fill=color)
        if index < len(task_rows) - 1:
            draw.line([(pad + 10, row_y + row_h - 2), (W - pad - 10, row_y + row_h - 2)], fill=LLM_BORDER, width=1)

    return Rendered(text=None, image=img, facts_shown={fact.id for fact in facts})


def render_overview(rec: Recording, arm: str) -> Rendered:
    if arm == "T":
        return render_text_overview(rec)
    if arm == "I_H":
        text = render_text_overview(rec)
        image = render_human_overview(rec)
        return Rendered(
            text=text.text,
            image=image.image,
            facts_shown=set(text.facts_shown),
        )
    if arm == "I_L":
        text = render_text_overview(rec)
        image = render_llm_overview(rec)
        return Rendered(
            text=text.text,
            image=image.image,
            facts_shown=set(text.facts_shown),
        )
    raise ValueError(f"unknown arm: {arm}")


def render_detail(rec: Recording, token: str, arm: str) -> Rendered:
    if arm == "T":
        return render_text_detail(rec, token)
    if arm == "I_H":
        text = render_text_detail(rec, token)
        image = render_human_detail(rec, token)
        return Rendered(
            text=text.text,
            image=image.image,
            facts_shown=set(text.facts_shown),
        )
    if arm == "I_L":
        text = render_text_detail(rec, token)
        image = render_llm_detail(rec, token)
        return Rendered(
            text=text.text,
            image=image.image,
            facts_shown=set(text.facts_shown),
        )
    raise ValueError(f"unknown arm: {arm}")
