from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterator

CATEGORY_ORDER = ("script", "system", "render", "load", "paint", "message")


def fmt_num(value: float) -> str:
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


@dataclass
class Task:
    token: str
    name: str
    category: str
    source: str
    start_ms: float
    dur_ms: float
    children: list["Task"] = field(default_factory=list)

    def walk(self) -> Iterator["Task"]:
        yield self
        for child in self.children:
            yield from child.walk()

    def descendants(self) -> list["Task"]:
        return [child for child in self.walk() if child is not self]

    def end_ms(self) -> float:
        return self.start_ms + self.dur_ms

    def fact_text(self) -> str:
        return (
            f'task {self.token} "{self.name}" dur={fmt_num(self.dur_ms)}ms '
            f"start={fmt_num(self.start_ms)}ms category={self.category} "
            f"source={self.source}"
        )


@dataclass
class Resource:
    token: str
    url: str
    domain: str
    type: str
    size_kb: float
    main_ms: float
    start_ms: float
    dur_ms: float
    source: str

    def fact_text(self) -> str:
        return (
            f"resource {self.token} {self.url} domain={self.domain} "
            f"type={self.type} size_kb={fmt_num(self.size_kb)} "
            f"main_ms={fmt_num(self.main_ms)} start={fmt_num(self.start_ms)}ms "
            f"dur={fmt_num(self.dur_ms)}ms source={self.source}"
        )


@dataclass
class LayoutShift:
    token: str
    start_ms: float
    score: float
    cause: str
    element_token: str

    def fact_text(self) -> str:
        return (
            f'shift {self.token} at={fmt_num(self.start_ms)}ms '
            f'score={self.score:.2f} cause="{self.cause}" '
            f"element={self.element_token}"
        )


@dataclass
class Element:
    token: str
    role: str
    name: str


@dataclass
class Insight:
    token: str
    title: str
    detail: str
    savings_kb: float | None = None

    def fact_text(self) -> str:
        savings = (
            f"{fmt_num(self.savings_kb)}kB"
            if self.savings_kb is not None
            else "none"
        )
        return (
            f'insight {self.token} "{self.title}" savings={savings} '
            f'detail="{self.detail}"'
        )


@dataclass
class SourceGroup:
    source: str
    main_ms: float
    size_kb: float

    def fact_text(self, index: int) -> str:
        return (
            f"group.{index} source={self.source} "
            f"main_ms={fmt_num(self.main_ms)} size_kb={fmt_num(self.size_kb)}"
        )


