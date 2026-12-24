from __future__ import annotations

import pytest

from perfvision.facts import detail_facts, overview_facts
from perfvision.ledger import expected_ids
from perfvision.model import build_bilibili_like
from perfvision.render import (
    Rendered,
    render_detail,
    render_human_detail,
    render_human_overview,
    render_llm_detail,
    render_llm_overview,
    render_overview,
    render_text_detail,
    render_text_overview,
)

REPRESENTATIVE_DETAIL_TOKENS = ("t21", "t25", "t10", "t1", "t23", "t13")


def _varied_colors(img, size=(48, 48)):
    small = img.convert("RGB").resize(size)
    return small.getcolors(maxcolors=size[0] * size[1])


def _assert_image_ok(img):
    assert img is not None
    assert img.width > 0 and img.height > 0
    colors = _varied_colors(img)
    assert colors is not None
    assert len(colors) >= 12
    extrema = img.convert("RGB").getextrema()
    assert any(hi - lo > 40 for lo, hi in extrema)


def test_text_overview_covers_all_facts():
    rec = build_bilibili_like()
    rendered = render_text_overview(rec)
    assert isinstance(rendered, Rendered)
    assert rendered.image is None
    assert rendered.text
    assert rendered.facts_shown == expected_ids(rec, "overview")
    for fact in overview_facts(rec):
        assert fact.text in rendered.text
        assert f"[F:{fact.id}]" in rendered.text
    for needle in (
        "recording title=Bilibili-like home (synthetic)",
        "lcp=2480ms element=e1",
        "summary script=2372ms",
        'task t21 "Evaluate Script (hdslb bundle)"',
        "group.0 source=unattributed main_ms=1832.1 size_kb=284",
        "resource n2 https://s1.hdslb.com/static/bundle.js",
        "shift l1 at=2150ms",
        'insight i1 "Legacy JavaScript" savings=38.5kB',
    ):
        assert needle in rendered.text


def test_text_overview_has_one_entry_per_fact():
    rec = build_bilibili_like()
    rendered = render_text_overview(rec)
    assert rendered.text is not None
    fact_lines = [line for line in rendered.text.splitlines() if line.startswith("[F:")]
    assert len(fact_lines) == len(overview_facts(rec)) == 45


@pytest.mark.parametrize("token", REPRESENTATIVE_DETAIL_TOKENS)
def test_text_detail_covers_all_facts(token):
    rec = build_bilibili_like()
    rendered = render_text_detail(rec, token)
    assert rendered.image is None
    assert rendered.text
    facts = detail_facts(rec, token)
    assert rendered.facts_shown == expected_ids(rec, f"detail:{token}")
    for fact in facts:
        assert fact.text in rendered.text
        assert f"[F:{fact.id}]" in rendered.text


def test_image_only_overviews_cover_all_facts():
    rec = build_bilibili_like()
    expected = expected_ids(rec, "overview")
    for fn in (render_human_overview, render_llm_overview):
        rendered = fn(rec)
        assert rendered.text is None
        assert rendered.facts_shown == expected
        _assert_image_ok(rendered.image)
        first_bytes = rendered.image.tobytes()
        second = fn(rec)
        assert second.image.tobytes() == first_bytes


def test_human_overview_style_and_size():
    rec = build_bilibili_like()
    rendered = render_human_overview(rec)
    img = rendered.image
    assert img.width >= 1600
    assert img.height >= 1080
    corner = img.convert("RGB").getpixel((0, 0))
    assert sum(corner) < 200


def test_llm_overview_style_and_contrast():
    rec = build_bilibili_like()
    rendered = render_llm_overview(rec)
    img = rendered.image
    assert img.width >= 1500
    assert img.height >= 900
    corner = img.convert("RGB").getpixel((0, 0))
    assert sum(corner) > 650
    extrema = img.convert("RGB").getextrema()
    assert all(lo < 80 for lo, _ in extrema)
    assert any(hi > 200 for _, hi in extrema)


def test_overview_arms():
    rec = build_bilibili_like()
    expected = expected_ids(rec, "overview")
    images = {}
    for arm in ("T", "I_H", "I_L"):
        rendered = render_overview(rec, arm)
        assert rendered.facts_shown == expected
        assert rendered.text and "task t21" in rendered.text
        if arm == "T":
            assert rendered.image is None
        else:
            assert rendered.image is not None
            _assert_image_ok(rendered.image)
            images[arm] = rendered.image.tobytes()
    assert images["I_H"] != images["I_L"]


def test_unknown_overview_arm_raises():
    rec = build_bilibili_like()
    with pytest.raises(ValueError):
        render_overview(rec, "I_X")


@pytest.mark.parametrize("token", REPRESENTATIVE_DETAIL_TOKENS)
def test_detail_image_only_renderers(token):
    rec = build_bilibili_like()
    expected = expected_ids(rec, f"detail:{token}")
    for fn in (render_human_detail, render_llm_detail):
        rendered = fn(rec, token)
        assert rendered.text is None
        assert rendered.facts_shown == expected
        _assert_image_ok(rendered.image)
        assert rendered.image.width >= 1200
        assert rendered.image.height >= 300
        assert fn(rec, token).image.tobytes() == rendered.image.tobytes()


def test_leaf_detail_facts_are_path_and_leaf_only():
    rec = build_bilibili_like()
    t23 = render_human_detail(rec, "t23")
    assert t23.facts_shown == {"path.t21", "task.t23"}
    t13 = render_llm_detail(rec, "t13")
    assert t13.facts_shown == {"task.t13"}


@pytest.mark.parametrize("token", ("t21", "t23"))
def test_detail_arms(token):
    rec = build_bilibili_like()
    expected = expected_ids(rec, f"detail:{token}")
    facts = detail_facts(rec, token)
    images = {}
    for arm in ("T", "I_H", "I_L"):
        rendered = render_detail(rec, token, arm)
        assert rendered.facts_shown == expected
        assert rendered.text
        for fact in facts:
            assert fact.text in rendered.text
        if arm == "T":
            assert rendered.image is None
        else:
            _assert_image_ok(rendered.image)
            images[arm] = rendered.image.tobytes()
    assert images["I_H"] != images["I_L"]


def test_human_and_llm_detail_styles_differ():
    rec = build_bilibili_like()
    human = render_human_detail(rec, "t21").image
    llm = render_llm_detail(rec, "t21").image
    assert sum(human.convert("RGB").getpixel((0, 0))) < 200
    assert sum(llm.convert("RGB").getpixel((0, 0))) > 650
    assert human.tobytes() != llm.tobytes()


def test_all_task_tokens_render_both_detail_styles():
    rec = build_bilibili_like()
    tokens = [task.token for task in rec.walk_tasks()]
    assert len(tokens) == 30
    for token in tokens:
        expected = expected_ids(rec, f"detail:{token}")
        for fn in (render_human_detail, render_llm_detail):
            rendered = fn(rec, token)
            assert rendered.text is None
            assert rendered.facts_shown == expected
            assert rendered.image is not None
            assert rendered.image.width > 0 and rendered.image.height > 0


def test_invalid_detail_inputs_raise():
    rec = build_bilibili_like()
    with pytest.raises(KeyError):
        render_text_detail(rec, "nope")
    with pytest.raises(KeyError):
        render_human_detail(rec, "nope")
    with pytest.raises(ValueError):
        render_detail(rec, "t21", "I_X")
