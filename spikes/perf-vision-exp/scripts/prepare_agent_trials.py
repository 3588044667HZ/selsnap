from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
from pathlib import Path

SPIKE_ROOT = Path(__file__).resolve().parents[1]
if str(SPIKE_ROOT) not in sys.path:
    sys.path.insert(0, str(SPIKE_ROOT))

from perfvision.facts import token_index_text
from perfvision.ledger import expected_ids
from perfvision.model import build_bilibili_like, build_long_session
from perfvision.questions import build_hard_questions, build_questions, build_temporal_questions
from perfvision.render import (
    render_detail,
    render_human_detail,
    render_human_overview,
    render_llm_detail,
    render_llm_overview,
    render_text_overview,
)

TEMP_ROOT = Path(r"C:\Users\Administrator.CHINAMI-3NE749V\AppData\Local\Temp\opencode")
MANIFEST_DIR = SPIKE_ROOT / "out"
ARM_STYLE = {"T": None, "I_H": "human", "I_L": "llm", "H_only": "human", "L_only": "llm"}

PROMPT_TEMPLATE = """你正在作为受试者独立完成一道性能 trace 分析题。只允许读取下面这个 trial 目录内的文件，严禁读取目录之外的任何文件（尤其不要访问 F:\\selsnap 或其他目录），不要运行命令，不要写除 answer.json 之外的任何文件。

TRIAL_DIR: {trial_dir}

步骤：
1. 先用 read 工具查看 `{trial_dir}` 目录内容；读取其中存在的 `overview.txt`。
2. 若该目录中存在 `view.png`，必须用 read 工具查看它（它是材料的一部分）。
3. 仅当题目需要某个任务的调用链子任务时才下钻：读取 `{trial_dir}/details/<token>.txt`；若存在 `{trial_dir}/details/<token>.png`，也用 read 工具查看。最多下钻 3 个不同 token；不需要的题不要读 details。
4. 只根据材料作答，不使用外部知识或猜测。
5. 把最终结果写入 `{trial_dir}/answer.json`，严格 JSON：
{{"answer": "<只写答案本身>", "details_used": ["<token>"], "viewed_image": true 或 false}}
   数值题只写数字；token 题只写 token（如 t21）；token 列表用英文逗号分隔（如 t27, t26）；不要写单位或解释。
   details_used 写你实际读过的 detail token；没看图填 false。

题目：
{question}
"""