@dataclass
class Recording:
    id: str
    title: str
    url: str
    range_ms: float
    fcp_ms: float
    lcp_ms: float
    dcl_ms: float
    load_ms: float
    cls: float
    lcp_element: str
    insights_total: int
    tasks: list[Task]
    resources: list[Resource]
    shifts: list[LayoutShift]
    elements: list[Element]
    insights: list[Insight]

    def walk_tasks(self) -> Iterator[Task]:
        for task in self.tasks:
            yield from task.walk()

    def find_task(self, token: str) -> Task | None:
        for task in self.walk_tasks():
            if task.token == token:
                return task
        return None

    def task_path(self, token: str) -> list[Task]:
        path: list[Task] = []

        def visit(task: Task, trail: list[Task]) -> bool:
            current = trail + [task]
            if task.token == token:
                path.extend(current)
                return True
            return any(visit(child, current) for child in task.children)

        for root in self.tasks:
            if visit(root, []):
                break
        return path

    def find_resource(self, token: str) -> Resource | None:
        return next((item for item in self.resources if item.token == token), None)

    def find_shift(self, token: str) -> LayoutShift | None:
        return next((item for item in self.shifts if item.token == token), None)

    def find_insight(self, token: str) -> Insight | None:
        return next((item for item in self.insights if item.token == token), None)

    def find_element(self, token: str) -> Element | None:
        return next((item for item in self.elements if item.token == token), None)

    def summary_by_category(self) -> dict[str, float]:
        totals = {name: 0.0 for name in CATEGORY_ORDER}
        for task in self.tasks:
            totals[task.category] = totals.get(task.category, 0.0) + task.dur_ms
        return {key: round(value, 1) for key, value in totals.items()}

    def summary_by_source(self) -> list[SourceGroup]:
        main: dict[str, float] = {}
        sizes: dict[str, float] = {}
        for task in self.tasks:
            main[task.source] = main.get(task.source, 0.0) + task.dur_ms
        for resource in self.resources:
            sizes[resource.source] = sizes.get(resource.source, 0.0) + resource.size_kb
        for source in main:
            sizes.setdefault(source, 0.0)
        for source in sizes:
            main.setdefault(source, 0.0)
        ordered = sorted(
            set(main) | set(sizes), key=lambda source: (-main[source], source)
        )
        return [
            SourceGroup(
                source=source,
                main_ms=round(main.get(source, 0.0), 1),
                size_kb=round(sizes.get(source, 0.0), 1),
            )
            for source in ordered
        ]

    def top_tasks_by_duration(self, limit: int = 5) -> list[Task]:
        return sorted(self.tasks, key=lambda task: (-task.dur_ms, task.start_ms))[:limit]

    def extension_total_ms(self) -> float:
        return round(
            sum(task.dur_ms for task in self.tasks if task.source.startswith("extension:")),
            1,
        )

    def largest_resource(self) -> Resource:
        return max(self.resources, key=lambda item: (item.size_kb, item.token))

    def total_cls(self) -> float:
        return round(sum(item.score for item in self.shifts), 2)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Recording":
        def build_task(item: dict[str, Any]) -> Task:
            return Task(
                token=item["token"],
                name=item["name"],
                category=item["category"],
                source=item["source"],
                start_ms=float(item["start_ms"]),
                dur_ms=float(item["dur_ms"]),
                children=[build_task(child) for child in item.get("children") or []],
            )

        return cls(
            id=data["id"],
            title=data["title"],
            url=data["url"],
            range_ms=float(data["range_ms"]),
            fcp_ms=float(data["fcp_ms"]),
            lcp_ms=float(data["lcp_ms"]),
            dcl_ms=float(data["dcl_ms"]),
            load_ms=float(data["load_ms"]),
            cls=float(data["cls"]),
            lcp_element=data["lcp_element"],
            insights_total=int(data["insights_total"]),
            tasks=[build_task(item) for item in data.get("tasks") or []],
            resources=[
                Resource(**{**item, **{k: float(item[k]) for k in ("size_kb", "main_ms", "start_ms", "dur_ms")}})
                for item in data.get("resources") or []
            ],
            shifts=[
                LayoutShift(**{**item, "start_ms": float(item["start_ms"]), "score": float(item["score"])})
                for item in data.get("shifts") or []
            ],
            elements=[Element(**item) for item in data.get("elements") or []],
            insights=[
                Insight(
                    token=item["token"],
                    title=item["title"],
                    detail=item["detail"],
                    savings_kb=(
                        None
                        if item.get("savings_kb") is None
                        else float(item["savings_kb"])
                    ),
                )
                for item in data.get("insights") or []
            ],
        )

    @classmethod
    def load(cls, path: str | Path) -> "Recording":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def build_bilibili_like() -> Recording:
    jiffy = "extension: Jiffy Reader"
    snapwc = "extension: SnapWC"
    wappalyzer = "extension: Wappalyzer"
    zotero = "extension: Zotero Connector"
    UNATTR = "unattributed"
    HDSLB = "hdslb.com"

    tasks = [
        Task(
            "t1", "Parse HTML", "load", UNATTR, 260.0, 40.0,
            [
                Task("t2", "Tokenize document", "load", UNATTR, 260.0, 22.0),
                Task("t3", "Build DOM", "load", UNATTR, 282.0, 18.0),
            ],
        ),
        Task(
            "t4", "Evaluate Script (app bootstrap)", "script", UNATTR, 320.0, 320.4,
            [
                Task("t5", "Compile bundle", "script", UNATTR, 320.0, 120.0),
                Task("t6", "Run bootstrap()", "script", UNATTR, 440.0, 200.4),
            ],
        ),
        Task(
            "t7", "Run Microtasks", "script", UNATTR, 660.0, 280.0,
            [
                Task("t8", "Promise callbacks", "script", UNATTR, 660.0, 180.0),
                Task("t9", "Hydrate state", "script", UNATTR, 840.0, 100.0),
            ],
        ),
        Task(
            "t10", "Event: DOMContentLoaded", "script", UNATTR, 960.0, 247.7,
            [
                Task("t11", "Router init", "script", UNATTR, 960.0, 147.7),
                Task("t12", "Prefetch()", "script", UNATTR, 1107.7, 100.0),
            ],
        ),
        Task("t13", "Paint", "paint", UNATTR, 1220.0, 36.0),
        Task("t14", "Major GC", "system", UNATTR, 1270.0, 300.0),
        Task("t15", "IPC (Renderer->Browser)", "system", UNATTR, 1580.0, 242.0),
        Task("t16", "System / Other", "system", UNATTR, 1830.0, 200.0),
        Task(
            "t17", "Layout", "render", UNATTR, 2040.0, 100.0,
            [Task("t18", "Reflow hero section", "render", UNATTR, 2040.0, 100.0)],
        ),
        Task(
            "t19", "Recalculate Style", "render", UNATTR, 2150.0, 66.0,
            [Task("t20", "Recompute styles", "render", UNATTR, 2150.0, 66.0)],
        ),
        Task(
            "t21", "Evaluate Script (hdslb bundle)", "script", HDSLB, 2500.0, 670.8,
            [
                Task("t22", "Compile hdslb-bundle.js", "script", HDSLB, 2500.0, 180.0),
                Task("t23", "Execute hdslb-bundle.js", "script", HDSLB, 2680.0, 400.0),
                Task("t24", "Hydrate player", "script", HDSLB, 3080.0, 90.8),
            ],
        ),
        Task(
            "t25", "Evaluate Script (Jiffy Reader)", "script", jiffy, 3200.0, 524.4,
            [
                Task("t26", "Inject reader toolbar", "script", jiffy, 3200.0, 224.4),
                Task("t27", "Scan DOM + wrap text", "script", jiffy, 3424.4, 300.0),
            ],
        ),
        Task("t28", "Evaluate Script (SnapWC)", "script", snapwc, 3740.0, 178.6),
        Task("t29", "Evaluate Script (Wappalyzer)", "script", wappalyzer, 3930.0, 88.6),
        Task("t30", "Evaluate Script (Zotero Connector)", "script", zotero, 4030.0, 61.5),
    ]
    resources = [
        Resource("n1", "https://www.bilibili.com/", "www.bilibili.com", "document", 284.0, 0.0, 0.0, 260.0, UNATTR),
        Resource("n2", "https://s1.hdslb.com/static/bundle.js", "hdslb.com", "script", 1896.0, 670.8, 250.0, 2250.0, HDSLB),
        Resource("n3", "https://s1.hdslb.com/static/app.css", "hdslb.com", "stylesheet", 120.0, 0.0, 250.0, 300.0, HDSLB),
    ]
    shifts = [
        LayoutShift("l1", 2150.0, 0.08, "Web font swap reflows hero title", "e1"),
        LayoutShift("l2", 3200.0, 0.04, "Jiffy Reader injects toolbar and shifts content", "e2"),
    ]
    elements = [
        Element("e1", "image", "Hero banner"),
        Element("e2", "text", "Top navigation"),
    ]
    insights = [
        Insight("i1", "Legacy JavaScript", "Avoid shipping legacy JavaScript to modern browsers.", 38.5),
        Insight("i2", "Layout shift causes", "Two shifts total CLS 0.12: webfont swap (l1, e1) and Jiffy Reader toolbar (l2, e2)."),
        Insight("i3", "Reduce main-thread work", "Script evaluation takes 2372ms; split long tasks and defer non-critical scripts."),
        Insight("i4", "Extension overhead", "Jiffy Reader 524.4ms, SnapWC 178.6ms, Wappalyzer 88.6ms, Zotero Connector 61.5ms."),
    ]
    return Recording(
        id="bilibili_like",
        title="Bilibili-like home (synthetic)",
        url="https://www.bilibili.com/",
        range_ms=5520.0,
        fcp_ms=1240.0,
        lcp_ms=2480.0,
        dcl_ms=960.0,
        load_ms=4091.5,
        cls=0.12,
        lcp_element="e1",
        insights_total=16,
        tasks=tasks,
        resources=resources,
        shifts=shifts,
        elements=elements,
        insights=insights,
    )


