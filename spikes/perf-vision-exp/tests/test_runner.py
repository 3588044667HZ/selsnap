import json
from pathlib import Path

import pytest

from perfvision import provider as provider_module
from perfvision.provider import (
    BaseProvider,
    MockProvider,
    OpenAICompatibleProvider,
    ProviderError,
)
from perfvision.questions import Question
from perfvision.runner import generate, run_eval
from perfvision.scoring import parse_answer_line, score


def test_score_number_tolerance_and_units():
    question = Question("n1", "prompt", "number", 670.8, tolerance=0.15)
    ok, parsed = score(question, "ANSWER: 670.9 ms")
    assert ok and parsed == pytest.approx(670.9)
    ok, parsed = score(question, "ANSWER: **670.8**")
    assert ok and parsed == pytest.approx(670.8)
    ok, parsed = score(question, "ANSWER: `670.8` ms")
    assert ok and parsed == pytest.approx(670.8)
    ok, _ = score(question, "ANSWER: 680")
    assert not ok
    ok, parsed = score(
        Question("n2", "prompt", "number", 1896.0, tolerance=0.6),
        "ANSWER: 1,896.0 kB",
    )
    assert ok and parsed == pytest.approx(1896.0)
    ok, parsed = score(
        Question("n3", "prompt", "number", 0.12, tolerance=0.005),
        "ANSWER: 0.12",
    )
    assert ok and parsed == pytest.approx(0.12)
    ok, parsed = score(question, "ANSWER: 没有数字")
    assert not ok and parsed is None


def test_score_token_with_brackets_quotes_and_case():
    question = Question("t1", "prompt", "token", "t21")
    for raw in (
        "ANSWER: t21",
        "ANSWER: [t21]",
        "ANSWER: **`T21`**",
        "ANSWER: （t21）",
        "ANSWER:\n[t21]",
    ):
        ok, parsed = score(question, raw)
        assert ok, raw
        assert parsed == "t21"
    ok, parsed = score(question, "ANSWER: t22")
    assert not ok and parsed == "t22"
    ok, parsed = score(question, "ANSWER: 没有 token")
    assert not ok and parsed is None


def test_score_token_list_order_and_formats():
    question = Question("t2", "prompt", "tokens", ["t27", "t26"])
    ok, parsed = score(question, "ANSWER: t27, t26")
    assert ok and parsed == ["t27", "t26"]
    ok, parsed = score(question, "ANSWER: [T27] [t26]")
    assert ok and parsed == ["t27", "t26"]
    ok, parsed = score(question, "ANSWER: **t27**、**t26**")
    assert ok and parsed == ["t27", "t26"]
    ok, parsed = score(question, "ANSWER: t26, t27")
    assert not ok and parsed == ["t26", "t27"]
    ok, parsed = score(question, "ANSWER: none")
    assert not ok and parsed is None


def test_score_text_alias_and_containment():
    question = Question(
        "x1",
        "prompt",
        "text",
        "unattributed",
        aliases=("未属性化", "未归因"),
    )
    for raw in (
        "ANSWER: unattributed",
        "ANSWER: **未属性化**",
        "ANSWER: 该分组是 Unattributed。",
        "ANSWER: `unattributed`",
    ):
        ok, _ = score(question, raw)
        assert ok, raw
    ok, parsed = score(question, "ANSWER: hdslb.com")
    assert not ok and parsed is not None


def test_parse_answer_line_variants_and_fallback():
    assert parse_answer_line("说明\nANSWER: **t23**") == "t23"
    assert parse_answer_line("ANSWER: t21\nANSWER: `t23`") == "t23"
    assert parse_answer_line("ANSWER:\n[t23]\n更多解释") == "[t23]"
    assert parse_answer_line("ANSWER：t12") == "t12"
    assert parse_answer_line("第一行\n\n 第二行 t12 \n\n") == "第二行 t12"
    assert parse_answer_line("") == ""


def test_score_falls_back_to_last_line_without_answer_marker():
    question = Question("t3", "prompt", "token", "t23")
    ok, parsed = score(question, "分析过程……\n最终结论是 [t23]")
    assert ok and parsed == "t23"
    ok, parsed = score(question, "分析过程……\n最终结论是 t22")
    assert not ok and parsed == "t22"


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    out = tmp_path_factory.mktemp("perfvision_out")
    summary = generate(out)
    return out, summary


def test_generate_assets_and_ledger(generated):
    out, summary = generated
    assert summary["ok"] is True
    assert summary["ledger"]["ok"] is True
    for name in (
        "trace.json",
        "questions.json",
        "overview_ih.png",
        "overview_il.png",
        "ledger_report.json",
    ):
        path = out / name
        assert path.exists(), name
        assert path.stat().st_size > 0, name
    assert (out / "overview_ih.png").read_bytes().startswith(b"\x89PNG")
    assert (out / "overview_il.png").read_bytes().startswith(b"\x89PNG")
    report = json.loads((out / "ledger_report.json").read_text(encoding="utf-8"))
    assert report["ok"] is True
    assert report["issues"] == []
    assert report["counts"]["overview_arms"] == 3
    assert report["counts"]["overview_images"] == 2
    assert report["counts"]["text_details"] == 30
    assert report["counts"]["image_details"] == 60