def _detail_image(rec, token: str, style: str):
    rendered = render_human_detail(rec, token) if style == "human" else render_llm_detail(rec, token)
    expected = expected_ids(rec, f"detail:{token}")
    if rendered.facts_shown != expected:
        raise RuntimeError(f"detail ledger mismatch: {token} {style}")
    return rendered.image


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trace", choices=("bilibili_like", "long_session"), default="long_session")
    parser.add_argument("--design", choices=("equal_text", "index_image"), default="index_image")
    parser.add_argument("--suite", choices=("default", "temporal"), default="default")
    parser.add_argument("--out", default=None)
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--questions", default=None)
    parser.add_argument("--arms", default=None)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--seed", type=int, default=11)
    args = parser.parse_args(argv)

    is_long = args.trace == "long_session"
    is_index_design = args.design == "index_image"
    is_temporal = args.suite == "temporal"
    if args.out:
        out = Path(args.out)
    elif is_temporal:
        out = TEMP_ROOT / "perfvision_trials_round4"
    elif is_index_design:
        out = TEMP_ROOT / "perfvision_trials_round3"
    elif is_long:
        out = TEMP_ROOT / "perfvision_trials_long"
    else:
        out = TEMP_ROOT / "perfvision_trials"
    if args.manifest:
        manifest_path = Path(args.manifest)
    elif is_temporal:
        manifest_path = MANIFEST_DIR / "agent_trials_manifest_round4.json"
    elif is_index_design:
        manifest_path = MANIFEST_DIR / "agent_trials_manifest_round3.json"
    elif is_long:
        manifest_path = MANIFEST_DIR / "agent_trials_manifest_long_session.json"
    else:
        manifest_path = MANIFEST_DIR / "agent_trials_manifest.json"
    default_arms = "T,I_H,I_L" if is_temporal else ("T,I_H,I_L,H_only,L_only" if is_index_design else "T,I_H,I_L")
    arms = [item.strip() for item in (args.arms or default_arms).split(",") if item.strip()]
    unknown = [arm for arm in arms if arm not in ARM_STYLE]
    if unknown:
        raise SystemExit(f"unknown arms: {unknown}")
    if args.questions:
        questions_arg = args.questions
    elif is_temporal:
        questions_arg = "r01,r02,r03,r04,r05"
    elif is_index_design:
        questions_arg = "h01,h03,h04,h05,h06,h08"
    elif is_long:
        questions_arg = "h01,h02,h03,h04,h05,h06,h07,h08"
    else:
        questions_arg = "q01,q02,q04,q06,q11,q12"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    rec = build_long_session() if is_long else build_bilibili_like()
    if is_temporal:
        builder = build_temporal_questions
    else:
        builder = build_hard_questions if is_long else build_questions
    questions = {item.id: item for item in builder(rec)}
    selected = [questions[qid.strip()] for qid in questions_arg.split(",") if qid.strip()]
    tokens = [task.token for task in rec.walk_tasks()]

    full_text = render_text_overview(rec).text or ""
    index_text = token_index_text(rec)
    if "ms" in index_text.lower() or "=" in index_text:
        raise RuntimeError("token index leaked fact values")
    expected_overview = expected_ids(rec, "overview")
    style_images = {}
    for style in sorted({ARM_STYLE[arm] for arm in arms if ARM_STYLE[arm]}):
        rendered = render_human_overview(rec) if style == "human" else render_llm_overview(rec)
        if rendered.facts_shown != expected_overview or rendered.image is None:
            raise RuntimeError(f"overview ledger mismatch: {style}")
        style_images[style] = rendered.image

    detail_text = {token: render_detail(rec, token, "T").text for token in tokens}
    detail_image_cache = {}
    for style in style_images:
        for token in tokens:
            detail_image_cache[(style, token)] = _detail_image(rec, token, style)

    combos = [
        (repeat, question, arm)
        for repeat in range(1, args.repeats + 1)
        for question in selected
        for arm in arms
    ]
    random.Random(args.seed).shuffle(combos)

    manifest = []
    for index, (repeat, question, arm) in enumerate(combos, start=1):
        trial_id = f"t{index:03d}"
        trial_dir = out / trial_id
        material = trial_dir / "details"
        material.mkdir(parents=True, exist_ok=True)

        style = ARM_STYLE[arm]
        if is_index_design and arm in ("H_only", "L_only"):
            overview_kind = "image_only"
            text_to_write = None
        elif is_index_design and arm in ("I_H", "I_L"):
            overview_kind = "index_text+image"
            text_to_write = index_text
        else:
            overview_kind = "full_text" + ("+image" if style else "")
            text_to_write = full_text
        if text_to_write is not None:
            (trial_dir / "overview.txt").write_text(text_to_write, encoding="utf-8")
        if style:
            style_images[style].save(trial_dir / "view.png")
        for token in tokens:
            (material / f"{token}.txt").write_text(detail_text[token], encoding="utf-8")
            if style:
                detail_image_cache[(style, token)].save(material / f"{token}.png")

        prompt = PROMPT_TEMPLATE.format(
            trial_dir=str(trial_dir),
            question=question.prompt,
        )
        (trial_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
        manifest.append(
            {
                "trial_id": trial_id,
                "trace": rec.id,
                "design": args.design,
                "question_id": question.id,
                "arm": arm,
                "material": overview_kind,
                "repeat": repeat,
                "trial_dir": str(trial_dir),
                "answer_type": question.answer_type,
                "expected": question.expected,
                "tolerance": question.tolerance,
                "detail_ref": question.detail_ref,
                "prompt": prompt,
            }
        )

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"trace={rec.id} design={args.design} trials={len(manifest)} arms={arms}")
    print(f"questions={[q.id for q in selected]}")
    print(f"out={out}")
    print(f"manifest={manifest_path}")
    print("sample prompt:\n" + manifest[0]["prompt"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
