from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from .model import Recording


@dataclass(frozen=True)
class Question:
    id: str
    prompt: str
    answer_type: str
    expected: Any
    tolerance: float = 0.0
    detail_ref: str | None = None
    aliases: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["aliases"] = list(self.aliases)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Question":
        return cls(
            id=data["id"],
            prompt=data["prompt"],
            answer_type=data["answer_type"],
            expected=data["expected"],
            tolerance=float(data.get("tolerance") or 0.0),
            detail_ref=data.get("detail_ref"),
            aliases=tuple(data.get("aliases") or ()),
        )


def build_questions(rec: Recording) -> list[Question]:
    by_token = {task.token: task for task in rec.walk_tasks()}
    top = rec.top_tasks_by_duration(1)[0]
    summary = rec.summary_by_category()
    groups = rec.summary_by_source()
    non_extension = next(
        group for group in groups if not group.source.startswith("extension:")
    )
    largest = rec.largest_resource()
    legacy = rec.find_insight("i1")
    bundle = rec.find_resource("n2")

    t21 = by_token["t21"]
    t25 = by_token["t25"]
    t10 = by_token["t10"]
    longest_child_21 = max(t21.children, key=lambda item: (item.dur_ms, item.token))
    children_25 = sorted(t25.children, key=lambda item: (-item.dur_ms, item.token))
    shortest_child_10 = min(t10.children, key=lambda item: (item.dur_ms, item.token))

    return [
        Question(
            "q01",
            "按主线程耗时排序，最长的顶层任务 token 是什么？（只回答 token，如 t3）",
            "token",
            top.token,
        ),
        Question(
            "q02",
            "耗时最长的顶层任务的耗时是多少毫秒？（只回答数字）",
            "number",
            round(top.dur_ms, 1),
            0.15,
        ),
        Question(
            "q03",
            "顶层任务中 category=script 的总耗时是多少毫秒？（只回答数字）",
            "number",
            round(summary["script"], 1),
            0.6,
        ),
        Question(
            "q04",
            "所有扩展（source 以 extension: 开头）的主线程耗时合计是多少毫秒？（只回答数字）",
            "number",
            rec.extension_total_ms(),
            0.6,
        ),
        Question(
            "q05",
            "排除扩展后，主线程耗时最大的 source 分组名是什么？（只回答分组名）",
            "text",
            non_extension.source,
            aliases=("unattributed", "未属性化", "未归因"),
        ),
        Question(
            "q06",
            "resources 中传输体积 size_kb 最大的是哪个资源？只回答 token。",
            "token",
            largest.token,
        ),
        Question(
            "q07",
            "所有布局偏移 shift 的 CLS 分数合计是多少？（只回答数字）",
            "number",
            rec.total_cls(),
            0.005,
        ),
        Question(
            "q08",
            "LCP 发生在多少毫秒？",
            "number",
            round(rec.lcp_ms, 1),
            0.6,
        ),
        Question(
            "q09",
            "Insight i1 的 Legacy JavaScript 预计可节省多少 kB？",
            "number",
            round(float(legacy.savings_kb or 0.0), 1),
            0.06,
        ),
        Question(
            "q10",
            "LCP 对应的元素 token 是什么？",
            "token",
            rec.lcp_element,
        ),
        Question(
            "q11",
            "请下钻任务 [t21]：它的直接子任务中耗时最长的是哪个？只回答 token。",
            "token",
            longest_child_21.token,
            detail_ref="t21",
        ),
        Question(
            "q12",
            "请下钻任务 [t25]：把它的直接子任务按耗时从大到小排列，只回答 token 列表（逗号分隔）。",
            "tokens",
            [item.token for item in children_25],
            detail_ref="t25",
        ),
        Question(
            "q13",
            "请下钻任务 [t10]：它的直接子任务中耗时最短的是哪个？只回答 token。",
            "token",
            shortest_child_10.token,
            detail_ref="t10",
        ),
        Question(
            "q14",
            "resources 中 token 为 n2 的资源大小是多少 KB？",
            "number",
            round(bundle.size_kb, 1),
            0.6,
        ),
    ]


def question_by_id(questions: list[Question], question_id: str) -> Question:
    for question in questions:
        if question.id == question_id:
            return question
    raise KeyError(question_id)


def lcp_element_name(rec: Recording) -> str:
    element = rec.find_element(rec.lcp_element)
    return f"{element.role} {element.name}" if element else rec.lcp_element


