import pytest

from perfvision.facts import detail_facts, overview_facts
from perfvision.ledger import check_scope, expected_ids
from perfvision.model import build_bilibili_like
from perfvision.questions import build_questions


def test_fixture_totals_are_internally_consistent():
    rec = build_bilibili_like()
    assert rec.summary_by_category() == {
        "script": 2372.0,
        "system": 742.0,
        "render": 166.0,
        "load": 40.0,
        "paint": 36.0,
        "message": 0.0,
    }
    groups = {group.source: group for group in rec.summary_by_source()}
    assert groups["unattributed"].main_ms == 1832.1
    assert groups["hdslb.com"].main_ms == 670.8
    assert groups["hdslb.com"].size_kb == 2016.0
    assert rec.extension_total_ms() == 853.1
    assert round(sum(t.dur_ms for t in rec.tasks), 1) == 3356.0
    for task in rec.walk_tasks():
        if task.children:
            assert round(sum(child.dur_ms for child in task.children), 1) == round(
                task.dur_ms, 1
            )


def test_top_level_tokens_are_unique_and_children_are_preorder():
    rec = build_bilibili_like()
    tokens = [task.token for task in rec.walk_tasks()]
    assert len(tokens) == len(set(tokens)) == 30
    assert len(rec.tasks) == 15
    t21 = rec.find_task("t21")
    assert [child.token for child in t21.children] == ["t22", "t23", "t24"]
    assert [task.token for task in rec.task_path("t23")] == ["t21", "t23"]
    assert rec.task_path("missing") == []


def test_recording_json_roundtrip(tmp_path):
    rec = build_bilibili_like()
    path = tmp_path / "trace.json"
    rec.save(path)
    loaded = type(rec).load(path)
    assert loaded.to_dict() == rec.to_dict()


def test_overview_facts_cover_all_sections_once():
    rec = build_bilibili_like()
    facts = overview_facts(rec)
    ids = [fact.id for fact in facts]
    assert len(ids) == len(set(ids)) == 45
    assert "meta.lcp" in ids
    assert "summary.script" in ids
    assert "task.t21" in ids
    assert "group.0" in ids
    assert "resource.n2" in ids
    assert "shift.l1" in ids
    assert "insight.i1" in ids
    assert any("lcp=2480ms element=e1" in f.text for f in facts if f.id == "meta.lcp")
    assert any("source=unattributed main_ms=1832.1 size_kb=284" in f.text for f in facts)


def test_detail_facts_include_path_and_whole_subtree():
    rec = build_bilibili_like()
    facts = detail_facts(rec, "t21")
    ids = {fact.id for fact in facts}
    assert ids == {"task.t21", "task.t22", "task.t23", "task.t24"}
    leaf_facts = detail_facts(rec, "t23")
    assert {fact.id for fact in leaf_facts} == {"path.t21", "task.t23"}
    assert any('path t21 "Evaluate Script (hdslb bundle)"' in f.text for f in leaf_facts)
    with pytest.raises(KeyError):
        detail_facts(rec, "nope")


def test_ledger_check_detects_missing_and_extra():
    rec = build_bilibili_like()
    expected = expected_ids(rec, "overview")
    ok = check_scope(rec, "overview", set(expected))
    assert ok.ok and not ok.missing and not ok.extra
    bad = check_scope(rec, "overview", set(list(expected)[1:]) | {"bogus"})
    assert not bad.ok
    assert "bogus" in bad.extra
    assert len(bad.missing) == 1


def test_questions_ground_truth():
    rec = build_bilibili_like()
    questions = {q.id: q for q in build_questions(rec)}
    assert len(questions) == 14
    assert questions["q01"].expected == "t21"
    assert questions["q02"].expected == 670.8
    assert questions["q03"].expected == 2372.0
    assert questions["q04"].expected == 853.1
    assert questions["q05"].expected == "unattributed"
    assert questions["q06"].expected == "n2"
    assert questions["q07"].expected == 0.12
    assert questions["q08"].expected == 2480.0
    assert questions["q09"].expected == 38.5
    assert questions["q10"].expected == "e1"
    assert questions["q11"].expected == "t23"
    assert questions["q11"].detail_ref == "t21"
    assert questions["q12"].expected == ["t27", "t26"]
    assert questions["q13"].expected == "t12"
    assert questions["q14"].expected == 1896.0
