from __future__ import annotations

import argparse
import base64
import io
import json
import random
import re
import sys
import time
from pathlib import Path
from typing import Any

from .facts import overview_facts
from .ledger import check_scope, expected_ids
from .model import Recording, build_bilibili_like
from .provider import (
    BaseProvider,
    MockProvider,
    OpenAICompatibleProvider,
    ProviderError,
)
from .questions import Question, build_questions
from .scoring import score

ARMS = ("T", "I_H", "I_L")
_CALL_RE = re.compile(
    r"CALL\s+detail\b\s*[:：]?\s*\[?([A-Za-z0-9_.-]+)\]?", re.IGNORECASE
)


def _render():
    try:
        from . import render
    except ImportError as exc:
        raise RuntimeError(
            "缺少渲染模块 perfvision.render，无法生成或运行评测。"
        ) from exc
    return render


def _image_to_data_url(image: Any) -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _user_content(text: str, image_url: str | None = None) -> Any:
    if image_url is None:
        return text
    return [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": image_url}},
    ]


def _system_prompt(max_detail_calls: int) -> str:
    return (
        "你是一名浏览器性能分析助手。你只能依据用户提供的材料（文本和图片）作答，"
        "不得使用材料之外的知识或猜测。\n"
        f"如果需要查看某个任务的调用子树细节，请单独输出一行：CALL detail <task_token>"
        f"（例如 CALL detail t21）。最多可以下钻 {max_detail_calls} 次。\n"
        "如果不需要下钻或已经获得足够信息，请直接给出最终答案。\n"
        "最终答案必须单独输出一行，格式严格为：ANSWER: <答案>\n"
        "答案格式要求：\n"
        "- 数值题：只回答数字（例如 670.8 或 2372），不要带单位或解释。\n"
        "- token 题：只回答一个 token（例如 t21）。\n"
        "- token 列表题：按顺序回答 token，用英文逗号分隔（例如 t27, t26）。\n"
        "- 文本题：只回答名称或文本本身。\n"
        "在最终输出 ANSWER 行之前，不要在同一行附加其他内容。"
    )


