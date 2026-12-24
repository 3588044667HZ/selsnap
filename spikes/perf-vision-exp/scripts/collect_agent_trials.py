from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

SPIKE_ROOT = Path(r"F:\selsnap\spikes\perf-vision-exp")
sys.path.insert(0, str(SPIKE_ROOT))

from perfvision.questions import Question
from perfvision.scoring import score

MANIFEST = SPIKE_ROOT / "out" / "agent_trials_manifest.json"
OUT_JSON = SPIKE_ROOT / "out" / "agent_trials_results.json"
OUT_MD = SPIKE_ROOT / "out" / "agent_trials_results.md"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", default=str(MANIFEST))
    parser.add_argument("--json", default=str(OUT_JSON))
    parser.add_argument("--md", default=str(OUT_MD))
    args = parser.parse_args(argv)
    manifest_path = Path(args.manifest)
    out_json = Path(args.json)
    out_md = Path(args.md)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    records = []
    for entry in manifest:
        trial_dir = Path(entry["trial_dir"])
        answer_path = trial_dir / "answer.json"
        parsed_json = None
        error = None
        if answer_path.exists():
            try:
                parsed_json = json.loads(answer_path.read_text(encoding="utf-8"))
            except Exception as exc:
                error = f"bad answer.json: {exc}"
        else:
            error = "missing answer.json"
        if isinstance(parsed_json, dict):
            raw_answer = str(parsed_json.get("answer", ""))
            details_used = parsed_json.get("details_used") or []
            viewed_image = bool(parsed_json.get("viewed_image"))
        else:
            raw_answer = ""
            details_used = []
            viewed_image = False
        question = Question(
            id=entry["question_id"],
            prompt="",
            answer_type=entry["answer_type"],
            expected=entry["expected"],
            tolerance=float(entry["tolerance"]),
            detail_ref=entry.get("detail_ref"),
        )
        correct, parsed = score(question, f"ANSWER: {raw_answer}")
        arm = entry["arm"]
        image_expected = arm != "T"
        records.append(
            {
                "trial_id": entry["trial_id"],
                "trace": entry.get("trace", ""),
                "question_id": entry["question_id"],
                "arm": arm,
                "repeat": entry["repeat"],
                "answer": raw_answer,
                "parsed": parsed,
                "correct": bool(correct),
                "details_used": details_used,
                "viewed_image": viewed_image,
                "image_expected": image_expected,
                "image_compliant": (viewed_image == image_expected),
                "error": error,
            }
        )

    by_arm = defaultdict(lambda: {"n": 0, "correct": 0, "image_viewed": 0, "image_total": 0})
    by_question = defaultdict(lambda: defaultdict(lambda: {"n": 0, "correct": 0}))
    arm_order = ["T", "I_H", "I_L", "H_only", "L_only"]
    for rec in records:
        bucket = by_arm[rec["arm"]]
        bucket["n"] += 1
        bucket["correct"] += int(rec["correct"])
        if rec["image_expected"]:
            bucket["image_total"] += 1
            bucket["image_viewed"] += int(rec["viewed_image"])
        qb = by_question[rec["question_id"]][rec["arm"]]
        qb["n"] += 1
        qb["correct"] += int(rec["correct"])
    seen_arms = {rec["arm"] for rec in records}
    arms_sorted = [arm for arm in arm_order if arm in seen_arms] + sorted(seen_arms - set(arm_order))
    image_empty_arms = sorted(
        {
            rec["arm"]
            for rec in records
            if not rec["image_expected"] and rec["viewed_image"]
        }
    )

    summary = {
        "trials": len(records),
        "design": manifest[0].get("design") if manifest else "",
        "errors": [rec for rec in records if rec["error"]],
        "by_arm": {
            arm: {
                "n": by_arm[arm]["n"],
                "correct": by_arm[arm]["correct"],
                "accuracy": round(by_arm[arm]["correct"] / by_arm[arm]["n"], 4)
                if by_arm[arm]["n"]
                else 0,
                "image_viewed": by_arm[arm]["image_viewed"],
                "image_total": by_arm[arm]["image_total"],
            }
            for arm in arms_sorted
        },
        "by_question": {
            qid: {
                arm: {
                    "n": b["n"],
                    "correct": b["correct"],
                    "accuracy": round(b["correct"] / b["n"], 4) if b["n"] else 0,
                }
                for arm, b in sorted(arms.items())
            }
            for qid, arms in sorted(by_question.items())
        },
        "records": records,
    }
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# Agent-as-subject pilot results ({manifest[0].get('trace', 'trace') if manifest else 'empty'})",
        "",
        f"- trials: {summary['trials']}",
        f"- answer errors: {len(summary['errors'])}",
        "",
        "## By arm",
        "",
        "| arm | n | correct | accuracy | image viewed (image arms) |",
        "|---|---:|---:|---:|---:|",
    ]
    for arm, b in summary["by_arm"].items():
        viewed = f"{b['image_viewed']}/{b['image_total']}" if b["image_total"] else "-"
        lines.append(f"| {arm} | {b['n']} | {b['correct']} | {b['accuracy']*100:.1f}% | {viewed} |")
    lines += [
        "",
        "## By question x arm",
        "",
        "| question | " + " | ".join(arms_sorted) + " |",
        "|---|" + "---:|" * len(arms_sorted),
    ]
    for qid, arms in summary["by_question"].items():
        cells = []
        for arm in arms_sorted:
            b = arms.get(arm)
            cells.append(f"{b['correct']}/{b['n']}" if b else "-")
        lines.append(f"| {qid} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "## Incorrect / non-compliant records",
        "",
    ]
    for rec in records:
        flags = []
        if not rec["correct"]:
            flags.append("WRONG")
        if not rec["image_compliant"]:
            flags.append("IMAGE_NOT_VIEWED" if rec["image_expected"] else "UNEXPECTED_IMAGE_FLAG")
        if rec["error"]:
            flags.append(rec["error"])
        if flags:
            lines.append(
                f"- {rec['trial_id']} {rec['question_id']} {rec['arm']} r{rec['repeat']}: "
                f"answer={rec['answer']!r} flags={','.join(flags)} details={rec['details_used']}"
            )
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