def test_mock_provider_end_to_end(generated):
    out, _ = generated
    result = run_eval(
        out,
        provider=MockProvider(),
        repeats=2,
        question_ids=["q01", "q11", "q12"],
        run_id="mock-e2e",
    )
    assert result["ok"] is True
    results_path = Path(result["results_path"])
    assert results_path.exists()
    records = [
        json.loads(line)
        for line in results_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(records) == 3 * 3 * 2
    assert all(record["correct"] is True for record in records)
    assert all(record["error"] is None for record in records)
    required_fields = {
        "run_id",
        "provider",
        "model",
        "arm",
        "repeat",
        "question_id",
        "answer_type",
        "requires_detail",
        "detail_ref",
        "answer_raw",
        "parsed",
        "correct",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "latency_ms",
        "turns",
        "detail_calls",
        "error",
    }
    for record in records:
        assert required_fields <= set(record)
        assert record["provider"] == "mock"
        assert record["run_id"] == "mock-e2e"
        if record["question_id"] in ("q11", "q12"):
            assert record["detail_calls"] >= 1
            assert record["requires_detail"] is True
        else:
            assert record["detail_calls"] == 0
            assert record["turns"] == 1
    assert {record["arm"] for record in records} == {"T", "I_H", "I_L"}
    assert {record["repeat"] for record in records} == {1, 2}

    summary_path = Path(result["summary_path"])
    summary_md_path = Path(result["summary_md_path"])
    assert summary_path.exists()
    assert summary_md_path.exists()
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    for arm in ("T", "I_H", "I_L"):
        stats = summary["overall"][arm]
        assert stats["n"] == 6
        assert stats["accuracy"] == 1.0
        assert stats["correct"] == 6
        assert stats["errors"] == 0
        assert stats["mean_turns"] > 1
    assert set(summary["per_question"]) == {"q01", "q11", "q12"}
    for question_id in ("q01", "q11", "q12"):
        for arm in ("T", "I_H", "I_L"):
            assert summary["per_question"][question_id][arm]["accuracy"] == 1.0
    assert summary["paired"]["I_H-T"]["pairs"] == 6
    assert summary["paired"]["I_H-T"]["accuracy_delta"] == 0.0
    assert summary["paired"]["I_L-T"]["pairs"] == 6
    assert summary["paired"]["I_L-I_H"]["pairs"] == 6
    assert summary["paired"]["I_L-I_H"]["accuracy_delta"] == 0.0


def test_run_eval_records_provider_error(generated):
    out, _ = generated

    class BrokenProvider(BaseProvider):
        name = "broken"

        def complete(self, messages, question=None):
            raise ProviderError("模拟调用失败")

    result = run_eval(
        out,
        provider=BrokenProvider(),
        model="broken-model",
        arms=("T",),
        repeats=1,
        question_ids=["q01"],
        run_id="broken-run",
    )
    records = [
        json.loads(line)
        for line in Path(result["results_path"])
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert len(records) == 1
    record = records[0]
    assert record["correct"] is False
    assert record["parsed"] is None
    assert record["error"] is not None
    assert "模拟调用失败" in record["error"]
    assert record["turns"] == 0
    assert result["summary"]["overall"]["T"]["accuracy"] == 0.0


def test_openai_provider_missing_api_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("PERFEXP_API_KEY", raising=False)
    with pytest.raises(ProviderError) as excinfo:
        OpenAICompatibleProvider(model="gpt-test")
    assert "API key" in str(excinfo.value)

    monkeypatch.setenv("PERFEXP_API_KEY", "test-key")
    monkeypatch.setenv("PERFEXP_BASE_URL", "https://example.invalid/v1/")
    provider = OpenAICompatibleProvider(model="gpt-test")
    assert provider.base_url == "https://example.invalid/v1"


def test_openai_provider_payload_contains_image_data_url(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": "ANSWER: t21"}
                            ]
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "total_tokens": 12,
                },
            }

    def fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        captured["headers"] = headers
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(provider_module.requests, "post", fake_post)
    provider = OpenAICompatibleProvider(
        model="vision-test",
        base_url="https://example.invalid/v1/",
        api_key="secret-key",
        temperature=0.0,
        max_tokens=128,
    )
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "请查看"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,AAAA"},
                },
            ],
        }
    ]
    result = provider.complete(messages)
    assert captured["url"] == "https://example.invalid/v1/chat/completions"
    assert captured["json"]["model"] == "vision-test"
    assert captured["json"]["max_tokens"] == 128
    assert captured["headers"]["Authorization"] == "Bearer secret-key"
    content = captured["json"]["messages"][0]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert result.text == "ANSWER: t21"
    assert result.usage.prompt_tokens == 10
    assert result.usage.completion_tokens == 2
    assert result.usage.total_tokens == 12
    assert result.latency_ms >= 0


def test_openai_provider_http_error_message(monkeypatch):
    class FakeErrorResponse:
        status_code = 401
        text = ""

        def json(self):
            return {"error": {"message": "invalid api key"}}

    monkeypatch.setattr(
        provider_module.requests, "post", lambda *a, **k: FakeErrorResponse()
    )
    provider = OpenAICompatibleProvider(
        model="vision-test", base_url="https://example.invalid/v1", api_key="bad"
    )
    with pytest.raises(ProviderError) as excinfo:
        provider.complete([{"role": "user", "content": "hi"}])
    message = str(excinfo.value)
    assert "HTTP 401" in message
    assert "invalid api key" in message