def generate(out_dir: str | Path) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rec = build_bilibili_like()
    rec.save(out / "trace.json")
    questions = build_questions(rec)
    (out / "questions.json").write_text(
        json.dumps([item.to_dict() for item in questions], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    render = _render()
    for style, filename in (("human", "overview_ih.png"), ("llm", "overview_il.png")):
        rendered = (
            render.render_human_overview(rec)
            if style == "human"
            else render.render_llm_overview(rec)
        )
        if rendered.image is None:
            raise RuntimeError(f"render_{style}_overview 未返回总览图像")
        rendered.image.save(out / filename, format="PNG")
    ledger_result = validate_ledger(rec, out)
    if not ledger_result.get("ok"):
        issues = ledger_result.get("issues") or []
        raise RuntimeError(
            f"信息账本校验失败（{len(issues)} 个问题），详见 {out / 'ledger_report.json'}"
        )
    return {
        "ok": True,
        "out_dir": str(out),
        "files": [
            "trace.json",
            "questions.json",
            "overview_ih.png",
            "overview_il.png",
            "ledger_report.json",
        ],
        "questions": len(questions),
        "task_tokens": len(list(rec.walk_tasks())),
        "overview_facts": len(overview_facts(rec)),
        "ledger": ledger_result,
    }


def validate_ledger(
    rec: Recording, out_dir: str | Path | None = None
) -> dict[str, Any]:
    render = _render()
    issues: list[dict[str, Any]] = []
    counts = {
        "overview_arms": 0,
        "overview_images": 0,
        "text_details": 0,
        "image_details": 0,
    }

    def run_check(
        category: str,
        check_name: str,
        scope: str,
        render_fn,
        *,
        require_text: bool = False,
        require_image: bool = False,
        image_only: bool = False,
    ) -> None:
        counts[category] += 1
        try:
            rendered = render_fn()
        except Exception as exc:
            issues.append(
                {
                    "check": check_name,
                    "scope": scope,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            return
        facts_shown = set(getattr(rendered, "facts_shown", None) or ())
        check = check_scope(rec, scope, facts_shown)
        if not check.ok:
            issues.append(
                {
                    "check": check_name,
                    "scope": scope,
                    "missing": list(check.missing),
                    "extra": list(check.extra),
                }
            )
        if require_image and getattr(rendered, "image", None) is None:
            issues.append(
                {"check": check_name, "scope": scope, "error": "缺少 image"}
            )
        if require_text and not getattr(rendered, "text", None):
            issues.append(
                {"check": check_name, "scope": scope, "error": "缺少 text"}
            )
        if image_only:
            if getattr(rendered, "text", None) is not None:
                issues.append(
                    {
                        "check": check_name,
                        "scope": scope,
                        "error": "image-only 渲染不应返回 text",
                    }
                )

    for arm in ARMS:
        run_check(
            "overview_arms",
            f"overview_arm:{arm}",
            "overview",
            lambda arm=arm: render.render_overview(rec, arm),
            require_text=arm == "T",
            require_image=arm != "T",
        )

    run_check(
        "overview_images",
        "overview_image:human",
        "overview",
        lambda: render.render_human_overview(rec),
        require_image=True,
        image_only=True,
    )
    run_check(
        "overview_images",
        "overview_image:llm",
        "overview",
        lambda: render.render_llm_overview(rec),
        require_image=True,
        image_only=True,
    )

    tasks = list(rec.walk_tasks())
    for task in tasks:
        scope = f"detail:{task.token}"
        run_check(
            "text_details",
            f"text_detail:{task.token}",
            scope,
            lambda token=task.token: render.render_text_detail(rec, token),
            require_text=True,
        )
    for task in tasks:
        scope = f"detail:{task.token}"
        run_check(
            "image_details",
            f"human_detail:{task.token}",
            scope,
            lambda token=task.token: render.render_human_detail(rec, token),
            require_image=True,
            image_only=True,
        )
        run_check(
            "image_details",
            f"llm_detail:{task.token}",
            scope,
            lambda token=task.token: render.render_llm_detail(rec, token),
            require_image=True,
            image_only=True,
        )

    report: dict[str, Any] = {
        "ok": not issues,
        "issues": issues,
        "counts": counts,
        "expected": {
            "overview_facts": len(expected_ids(rec, "overview")),
            "task_tokens": len(tasks),
        },
    }
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        report_path = out / "ledger_report.json"
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        report["report_path"] = str(report_path)
    return report


def _load_questions(rec: Recording, out: Path) -> list[Question]:
    path = out / "questions.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return [Question.from_dict(item) for item in data]
        except Exception:
            pass
    return build_questions(rec)


def _run_trial(
    question: Question,
    arm: str,
    repeat: int,
    *,
    provider: BaseProvider,
    model: str,
    run_id: str,
    system_prompt: str,
    overview: dict[str, Any],
    max_detail_calls: int,
    task_tokens: dict[str, str],
    get_detail,
) -> dict[str, Any]:
    initial_text = overview["text"] + "\n\nQuestion: " + question.prompt
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": _user_content(initial_text, overview["image_url"]),
        },
    ]
    turns = 0
    detail_calls = 0
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    latency_ms = 0.0
    answer_raw = ""
    parsed: Any = None
    correct = False
    error: str | None = None
    max_calls = max_detail_calls + 3
    over_limit_reminded = False

    while turns < max_calls:
        try:
            result = provider.complete(messages, question)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            break
        turns += 1
        text = result.text or ""
        answer_raw = text
        usage = result.usage
        prompt_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens += int(getattr(usage, "total_tokens", 0) or 0)
        latency_ms += float(getattr(result, "latency_ms", 0.0) or 0.0)

        match = _CALL_RE.search(text)
        if not match:
            break
        raw_token = match.group(1).strip("[]().,;:`'\"")
        canonical = task_tokens.get(raw_token.lower())
        if canonical is None:
            messages.append({"role": "assistant", "content": text})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"未知的 task token：{raw_token}。请使用给定材料中存在的 task token"
                        "（例如 t21），或直接输出 `ANSWER: <答案>`。"
                    ),
                }
            )
            continue
        if detail_calls >= max_detail_calls:
            if over_limit_reminded:
                break
            messages.append({"role": "assistant", "content": text})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"已达到 detail 调用上限（{max_detail_calls} 次），不能继续下钻。"
                        "请立即根据已有材料输出最终答案，格式：`ANSWER: <答案>`。"
                    ),
                }
            )
            over_limit_reminded = True
            continue
        try:
            detail = get_detail(arm, canonical)
        except Exception as exc:
            error = f"RenderError: {exc}"
            break
        messages.append({"role": "assistant", "content": text})
        detail_text = f"DETAIL_RESULT {canonical}\n" + detail["text"]
        messages.append(
            {
                "role": "user",
                "content": _user_content(detail_text, detail["image_url"]),
            }
        )
        detail_calls += 1
        continue

    if error is None:
        correct, parsed = score(question, answer_raw)
    else:
        correct, parsed = False, None

    return {
        "run_id": run_id,
        "provider": provider.name,
        "model": model,
        "arm": arm,
        "repeat": repeat,
        "question_id": question.id,
        "answer_type": question.answer_type,
        "requires_detail": bool(question.detail_ref),
        "detail_ref": question.detail_ref,
        "answer_raw": answer_raw,
        "parsed": parsed,
        "correct": bool(correct),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "latency_ms": round(latency_ms, 3),
        "turns": turns,
        "detail_calls": detail_calls,
        "error": error,
    }


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _build_summary(
    records: list[dict[str, Any]],
    arm_list: list[str],
    selected: list[Question],
    *,
    run_id: str,
    provider: BaseProvider,
    model: str,
    repeats: int,
    seed: int,
    temperature: float,
    max_detail_calls: int,
) -> dict[str, Any]:
    overall: dict[str, Any] = {}
    for arm in arm_list:
        subset = [item for item in records if item["arm"] == arm]
        n = len(subset)
        correct_n = sum(1 for item in subset if item["correct"])
        overall[arm] = {
            "n": n,
            "correct": correct_n,
            "accuracy": round(correct_n / n, 4) if n else 0.0,
            "mean_total_tokens": round(
                _mean([float(item["total_tokens"]) for item in subset]), 2
            ),
            "mean_prompt_tokens": round(
                _mean([float(item["prompt_tokens"]) for item in subset]), 2
            ),
            "mean_completion_tokens": round(
                _mean([float(item["completion_tokens"]) for item in subset]), 2
            ),
            "mean_latency_ms": round(
                _mean([float(item["latency_ms"]) for item in subset]), 2
            ),
            "mean_turns": round(_mean([float(item["turns"]) for item in subset]), 2),
            "mean_detail_calls": round(
                _mean([float(item["detail_calls"]) for item in subset]), 2
            ),
            "errors": sum(1 for item in subset if item["error"]),
        }

    per_question: dict[str, Any] = {}
    for question in selected:
        per_question[question.id] = {}
        for arm in arm_list:
            subset = [
                item
                for item in records
                if item["question_id"] == question.id and item["arm"] == arm
            ]
            n = len(subset)
            correct_n = sum(1 for item in subset if item["correct"])
            per_question[question.id][arm] = {
                "n": n,
                "correct": correct_n,
                "accuracy": round(correct_n / n, 4) if n else 0.0,
            }

    paired: dict[str, Any] = {}
    for arm_a, arm_b in (("I_H", "T"), ("I_L", "T"), ("I_L", "I_H")):
        index_a = {
            (item["repeat"], item["question_id"]): item
            for item in records
            if item["arm"] == arm_a
        }
        index_b = {
            (item["repeat"], item["question_id"]): item
            for item in records
            if item["arm"] == arm_b
        }
        keys = sorted(set(index_a) & set(index_b))
        n = len(keys)
        label = f"{arm_a}-{arm_b}"
        if not n:
            paired[label] = {
                "pairs": 0,
                "accuracy_delta": None,
                "total_tokens_delta": None,
                "latency_ms_delta": None,
            }
            continue
        acc_a = sum(1 for key in keys if index_a[key]["correct"]) / n
        acc_b = sum(1 for key in keys if index_b[key]["correct"]) / n
        tok_a = _mean([float(index_a[key]["total_tokens"]) for key in keys])
        tok_b = _mean([float(index_b[key]["total_tokens"]) for key in keys])
        lat_a = _mean([float(index_a[key]["latency_ms"]) for key in keys])
        lat_b = _mean([float(index_b[key]["latency_ms"]) for key in keys])
        paired[label] = {
            "pairs": n,
            "accuracy_delta": round(acc_a - acc_b, 4),
            "total_tokens_delta": round(tok_a - tok_b, 2),
            "latency_ms_delta": round(lat_a - lat_b, 2),
        }

    return {
        "run_id": run_id,
        "provider": provider.name,
        "model": model,
        "arms": arm_list,
        "repeats": repeats,
        "seed": seed,
        "temperature": temperature,
        "max_detail_calls": max_detail_calls,
        "question_ids": [item.id for item in selected],
        "n_trials": len(records),
        "error_count": sum(1 for item in records if item["error"]),
        "overall": overall,
        "per_question": per_question,
        "paired": paired,
    }