def build_long_session() -> Recording:
    unattr = "unattributed"
    hdslb = "hdslb.com"
    jiffy = "extension: Jiffy Reader"
    snapwc = "extension: SnapWC"
    wappalyzer = "extension: Wappalyzer"
    zotero = "extension: Zotero Connector"

    specs: list[tuple[str, str, str, float, list[tuple[str, float]]]] = [
        ("Parse HTML", "load", unattr, 60.0, [("Tokenize document", 24.0), ("Build DOM", 36.0)]),
        ("Evaluate Script (app shell)", "script", unattr, 480.0, [("Compile shell", 160.0), ("Execute shell", 320.0)]),
        ("Run Microtasks", "script", unattr, 260.0, [("Promise callbacks", 160.0), ("Hydrate store", 100.0)]),
        ("Event: DOMContentLoaded", "script", unattr, 340.0, [("Router init", 140.0), ("Prefetch routes", 200.0)]),
        ("Layout (initial)", "render", unattr, 120.0, [("Reflow shell", 120.0)]),
        ("Recalculate Style (initial)", "render", unattr, 90.0, [("Recompute styles", 90.0)]),
        ("Paint (initial)", "paint", unattr, 55.0, []),
        ("Major GC (young)", "system", unattr, 240.0, []),
        ("IPC (Renderer->Browser)", "system", unattr, 210.0, []),
        ("System / Other (scheduler)", "system", unattr, 160.0, []),
        (
            "Evaluate Script (home feed)", "script", unattr, 520.0,
            [("Compile feed", 180.0), ("Execute feed", 200.0), ("Render list", 80.0), ("Bind feed events", 60.0)],
        ),
        ("Event: scroll handler", "script", unattr, 310.0, [("Handler", 110.0), ("Fetch next page", 200.0)]),
        ("Layout (feed append)", "render", unattr, 110.0, [("Reflow feed", 110.0)]),
        ("Paint (feed append)", "paint", unattr, 48.0, []),
        ("Major GC (full)", "system", unattr, 380.0, []),
        (
            "Evaluate Script (video player)", "script", unattr, 430.0,
            [("Compile player", 150.0), ("Execute player", 200.0), ("Init player", 80.0)],
        ),
        ("Run Microtasks (autoplay)", "script", unattr, 190.0, [("Autoplay promise", 190.0)]),
        ("Layout (player mount)", "render", unattr, 95.0, [("Reflow player", 95.0)]),
        ("Recalculate Style (player)", "render", unattr, 70.0, [("Recompute player styles", 70.0)]),
        ("Paint (player)", "paint", unattr, 42.0, []),
        ("Event: visibilitychange", "script", unattr, 180.0, []),
        ("IPC (GPU sync)", "system", unattr, 130.0, []),
        ("Evaluate Script (analytics queue)", "script", unattr, 230.0, [("Compile analytics", 80.0), ("Execute analytics", 150.0)]),
        ("System / Other (idle callback)", "system", unattr, 90.0, []),
        ("Layout (comments)", "render", unattr, 130.0, [("Reflow comments", 130.0)]),
        ("Paint (comments)", "paint", unattr, 38.0, []),
        ("Parse HTML (lazy chunk)", "load", unattr, 45.0, [("Parse lazy HTML", 45.0)]),
        ("Evaluate Script (lazy chunk)", "script", unattr, 360.0, [("Compile chunk", 120.0), ("Execute chunk", 240.0)]),
        ("Major GC (extension pressure)", "system", unattr, 280.0, []),
        ("System / Other (timer flush)", "system", unattr, 110.0, []),
        (
            "Evaluate Script (hdslb bundle A)", "script", hdslb, 720.0,
            [("Compile A", 200.0), ("Execute A", 300.0), ("Hydrate A", 150.0), ("Mount A widgets", 70.0)],
        ),
        (
            "Evaluate Script (hdslb bundle B)", "script", hdslb, 560.0,
            [("Compile B", 160.0), ("Execute B", 320.0), ("Hydrate B", 80.0)],
        ),
        ("Evaluate Script (hdslb bundle C)", "script", hdslb, 410.0, [("Compile C", 130.0), ("Execute C", 280.0)]),
        ("Layout (hdslb widget)", "render", hdslb, 85.0, [("Reflow hdslb widget", 85.0)]),
        ("Paint (hdslb widget)", "paint", hdslb, 45.0, []),
        ("Evaluate Script (Jiffy Reader bootstrap)", "script", jiffy, 420.0, [("Inject toolbar", 180.0), ("Scan DOM", 240.0)]),
        ("Evaluate Script (Jiffy Reader reflow)", "script", jiffy, 300.0, [("Wrap text nodes", 300.0)]),
        ("Recalculate Style (Jiffy Reader)", "render", jiffy, 120.0, [("Recompute reader styles", 120.0)]),
        ("Evaluate Script (SnapWC init)", "script", snapwc, 210.0, []),
        ("Evaluate Script (SnapWC scan media)", "script", snapwc, 190.0, []),
        ("Evaluate Script (Wappalyzer detect)", "script", wappalyzer, 140.0, []),
        ("Evaluate Script (Wappalyzer report)", "script", wappalyzer, 95.0, []),
        ("Evaluate Script (Zotero init)", "script", zotero, 110.0, []),
        ("Evaluate Script (Zotero detect)", "script", zotero, 75.0, []),
        ("Evaluate Script (hdslb analytics)", "script", hdslb, 190.0, [("Execute beacon", 190.0)]),
    ]
    assert len(specs) == 45
    gap_pattern = [
        20.0, 60.0, 40.0, 120.0, 30.0, 200.0, 50.0, 80.0, 150.0, 35.0,
        70.0, 180.0, 45.0, 100.0, 55.0, 240.0, 60.0, 90.0, 35.0, 130.0,
        40.0, 70.0, 160.0, 30.0, 100.0, 60.0, 200.0, 40.0, 110.0, 50.0,
        150.0, 35.0, 90.0, 190.0, 45.0, 110.0, 40.0, 210.0, 50.0, 100.0,
        40.0, 130.0, 30.0, 80.0,
    ]
    assert len(gap_pattern) == 44

    counter = 0

    def make_node(
        name: str,
        category: str,
        source: str,
        dur_ms: float,
        children: list[tuple[str, float]],
        start_ms: float,
    ) -> Task:
        nonlocal counter
        counter += 1
        token = f"t{counter}"
        child_tasks: list[Task] = []
        child_cursor = start_ms
        for child_name, child_dur in children:
            child_tasks.append(
                make_node(child_name, category, source, child_dur, [], child_cursor)
            )
            child_cursor += child_dur
        if children:
            total = round(sum(child.dur_ms for child in child_tasks), 1)
            assert abs(total - dur_ms) < 1e-6, (name, total, dur_ms)
        return Task(token, name, category, source, start_ms, dur_ms, child_tasks)

    tasks: list[Task] = []
    cursor = 0.0
    for index, (name, category, source, dur_ms, children) in enumerate(specs):
        tasks.append(make_node(name, category, source, dur_ms, children, cursor))
        cursor += dur_ms
        if index < len(gap_pattern):
            cursor += gap_pattern[index]
    by_name = {task.name: task for task in tasks}

    fcp_ms = round(by_name["Paint (initial)"].end_ms(), 1)
    dcl_ms = round(by_name["Event: DOMContentLoaded"].start_ms, 1)
    lcp_ms = round(by_name["Paint (initial)"].end_ms() + 80.0, 1)
    load_ms = round(max(task.end_ms() for task in tasks) + 15.0, 1)
    range_ms = float((int(load_ms) // 100 + 2) * 100)

    category_totals = {name: 0.0 for name in CATEGORY_ORDER}
    source_totals: dict[str, float] = {}
    for task in tasks:
        category_totals[task.category] = category_totals.get(task.category, 0.0) + task.dur_ms
        source_totals[task.source] = source_totals.get(task.source, 0.0) + task.dur_ms
    jiffy_ms = round(source_totals.get(jiffy, 0.0), 1)
    snapwc_ms = round(source_totals.get(snapwc, 0.0), 1)
    wappalyzer_ms = round(source_totals.get(wappalyzer, 0.0), 1)
    zotero_ms = round(source_totals.get(zotero, 0.0), 1)
    extension_ms = round(jiffy_ms + snapwc_ms + wappalyzer_ms + zotero_ms, 1)
    hdslb_ms = round(source_totals.get(hdslb, 0.0), 1)

    resources = [
        Resource("n1", "https://www.bilibili.com/", "www.bilibili.com", "document", 312.0, 0.0, 0.0, 260.0, unattr),
        Resource("n2", "https://s1.hdslb.com/static/hdslb-bundle-a.js", "hdslb.com", "script", 1680.0, 720.0, 120.0, 2500.0, hdslb),
        Resource("n3", "https://s1.hdslb.com/static/hdslb-bundle-b.js", "hdslb.com", "script", 940.0, 560.0, 150.0, 1800.0, hdslb),
        Resource("n4", "https://s1.hdslb.com/static/hdslb-bundle-c.js", "hdslb.com", "script", 620.0, 410.0, 180.0, 1500.0, hdslb),
        Resource("n5", "https://s1.hdslb.com/static/analytics.js", "hdslb.com", "script", 48.0, 190.0, 200.0, 900.0, hdslb),
        Resource("n6", "https://www.bilibili.com/static/vendor.js", "www.bilibili.com", "script", 860.0, 480.0, 130.0, 1400.0, unattr),
        Resource("n7", "https://www.bilibili.com/static/feed-chunk.js", "www.bilibili.com", "script", 420.0, 520.0, 400.0, 1200.0, unattr),
        Resource("n8", "https://www.bilibili.com/static/player-chunk.js", "www.bilibili.com", "script", 310.0, 430.0, 600.0, 1300.0, unattr),
    ]
    shifts = [
        LayoutShift("l1", by_name["Layout (feed append)"].start_ms, 0.06, "Web font swap reflows hero title", "e1"),
        LayoutShift("l2", by_name["Layout (hdslb widget)"].start_ms, 0.05, "hdslb widget injects promo banner above feed", "e2"),
        LayoutShift("l3", by_name["Evaluate Script (Jiffy Reader bootstrap)"].start_ms, 0.07, "Jiffy Reader injects toolbar and shifts content", "e3"),
        LayoutShift("l4", by_name["Layout (comments)"].start_ms, 0.03, "Comment avatars load without dimensions", "e4"),
    ]
    elements = [
        Element("e1", "image", "Hero banner"),
        Element("e2", "text", "Promo banner slot"),
        Element("e3", "text", "Reader toolbar"),
        Element("e4", "image", "Comment avatars"),
    ]
    insights = [
        Insight("i1", "Legacy JavaScript", "Avoid shipping legacy JavaScript to modern browsers.", 52.4),
        Insight(
            "i2",
            "Layout shift causes",
            "Four shifts total CLS 0.21: webfont swap (l1, e1), hdslb promo banner (l2, e2), Jiffy Reader toolbar (l3, e3), comment avatars (l4, e4).",
        ),
        Insight(
            "i3",
            "Reduce main-thread work",
            f"Script evaluation takes {fmt_num(round(category_totals.get('script', 0.0), 1))}ms; split long tasks and defer non-critical scripts.",
        ),
        Insight(
            "i4",
            "Extension overhead",
            f"Jiffy Reader {fmt_num(jiffy_ms)}ms, SnapWC {fmt_num(snapwc_ms)}ms, Wappalyzer {fmt_num(wappalyzer_ms)}ms, Zotero Connector {fmt_num(zotero_ms)}ms (extensions total {fmt_num(extension_ms)}ms).",
        ),
        Insight(
            "i5",
            "hdslb bundle cost",
            f"hdslb.com tasks total {fmt_num(hdslb_ms)}ms; defer non-critical bundles and analytics.",
        ),
    ]
    return Recording(
        id="long_session",
        title="Long browsing session (synthetic)",
        url="https://www.bilibili.com/",
        range_ms=range_ms,
        fcp_ms=fcp_ms,
        lcp_ms=lcp_ms,
        dcl_ms=dcl_ms,
        load_ms=load_ms,
        cls=round(sum(item.score for item in shifts), 2),
        lcp_element="e1",
        insights_total=23,
        tasks=tasks,
        resources=resources,
        shifts=shifts,
        elements=elements,
        insights=insights,
    )

