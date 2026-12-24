from __future__ import annotations

from dataclasses import dataclass

from .model import CATEGORY_ORDER, Recording, Task, fmt_num


@dataclass(frozen=True)
class Fact:
    id: str
    scope: str
    text: str
    token: str | None = None


def task_fact(task: Task, scope: str) -> Fact:
    return Fact(
        id=f"task.{task.token}",
        scope=scope,
        text=task.fact_text(),
        token=task.token,
    )


def meta_facts(rec: Recording, scope: str = "overview") -> list[Fact]:
    return [
        Fact("meta.title", scope, f"recording title={rec.title}"),
        Fact("meta.url", scope, f"url={rec.url}"),
        Fact("meta.range_ms", scope, f"range={fmt_num(rec.range_ms)}ms"),
        Fact("meta.fcp_ms", scope, f"fcp={fmt_num(rec.fcp_ms)}ms"),
        Fact("meta.dcl_ms", scope, f"dcl={fmt_num(rec.dcl_ms)}ms"),
        Fact(
            "meta.lcp",
            scope,
            f"lcp={fmt_num(rec.lcp_ms)}ms element={rec.lcp_element}",
        ),
        Fact("meta.load_ms", scope, f"load={fmt_num(rec.load_ms)}ms"),
        Fact("meta.cls", scope, f"cls={rec.cls:.2f}"),
        Fact("meta.insights_total", scope, f"insights_total={rec.insights_total}"),
    ]


def summary_facts(rec: Recording, scope: str = "overview") -> list[Fact]:
    totals = rec.summary_by_category()
    facts = []
    for name in CATEGORY_ORDER:
        facts.append(
            Fact(
                f"summary.{name}",
                scope,
                f"summary {name}={fmt_num(totals.get(name, 0.0))}ms",
            )
        )
    return facts


def group_facts(rec: Recording, scope: str = "overview") -> list[Fact]:
    facts = []
    for index, group in enumerate(rec.summary_by_source()):
        facts.append(
            Fact(
                f"group.{index}",
                scope,
                group.fact_text(index),
            )
        )
    return facts


def resource_facts(rec: Recording, scope: str = "overview") -> list[Fact]:
    return [
        Fact(f"resource.{item.token}", scope, item.fact_text(), token=item.token)
        for item in rec.resources
    ]


def shift_facts(rec: Recording, scope: str = "overview") -> list[Fact]:
    return [
        Fact(f"shift.{item.token}", scope, item.fact_text(), token=item.token)
        for item in rec.shifts
    ]


def insight_facts(rec: Recording, scope: str = "overview") -> list[Fact]:
    return [
        Fact(f"insight.{item.token}", scope, item.fact_text(), token=item.token)
        for item in rec.insights
    ]


def overview_facts(rec: Recording) -> list[Fact]:
    scope = "overview"
    facts: list[Fact] = []
    facts.extend(meta_facts(rec, scope))
    facts.extend(summary_facts(rec, scope))
    facts.extend(task_fact(task, scope) for task in rec.tasks)
    facts.extend(group_facts(rec, scope))
    facts.extend(resource_facts(rec, scope))
    facts.extend(shift_facts(rec, scope))
    facts.extend(insight_facts(rec, scope))
    return facts


def detail_facts(rec: Recording, token: str) -> list[Fact]:
    path = rec.task_path(token)
    if not path:
        raise KeyError(f"unknown task token: {token}")
    scope = f"detail:{token}"
    facts: list[Fact] = []
    for ancestor in path[:-1]:
        facts.append(
            Fact(
                f"path.{ancestor.token}",
                scope,
                (
                    f'path {ancestor.token} "{ancestor.name}" '
                    f"dur={fmt_num(ancestor.dur_ms)}ms category={ancestor.category} "
                    f"source={ancestor.source}"
                ),
                token=ancestor.token,
            )
        )
    for task in path[-1].walk():
        facts.append(task_fact(task, scope))
    return facts


def facts_by_id(facts: list[Fact]) -> dict[str, Fact]:
    return {fact.id: fact for fact in facts}


def token_index_text(rec: Recording) -> str:
    lines = [
        "TOKEN INDEX (values are shown in view.png; this text only lists available tokens)",
        "top-level task tokens: " + " ".join(task.token for task in rec.tasks),
        "resource tokens: " + " ".join(item.token for item in rec.resources),
        "shift tokens: " + " ".join(item.token for item in rec.shifts),
        "insight tokens: " + " ".join(item.token for item in rec.insights),
        "element tokens: " + " ".join(item.token for item in rec.elements),
        "use CALL detail <task_token> to inspect a task call chain",
    ]
    return "\n".join(lines)
