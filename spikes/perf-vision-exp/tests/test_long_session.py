from perfvision.facts import detail_facts, overview_facts, token_index_text
from perfvision.ledger import check_scope, expected_ids
from perfvision.model import build_long_session
from perfvision.questions import build_hard_questions, build_temporal_questions


def test_long_session_structure_and_totals():
    rec = build_long_session()
    assert rec.id == "long_session"
    assert len(rec.tasks) == 45
    assert len(list(rec.walk_tasks())) == 89
    assert len(rec.resources) == 8
    assert len(rec.shifts) == 4
    assert len(rec.insights) == 5
    assert rec.cls == 0.21
    for task in rec.walk_tasks():
        if task.children:
            assert round(sum(child.dur_ms for child in task.children), 1) == round(
                task.dur_ms, 1
            )
    summary = rec.summary_by_category()
    assert summary["script"] == 6720.0
    assert summary["system"] == 1600.0
    assert summary["render"] == 820.0
    assert summary["load"] == 105.0
    assert summary["paint"] == 228.0
    assert rec.extension_total_ms() == 1660.0
    groups = {group.source: group for group in rec.summary_by_source()}
    assert groups["hdslb.com"].main_ms == 2010.0
    assert groups["hdslb.com"].size_kb == 3288.0
    assert groups["extension: Jiffy Reader"].main_ms == 840.0
    assert rec.range_ms >= rec.load_ms > rec.lcp_ms > rec.fcp_ms > 0


def test_long_session_facts_and_ledger():
    rec = build_long_session()
    facts = overview_facts(rec)
    assert len(facts) == 83
    ids = {fact.id for fact in facts}
    assert len(ids) == len(facts)
    assert check_scope(rec, "overview", ids).ok
    detail = detail_facts(rec, "t60")
    assert {fact.id for fact in detail} == {
        "task.t60", "task.t61", "task.t62", "task.t63", "task.t64"
    }
    assert {f.id for f in detail_facts(rec, "t21")} == {
        "task.t21", "task.t22", "task.t23", "task.t24", "task.t25"
    }


def test_hard_questions_ground_truth():
    rec = build_long_session()
    questions = {q.id: q for q in build_hard_questions(rec)}
    assert len(questions) == 8
    assert questions["h01"].expected == ["t60", "t65", "t21"]
    assert questions["h02"].expected == 720.0
    assert questions["h03"].expected == 1800.0
    assert questions["h04"].expected == 1660.0
    assert questions["h05"].expected == 240.0
    assert questions["h06"].expected == 12
    assert questions["h07"].expected == "t23"
    assert questions["h07"].detail_ref == "t21"
    assert questions["h08"].expected == ["t62", "t61", "t63", "t64"]
    assert questions["h08"].detail_ref == "t60"


def test_token_index_lists_tokens_without_fact_values():
    rec = build_long_session()
    index = token_index_text(rec)
    assert "t60" in index and "t21" in index and "n8" in index and "i5" in index
    assert "ms" not in index.lower()
    assert "=" not in index
    assert "hdslb" not in index.lower()


def test_temporal_questions_ground_truth():
    rec = build_long_session()
    questions = {q.id: q for q in build_temporal_questions(rec)}
    assert len(questions) == 5
    assert questions["r01"].expected == 240.0
    assert questions["r02"].expected == 210.0
    assert questions["r03"].expected == 3950.0
    assert questions["r04"].expected == 4
    assert questions["r05"].expected == 2710.0