def _render_summary_markdown(summary: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# perf-vision 实验汇总：{summary['run_id']}",
        "",
        f"- provider: {summary['provider']}",
        f"- model: {summary['model']}",
        f"- arms: {', '.join(summary['arms'])}",
        f"- repeats: {summary['repeats']}",
        f"- seed: {summary['seed']}",
        f"- temperature: {summary['temperature']}",
        f"- max_detail_calls: {summary['max_detail_calls']}",
        f"- trials: {summary['n_trials']}",
        f"- errors: {summary['error_count']}",
        "",
        "## 各实验臂总体表现",
        "",
        "| arm | n | accuracy | mean total tokens | mean latency ms | mean turns | mean detail calls | errors |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in summary["arms"]:
        stats = summary["overall"][arm]
        lines.append(
            f"| {arm} | {stats['n']} | {stats['accuracy']:.2%} | "
            f"{stats['mean_total_tokens']:.2f} | {stats['mean_latency_ms']:.2f} | "
            f"{stats['mean_turns']:.2f} | {stats['mean_detail_calls']:.2f} | "
            f"{stats['errors']} |"
        )
    lines.extend(
        [
            "",
            "## 每题各实验臂准确率",
            "",
            "| question | " + " | ".join(summary["arms"]) + " |",
            "|---|" + "|".join(["---:"] * len(summary["arms"])) + "|",
        ]
    )
    for question_id, arm_stats in summary["per_question"].items():
        cells = []
        for arm in summary["arms"]:
            stats = arm_stats[arm]
            cells.append(f"{stats['accuracy']:.2%} ({stats['correct']}/{stats['n']})")
        lines.append(f"| {question_id} | " + " | ".join(cells) + " |")
    lines.extend(
        [
            "",
            "## 配对差值",
            "",
            "| pair | pairs | accuracy delta | total tokens delta | latency ms delta |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for label, stats in summary["paired"].items():
        if not stats["pairs"]:
            lines.append(f"| {label} | 0 | - | - | - |")
            continue
        lines.append(
            f"| {label} | {stats['pairs']} | {stats['accuracy_delta']:+.4f} | "
            f"{stats['total_tokens_delta']:+.2f} | {stats['latency_ms_delta']:+.2f} |"
        )
    lines.append("")
    return "\n".join(lines)


def run_eval(
    out_dir: str | Path,
    *,
    provider: BaseProvider,
    model: str = "mock",
    repeats: int = 1,
    arms: tuple[str, ...] = ARMS,
    question_ids: list[str] | None = None,
    max_detail_calls: int = 3,
    seed: int = 7,
    temperature: float = 0.0,
    run_id: str | None = None,
) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if repeats < 1:
        raise ValueError("repeats 必须 >= 1")
    if max_detail_calls < 0:
        raise ValueError("max_detail_calls 必须 >= 0")
    arm_list = list(dict.fromkeys(arms))
    if not arm_list:
        raise ValueError("arms 不能为空")
    unknown_arms = [arm for arm in arm_list if arm not in ARMS]
    if unknown_arms:
        raise ValueError(
            f"未知的实验臂：{', '.join(unknown_arms)}；允许：{', '.join(ARMS)}"
        )

    if not (out / "trace.json").exists():
        generate(out)
    rec = Recording.load(out / "trace.json")
    questions = _load_questions(rec, out)
    if question_ids is not None:
        qmap = {item.id: item for item in questions}
        unknown_ids = [qid for qid in question_ids if qid not in qmap]
        if unknown_ids:
            raise ValueError(f"未知的题目 ID：{', '.join(unknown_ids)}")
        selected = []
        seen_ids: set[str] = set()
        for qid in question_ids:
            if qid not in seen_ids:
                seen_ids.add(qid)
                selected.append(qmap[qid])
    else:
        selected = list(questions)

    if run_id is None:
        run_id = f"{provider.name}-{model}-{time.strftime('%Y%m%d-%H%M%S')}"
    run_id = re.sub(r"[^A-Za-z0-9._-]+", "_", str(run_id)) or "run"

    render = _render()
    overview_cache: dict[str, dict[str, Any]] = {}
    for arm in arm_list:
        rendered = render.render_overview(rec, arm)
        image_url = None
        if arm != "T":
            if rendered.image is None:
                raise RuntimeError(f"render_overview({arm!r}) 未返回图像")
            image_url = _image_to_data_url(rendered.image)
        overview_cache[arm] = {
            "text": rendered.text or "",
            "image_url": image_url,
        }

    task_tokens = {task.token.lower(): task.token for task in rec.walk_tasks()}
    detail_cache: dict[tuple[str, str], dict[str, Any]] = {}

    def get_detail(arm: str, token: str) -> dict[str, Any]:
        key = (arm, token)
        if key in detail_cache:
            return detail_cache[key]
        rendered = render.render_detail(rec, token, arm)
        text = rendered.text
        if text is None:
            fallback = render.render_text_detail(rec, token)
            text = fallback.text or ""
        image_url = None
        if arm != "T":
            if rendered.image is None:
                raise RuntimeError(
                    f"render_detail({token!r}, {arm!r}) 未返回图像"
                )
            image_url = _image_to_data_url(rendered.image)
        detail_cache[key] = {"text": text, "image_url": image_url}
        return detail_cache[key]

    system_prompt = _system_prompt(max_detail_calls)
    records: list[dict[str, Any]] = []
    for repeat in range(1, repeats + 1):
        for question in selected:
            rng = random.Random(f"{seed}:{repeat}:{question.id}")
            order = list(arm_list)
            rng.shuffle(order)
            for arm in order:
                records.append(
                    _run_trial(
                        question,
                        arm,
                        repeat,
                        provider=provider,
                        model=model,
                        run_id=run_id,
                        system_prompt=system_prompt,
                        overview=overview_cache[arm],
                        max_detail_calls=max_detail_calls,
                        task_tokens=task_tokens,
                        get_detail=get_detail,
                    )
                )

    results_dir = out / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    results_path = results_dir / f"{run_id}.jsonl"
    with results_path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    summary = _build_summary(
        records,
        arm_list,
        selected,
        run_id=run_id,
        provider=provider,
        model=model,
        repeats=repeats,
        seed=seed,
        temperature=temperature,
        max_detail_calls=max_detail_calls,
    )
    summary_path = results_dir / f"{run_id}.summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    summary_md_path = results_dir / f"{run_id}.summary.md"
    summary_md_path.write_text(
        _render_summary_markdown(summary), encoding="utf-8"
    )
    return {
        "ok": True,
        "run_id": run_id,
        "results_path": str(results_path),
        "summary_path": str(summary_path),
        "summary_md_path": str(summary_md_path),
        "summary": summary,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="perfvision.runner",
        description="perf-vision 实验运行器：生成资产、校验信息账本、运行文本 vs 图文评测。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate_parser = subparsers.add_parser(
        "generate", help="生成 trace.json、questions.json、总览图并校验信息账本"
    )
    generate_parser.add_argument("--out", default="out")

    validate_parser = subparsers.add_parser("validate", help="校验信息账本")
    validate_parser.add_argument("--out", default="out")

    run_parser = subparsers.add_parser("run", help="运行评测")
    run_parser.add_argument("--out", default="out")
    run_parser.add_argument("--provider", choices=["mock", "openai"], default="mock")
    run_parser.add_argument("--model", default=None)
    run_parser.add_argument("--repeats", type=int, default=1)
    run_parser.add_argument("--arms", default="T,I_H,I_L")
    run_parser.add_argument("--questions", default=None)
    run_parser.add_argument("--max-detail-calls", type=int, default=3)
    run_parser.add_argument("--temperature", type=float, default=0.0)
    run_parser.add_argument("--seed", type=int, default=7)
    run_parser.add_argument("--run-id", default=None)
    run_parser.add_argument("--base-url", default=None)
    run_parser.add_argument("--max-tokens", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    try:
        if args.command == "generate":
            result = generate(args.out)
            print(
                f"已生成到 {result['out_dir']}：trace.json、questions.json、"
                "overview_ih.png、overview_il.png、ledger_report.json"
            )
            print(
                f"题目数：{result['questions']}；任务节点：{result['task_tokens']}；"
                f"overview facts：{result['overview_facts']}"
            )
            print("信息账本校验：通过")
            return 0

        if args.command == "validate":
            out = Path(args.out)
            trace_path = out / "trace.json"
            if not trace_path.exists():
                print(
                    f"错误：找不到 {trace_path}，请先运行 generate --out {args.out}",
                    file=sys.stderr,
                )
                return 1
            rec = Recording.load(trace_path)
            report = validate_ledger(rec, out)
            counts = report["counts"]
            if report["ok"]:
                print(
                    "信息账本校验通过："
                    f"overview 臂 {counts['overview_arms']} 个，"
                    f"overview 图 {counts['overview_images']} 张，"
                    f"文本 detail {counts['text_details']} 个，"
                    f"图片 detail {counts['image_details']} 张。"
                )
                print(f"报告：{out / 'ledger_report.json'}")
                return 0
            print(
                f"信息账本校验失败：共 {len(report['issues'])} 个问题，"
                f"详见 {out / 'ledger_report.json'}",
                file=sys.stderr,
            )
            for issue in report["issues"][:10]:
                print(f" - {issue}", file=sys.stderr)
            return 1

        if args.command == "run":
            arms = tuple(item.strip() for item in args.arms.split(",") if item.strip())
            if not arms:
                print("错误：--arms 不能为空。", file=sys.stderr)
                return 2
            question_ids = (
                [item.strip() for item in args.questions.split(",") if item.strip()]
                if args.questions
                else None
            )
            model = args.model
            if args.provider == "mock":
                model = model or "mock"
                provider: BaseProvider = MockProvider()
            else:
                if not model:
                    print(
                        "错误：--provider openai 必须指定 --model（例如 --model gpt-4.1）。",
                        file=sys.stderr,
                    )
                    return 2
                provider = OpenAICompatibleProvider(
                    model=model,
                    base_url=args.base_url,
                    temperature=args.temperature,
                    max_tokens=args.max_tokens,
                )
            result = run_eval(
                args.out,
                provider=provider,
                model=model,
                repeats=args.repeats,
                arms=arms,
                question_ids=question_ids,
                max_detail_calls=args.max_detail_calls,
                seed=args.seed,
                temperature=args.temperature,
                run_id=args.run_id,
            )
            summary = result["summary"]
            print(
                f"评测完成：run_id={result['run_id']}，共 {summary['n_trials']} 个 trial"
            )
            print(f"结果：{result['results_path']}")
            print(f"汇总：{result['summary_path']}")
            print(f"汇总 Markdown：{result['summary_md_path']}")
            for arm, stats in summary["overall"].items():
                print(
                    f"  {arm}: accuracy={stats['accuracy']:.2%} "
                    f"mean_tokens={stats['mean_total_tokens']} "
                    f"mean_latency_ms={stats['mean_latency_ms']} "
                    f"mean_turns={stats['mean_turns']} "
                    f"errors={stats['errors']}"
                )
            return 0
    except ProviderError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except (ValueError, KeyError, RuntimeError, FileNotFoundError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已中断。", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