def build_hard_questions(rec: Recording) -> list[Question]:
    by_name = {task.name: task for task in rec.tasks}
    ranked = sorted(rec.tasks, key=lambda task: (-task.dur_ms, task.start_ms, task.token))
    top3 = ranked[:3]
    chrono = sorted(rec.tasks, key=lambda task: (task.start_ms, task.token))
    gaps = [
        round(nxt.start_ms - prev.end_ms(), 1)
        for prev, nxt in zip(chrono, chrono[1:])
    ]
    max_gap = max(gaps)
    ge300 = [task for task in rec.tasks if task.dur_ms >= 300.0]
    feed = by_name["Evaluate Script (home feed)"]
    feed_longest = max(feed.children, key=lambda child: (child.dur_ms, child.token))
    hdslb_a = by_name["Evaluate Script (hdslb bundle A)"]
    hdslb_children = sorted(
        hdslb_a.children, key=lambda child: (-child.dur_ms, child.token)
    )
    return [
        Question(
            "h01",
            "按主线程耗时从大到小，排名前三的顶层任务 token 依次是什么？（用英文逗号分隔）",
            "tokens",
            [task.token for task in top3],
        ),
        Question(
            "h02",
            "耗时最长的顶层任务的耗时是多少毫秒？（只回答数字）",
            "number",
            round(top3[0].dur_ms, 1),
            0.15,
        ),
        Question(
            "h03",
            "耗时最长的三个顶层任务的耗时合计是多少毫秒？（只回答数字）",
            "number",
            round(sum(task.dur_ms for task in top3), 1),
            0.5,
        ),
        Question(
            "h04",
            "所有扩展（source 以 extension: 开头）顶层任务的主线程耗时合计是多少毫秒？（只回答数字）",
            "number",
            rec.extension_total_ms(),
            0.6,
        ),
        Question(
            "h05",
            "按时间顺序相邻的两个顶层任务之间，最长的空闲间隔是多少毫秒？（后一任务 start 减去前一任务 end；只回答数字）",
            "number",
            max_gap,
            0.5,
        ),
        Question(
            "h06",
            "顶层任务中耗时大于等于 300ms 的任务有多少个？（只回答数字）",
            "number",
            len(ge300),
            0.01,
        ),
        Question(
            "h07",
            f"请下钻任务 [{feed.token}]（home feed）：它的直接子任务中耗时最长的是哪个？只回答 token。",
            "token",
            feed_longest.token,
            detail_ref=feed.token,
        ),
        Question(
            "h08",
            f"请下钻任务 [{hdslb_a.token}]（hdslb bundle A）：把它的直接子任务按耗时从大到小排列，只回答 token 列表（逗号分隔）。",
            "tokens",
            [child.token for child in hdslb_children],
            detail_ref=hdslb_a.token,
        ),
    ]


def build_temporal_questions(rec: Recording) -> list[Question]:
    chrono = sorted(rec.tasks, key=lambda task: (task.start_ms, task.token))
    gaps = [
        round(nxt.start_ms - prev.end_ms(), 1)
        for prev, nxt in zip(chrono, chrono[1:])
    ]
    ranked = sorted(gaps, reverse=True)
    total_gap = round(sum(gaps), 1)
    count_ge_200 = sum(1 for gap in gaps if gap >= 200.0)
    in_range = [task for task in chrono if 5000.0 <= task.start_ms <= 9000.0]
    range_sum = round(sum(task.dur_ms for task in in_range), 1)
    return [
        Question(
            "r01",
            "按时间顺序相邻的两个顶层任务之间，最长的空闲间隔是多少毫秒？（后一任务 start 减去前一任务 end；只回答数字）",
            "number",
            ranked[0],
            0.5,
        ),
        Question(
            "r02",
            "按时间顺序相邻的两个顶层任务之间，第二长的空闲间隔是多少毫秒？（只回答数字）",
            "number",
            ranked[1],
            0.5,
        ),
        Question(
            "r03",
            "所有相邻顶层任务之间的空闲间隔（后一任务 start 减去前一任务 end）合计是多少毫秒？（只回答数字）",
            "number",
            total_gap,
            1.0,
        ),
        Question(
            "r04",
            "相邻顶层任务之间的空闲间隔中，大于等于 200ms 的有多少个？（只回答数字）",
            "number",
            count_ge_200,
            0.01,
        ),
        Question(
            "r05",
            "顶层任务中，start 时间落在 [5000, 9000] 毫秒区间内的任务，其 dur 合计是多少毫秒？（只回答数字）",
            "number",
            range_sum,
            1.0,
        ),
    ]
