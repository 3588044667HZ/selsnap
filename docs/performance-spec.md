# selsnap Performance Tools 规格（P0）

- 版本：0.1（2026-12-24）
- 状态：P0 已实现；P1 已实现 `performance_view`、`network_timing`、`coverage`、`performance_start/stop`、`performance_trace`（artifact + 事件摘要；长任务调用栈映射待后续）；新增 `performance_cold_start`（Electron/Chromium 真实冷启动 + `--trace-startup` trace）与 `file://` Electron coverage 支持
- 实现位置：`src/selsnap/performance.py`、`backend.performance_record/performance_start/performance_stop/performance_trace/coverage`、server 工具、`tests/test_performance.py`；真实浏览器 standard/cdp 冒烟通过
- 适用范围：P0 五个工具 `performance_record` / `performance_summary` / `performance_items` / `performance_detail` / `performance_diff`
- 关联实验：`spikes/perf-vision-exp/`（Round 3–4 结论：精确数值/推导以结构化文本为主；图片仅作可选/模式识别）

## 1. 目标与非目标

目标：在不引入原始 trace 倾倒的前提下，为 agent 提供可校验、可下钻、可 diff 的浏览器性能事实：

- 文本 + token 优先：所有数值、排序、聚合、差值由工具算好；每个实体有 recording 作用域 token（`tN` / `nN` / `lN` / `iN`）。
- 结构完整：一次 recording 覆盖 Web Vitals、长任务、资源、布局偏移、运行时指标、自动 insights。
- 可下钻：`performance_detail(ref)` 返回该实体全部字段与关联 insight。
- 可对比：`performance_diff(before, after)` 给出指标/资源/长任务/偏移的 delta 与证据 token。
- 诚实能力：不同后端能力不同，返回 `capabilities` 与 `partial`/diagnostics，不伪造缺失字段。

非目标（P0 不做，见 §10）：

- 不做完整 DevTools 火焰图/调用栈/trace 解析（P1）。
- 不做截图/视觉视图 `performance_view`（P1）。
- 不做 JS/CSS coverage、Lighthouse 全量审计、heap snapshot（P1/P2）。
- 不把原始 trace JSON 放入工具返回或上下文。

## 2. 采集机制

### 2.1 采集器

`performance_record` 注入一段只读 JS 采集器（`window.__selsnapPerf`）：

- `PerformanceObserver`（`buffered: true` 尽量开启）监听：
  - `longtask`：startTime、duration、attribution（name/entryType/containerType/containerSrc/containerId/containerName）
  - `layout-shift`：startTime、value、hadRecentInput、sources（node → 选择器、previousRect/currentRect）
  - `largest-contentful-paint`：取最大的 startTime、size、element 选择器、url
  - `paint`：first-paint / first-contentful-paint
  - `resource`：在 dump 时从 `performance.getEntriesByType("resource")` 汇总（不依赖 observer 缓冲）
  - `navigation`：dump 时取 `performance.getEntriesByType("navigation")[0]`
- 记录 `t0 = performance.now()`，dump 返回 `range_ms = performance.now() - t0`。

### 2.2 两种模式

- `mode="collect"`（默认）：向当前页面注入采集器，等待 `duration_ms` 后 dump；不导航。用于交互后或观察已加载页面。
  - 若当前页面已有采集器（例如上一次 collect 未清除），重新安装并重置缓冲。
- `mode="reload"`：先通过 CDP/Selenium `Page.addScriptToEvaluateOnNewDocument` 注册采集器（尽早监听），`reload` 后按 `wait_until` 等待（默认 `load`；允许 `load|domcontentloaded|networkidle|render|none`），再等待 `duration_ms`，dump，最后移除脚本注册。
  - 若当前后端不支持 `addScriptToEvaluateOnNewDocument`，降级为 reload 完成后注入并采集，`capabilities.early_injection=false`、`partial=true`。
- `duration_ms`：0.1..30 秒（默认 1000ms，`reload` 模式在页面等待完成后继续观察）；超过则 `invalid_argument`。

### 2.3 可选 CDP 指标

- 通过 `Performance.enable` + `Performance.getMetrics` 取（CDP 模式用 `page.send`；standard/uc 用 `driver.execute_cdp_cmd`，失败则忽略）：
  - `script_ms`（scriptDuration）、`layout_ms`（layoutDuration）、`recalc_style_ms`（recalcStyleDuration）、`task_ms`（taskDuration）
  - `js_heap_used_mb` / `js_heap_total_mb`、`nodes`、`documents`、`event_listeners`、`layout_count`、`recalc_style_count`
- 取不到时 `runtime_metrics={}`、`capabilities.cdp_metrics=false`，不报错。

## 3. Recording 数据模型

```json
{
  "recording_id": "r1",
  "created_at": "2026-12-24T...",
  "mode": "reload",
  "url": "https://...",
  "title": "...",
  "range_ms": 5520.0,
  "vitals": {
    "fcp_ms": 1240.0,
    "lcp_ms": 2480.0,
    "lcp_element": "img#hero.hero-img",
    "cls": 0.12,
    "ttfb_ms": 210.0,
    "dom_content_loaded_ms": 960.0,
    "load_ms": 4091.5
  },
  "runtime_metrics": {"script_ms": 2372.0, "nodes": 1800},
  "counts": {"long_tasks": 4, "resources": 52, "shifts": 3, "insights": 4},
  "long_tasks": [
    {"token": "t1", "start_ms": 2500.0, "dur_ms": 670.8, "blocking_ms": 620.8,
     "attribution": [{"name": "self", "container_type": "window", "container_src": "", "container_name": ""}]}
  ],
  "resources": [
    {"token": "n1", "url": "https://...", "domain": "www.bilibili.com", "initiator": "script",
     "start_ms": 250.0, "dur_ms": 2250.0, "transfer_kb": 1896.0, "encoded_kb": 1800.0,
     "decoded_kb": 5400.0, "third_party": false, "render_blocking": null}
  ],
  "shifts": [
    {"token": "l1", "start_ms": 2150.0, "score": 0.08, "had_recent_input": false,
     "sources": [{"element": "div#banner", "previous_rect": {"x": 0, "y": 0, "w": 100, "h": 50},
                  "current_rect": {"x": 0, "y": 60, "w": 100, "h": 50}}]}
  ],
  "insights": [
    {"token": "i1", "code": "long_tasks", "title": "Long main-thread tasks",
     "detail": "4 long tasks, total blocking 1240ms; top t1 (670.8ms).",
     "savings": null, "evidence": ["t1", "t2"]}
  ],
  "capabilities": {
    "longtask": true, "layout_shift": true, "lcp": true, "paint": true,
    "cdp_metrics": true, "early_injection": true, "partial": false
  },
  "truncated": {"long_tasks": false, "resources": false, "shifts": false},
  "diagnostics": []
}
```

字段约定：

- 时间单位均为 ms，数值保留 1 位小数；CLS 保留 3 位小数；大小单位 KB（`transferSize/1024`，保留 1 位）。
- `blocking_ms = max(0, dur_ms - 50)`（长任务按 50ms 阈值估算 blocking time）。
- 资源 domain 取 hostname；`third_party` 用可注册域（最后两级标签）与页面域比较；无法判断时为 `null`。
- `render_blocking` 仅当采集器拿到 `renderBlockingStatus` 时填写（`blocking`/`non-blocking`），否则 `null`。
- LCP/CLS 仅统计浏览器暴露的条目；`layout-shift` 标记 `hadRecentInput=true` 的条目不计入 `cls`，但在 shifts 明细中保留并标注（用于排查）。
- 所有字符串截断：URL 300 字符、name/element 选择器 200 字符、attribution 最多 8 条、sources 最多 5 条。
- 上限与截断：long_tasks 最多 200 条（按 duration 降序保留）；resources 最多 300 条（按 duration 降序保留）；shifts 最多 100 条（按 start 升序保留）；超出置对应 `truncated=true`。counts 为实际保留条数，`truncated` 表示是否丢弃过条目。
- 保留策略：每个 session/backend 仅保留最近 8 个 recording（内存中）；更老的 `recording_id` 返回 `recording_not_found`。

## 4. Token 与作用域

- token 前缀：长任务 `t1..`、资源 `n1..`、布局偏移 `l1..`、insight `i1..`。
- 分配顺序（稳定、可复现）：长任务按 `(-dur_ms, start_ms, attribution.container_src)`；资源按 `(-dur_ms, url)`；偏移按 `(start_ms, score)`；insight 按固定规则顺序。token 在 recording 构建时一次性分配，后续 `items/detail/diff/summary` 稳定引用。
- token 仅在所属 `recording_id` 内有效；`performance_detail` 找不到 ref 时返回 `stale_ref`（hint：重新调用 `performance_summary` 或 `performance_items`）。
- DOM 元素 ref（`eN`）与 recording token 无关；LCP/shift 的 `element` 字段是最佳努力得到的 CSS 选择器/描述，不自动映射成 DOM ref（需要时可 `query`/`snapshot` 对照）。

## 5. Insights（自动派生）

按固定顺序生成，每条 `{token, code, title, detail, savings, evidence}`：

1. `long_tasks`：存在 longtask 且总 blocking >= 50ms。detail 写数量、总 blocking、top token 与耗时；evidence 取 blocking 最高的至多 5 个 token。
2. `layout_shifts`：存在计入 CLS 的 shift。detail 写计入条数、CLS 合计、最大贡献 token 与元素；evidence 取 score 最高的至多 5 个 token。
3. `slow_resources`：存在 `dur_ms >= 100` 或 `transfer_kb >= 250` 的资源。detail 写 Top 3 资源（token、domain、dur、transfer）；evidence 取 Top 5 资源 token。
4. `third_party`：第三方资源总耗时 >= 100ms。detail 写第三方总 dur/transfer、Top 3 第三方资源 token/域名；evidence 取 Top 5 第三方 token。
5. `large_dom`：仅当 `runtime_metrics.nodes >= 1500`。detail 写 nodes 数与阈值；evidence 为空。

insights 是**确定性的文本摘要**，不依赖人工/模型判定；`performance_detail` 可对 `iN` 下钻。

## 6. 工具契约（P0）

所有工具返回 `{ok: true, session, ...}` 或结构化错误。只读类使用 `read` 权限；`performance_record` 使用 `write`（会注入脚本/可能 reload）。`recording_id` 省略时使用当前 session 最新 recording；没有 recording 返回 `recording_not_found`（hint：先调用 `performance_record`）。

### 6.1 `performance_record(session, mode="reload", duration_ms=1000, wait_until="load")`

- 参数校验：`mode in ("reload","collect")`；`duration_ms` 数字 100..30000（毫秒，传 0 以下/超过报错）；`wait_until in ("load","domcontentloaded","networkidle","render","none")`。
- 流程：采集器注入/早注入 →（reload 模式下 reload + wait_until）→ 等待 `duration_ms` → dump → 可选 CDP metrics → 分析成 recording → 存会话最近列表 → 返回：
  `{ok, session, recording_id, mode, url, title, range_ms, summary (compact text), vitals, runtime_metrics, counts, insights, capabilities, diagnostics}`
- 错误：reload 失败沿用 `navigation_failed`；采集器注入失败 `performance_failed`（附浏览器异常摘要）；等待 `wait_until` 超时（若 `wait_until != none`）仍继续采集并返回 `partial=true` + diagnostics，不硬失败（参考导航 partial 经验）。
- `performance_record` 不修改页面内容；`mode="reload"` 会刷新当前页（调用方需知情）。

### 6.2 `performance_summary(session, recording_id=None)`

返回：

- `recording_id`、`mode`、`url`、`title`、`created_at`、`range_ms`
- `summary`: 紧凑文本（见 §7），包含所有关键事实与 tokens
- `vitals`、`runtime_metrics`、`counts`、`capabilities`、`truncated`、`diagnostics`
- `top_long_tasks`: 最多 3 条 `{token,start_ms,dur_ms,blocking_ms,container_src}`（按 dur 降序）
- `top_resources`: 最多 3 条 `{token,url,domain,dur_ms,transfer_kb,third_party}`
- `shifts`: `{count, cls, items: 最多3条 {token,start_ms,score,had_recent_input,element}}`
- `insights`: 全部 insight `{token,code,title,detail,savings,evidence}`
- `hint`: 如何用 `performance_items/detail/diff` 下钻。

### 6.3 `performance_items(session, recording_id=None, kind="longtask", sort="duration", limit=20, min_ms=None, url_contains=None, third_party=None)`

- `kind in ("longtask","resource","shift","insight")`；`limit` 1..100；`sort in ("duration","start")`（insight 固定规则顺序）。
- 过滤：`min_ms` 对 longtask/resource 按 `dur_ms >= min_ms`；对 shift 按 `score*1000 >= min_ms`（用等效毫秒便于统一）；`url_contains` 仅 resource（大小写不敏感）；`third_party` 仅 resource（bool）。
- 返回 `{recording_id, kind, sort, limit, total_matched, count, truncated, items}`；item 至少包含 `token` 与关键字段（长任务：start/dur/blocking/container_src；资源：url/domain/dur/transfer_kb/third_party/initiator；偏移：start/score/had_recent_input/element；insight：code/title/detail/evidence）。
- 排序稳定：duration 降序（并列按 token 序号）；start 升序；insight 按 token 序号。`truncated = total_matched > count`。

### 6.4 `performance_detail(session, ref, recording_id=None)`

- `ref` 必须形如 `[t|n|l|i]<数字>`（允许 `[t12]` 方括号形式，内部规范化）。
- 返回 `{recording_id, token, kind, item, related_insights}`：
  - `kind="longtask"` → 完整 item（含 attribution、blocking_ms、end_ms、share_of_range）
  - `kind="resource"` → 完整 item（含 url、domain、initiator、start/dur、transfer/encoded/decoded KB、third_party、render_blocking、share_of_range）
  - `kind="shift"` → 完整 item（含 sources 列表、had_recent_input、score）
  - `kind="insight"` → 完整 insight（detail、savings、evidence），并附 evidence 对应条目摘要（最多 5 条）
- `related_insights`：evidence 包含该 ref 的 insight 列表（`{token,code,title}`）。
- 错误：未知 recording → `recording_not_found`；ref 不在该 recording → `stale_ref`（details 带 recording_id 与可用前缀/数量提示）；格式非法 → `invalid_argument`。

### 6.5 `performance_diff(session, before, after)`

- `before`/`after` 为 recording_id；缺省不补；不存在 → `recording_not_found`。
- 返回：
  ```
  {ok, session, before, after, changed,
   vitals: {fcp_ms:{before,after,delta}, lcp_ms:..., cls:..., ttfb_ms:..., load_ms:...},
   runtime_metrics: {metric:{before,after,delta}},
   long_tasks: {count:{before,after,delta}, total_ms:{...}, total_blocking_ms:{...}},
   resources: {count:{...}, total_transfer_kb:{...},
               regressions:[{url,before_token,after_token,delta_dur_ms,delta_transfer_kb}...],
               improvements:[...], added:[...], removed:[...]},
   shifts: {count:{...}, cls:{...}},
   insights: {added:[code...], removed:[code...]},
   summary: 紧凑文本}
  ```
- 资源匹配按 `url`；`regressions` 为 `delta_dur_ms > 0` 按 delta 降序（最多 5），`improvements` 为 `delta_dur_ms < 0` 按 delta 升序（最多 5），`added`/`removed` 各最多 5 条。
- `changed = 任一标量 delta 绝对值超过阈值（时间 1ms / CLS 0.001 / 大小 1KB）或资源/insight 集合有增删/变化`。
- 任一 recording 缺失该类数据时（capability 不支持）delta 字段为 `null`，summary 里标注 `n/a`。

## 7. Summary 文本格式（示例）

```text
recording r1 [reload] https://www.bilibili.com/ (range=5520ms)
vitals: fcp=1240ms lcp=2480ms element="img#hero" cls=0.12 ttfb=210ms dcl=960ms load=4091.5ms
runtime: script=2372ms layout=166ms recalc=66ms task=3356ms nodes=1800 listeners=420 heap=48.2MB
long tasks: count=4 total=1240ms blocking=1040ms top=[t1] 670.8ms src=self
resources: count=52 total=4210KB third_party=1120KB(27%)
top resources: [n1] 670.8ms/1896KB hdslb.com; [n2] ...
shifts: count=3 cls=0.12 top=[l1] 0.08 element="div#banner" (Web font swap)
insights:
  [i1] Long main-thread tasks: 4 long tasks, total blocking 1240ms; top t1 (670.8ms).
  [i2] Layout shifts: ...
capabilities: early_injection=on early=on cdp_metrics=on partial=off
```

- 文本行使用固定标签与 `token`；无数据时写 `n/a`；所有数值来自 recording，不在渲染时重新计算。
- `performance_summary` 的 `summary` 字段与 `performance_record` 返回的 `summary` 完全一致（同一 renderer）。

## 8. 错误与诊断

- 新增错误码：`recording_not_found`（recording_id 不存在或已被淘汰）、`performance_failed`（采集器注入/分析失败）、`recording_limit` 不需要（超限淘汰最旧）。
- 复用错误码：`invalid_argument`、`stale_ref`、`navigation_failed`、`internal_error`、`dialog_open`（reload 时若有未处理对话框）。
- `diagnostics` 是字符串列表（去重，最多 10 条），可能包含：`early_injection_unavailable`、`cdp_metrics_unavailable`、`no_longtask_support`、`no_layout_shift_support`、`no_lcp_support`、`wait_until_timeout`、`collector_reset`、`dom_truncated` 等。
- `capabilities.partial = true` 当任一关键能力缺失或 `wait_until` 超时。

## 9. 后端与实现位置

- 新模块 `src/selsnap/performance.py`：
  - `COLLECTOR_JS`（注入采集器；返回 `{...}`，可重复执行）
  - `analyze(raw: dict, *, mode: str, recording_id: str, now: str) -> dict`：纯函数，构造 §3 recording、分配 token、生成 insights、截断/诊断
  - `render_summary(rec) -> str`
  - `items(rec, ...)`, `detail(rec, ref)`, `diff(rec_a, rec_b)`
- `src/selsnap/backend.py` 增加：
  - `self._performance_recordings: OrderedDict[str, dict]`、`self._perf_seq`、`self._perf_active`、`self._perf_script_id`
  - `performance_record(mode, duration_ms, wait_until) -> dict`：注入/注册脚本、reload（`self.reload()` + `wait_until`）、等待、dump、可选 CDP metrics、调用 `performance.analyze`、保存并返回 recording
  - `_perf_register_new_document(js) -> id | None` / `_perf_remove_new_document(id)`（CDP `page.send` / Selenium `execute_cdp_cmd`）
  - `_perf_cdp_metrics() -> dict`（`Performance.enable` + `getMetrics`；CDP 与 standard 分别实现，失败返回 `{}`）
  - 存储上限 8（淘汰最旧）；`performance_get(recording_id=None)`（缺省最新；不存在抛 `ToolError("recording_not_found")`）
- `src/selsnap/server.py`：注册 5 个 `@_tool()` 工具；`performance_record` 经 `_action`/actor write，其余经 `_guarded` + `get(actor,"read")`；参数校验在 server 层做，业务在 backend/performance。
- `src/selsnap/config.py`：不新增必需 CLI；可选后续 `--perf-retention`（P1）。P0 使用固定常量（保留 8 个 recording，上限 200/300/100）。

## 10. P1 / P2 路线（P1 部分已实现）

- **P1**
  - `performance_view(session, recording_id=None, style="llm"|"devtools")`（**已实现**）：从 recording 生成 LLM 优化布局图（MCP image + token 图例/摘要）；`style="devtools"` 为深色时间线风格。按实验结论，图只作模式识别补充，不替代 summary 数值。
  - `network_timing(session, recording_id=None, url_contains=None, limit=20, sort="duration"|"start"|"wait"|"download", min_ms=None, third_party=None)`（**已实现**）：资源时间分解（DNS/connect/TLS/等待 TTFB/下载 + protocol/delivery_type）。采集器已扩展这些字段，`performance_detail(nX)` 也会返回完整字段。
  - `performance_trace(session, mode="reload"|"collect", duration_ms=1000, wait_until="load")`（**已实现，CDP-only**）：CDP Tracing 原始 trace 落 artifact，返回路径/hash/大小 + `event_count`/`top_events` 摘要；长任务到调用栈的映射仍待后续。
  - `coverage(session, kind="js"|"css", duration_ms=500, wait_until="load")`（**已实现**）：刷新页面后测量未使用字节/token（JS 用 Profiler precise coverage + Debugger.getScriptSource；CSS 用 CSS rule usage + getStyleSheetText）。
  - `performance_start(session)` / `performance_stop(session)`（**已实现**）：交互式录制，记录操作序列期间的 collector 数据；`stop` 产出 mode="interactive" 的 recording，runtime 累计指标为相对 start 的增量。
- **P1 增补（Electron）**：`coverage` 支持 `file://` JS 与 stylesheet URL；`performance_cold_start(session, executable, args=..., trace=True, keep_open=False)` 启动应用并采集首次文档（buffered vitals/navigation/resources + CDP metrics）与 Chromium `--trace-startup` artifact；trace 解析 `blink.user_timing` 的 navigationStart/DCL/load 与主线程 ≥50ms RunTask（含 EvaluateScript/Layout 归因）作为启动期长任务。
- **P2**：`memory_snapshot`、`audit`（Lighthouse 子集）、`frame_snapshot`（iframe）、trace 调用栈映射。
- 注：P1 的 trace/图仍遵守“文本事实 + token 为准、artifact 落盘、不把原始 trace 塞上下文”的原则。

## 10.1 P1 已实现工具契约（2026-12-24 追加）

### `performance_view(session, recording_id=None, style="llm")`

- 返回 MCP `ImageContent`（PNG）+ 文本 JSON `meta`；`meta` 含 `recording_id/style/width/height/bytes/sha256/summary/legend/note`。
- `legend` 列出图中展示的长任务/资源/偏移/insight token 与关键数值；`summary` 与 `performance_summary` 同一 renderer。
- 图包含：header（title/url/range/vitals chips/runtime）、长任务条形（llm 按耗时降序 / devtools 按时间）、Top 资源表、布局偏移、insights、footer。
- 错误：`recording_not_found`、`invalid_argument`（style）；与 screenshot 一样返回 `CallToolResult(is_error=True)`。

### `network_timing(session, recording_id=None, url_contains=None, limit=20, sort="duration", min_ms=None, third_party=None)`

- 基于 recording 的 `resources`（由 PerformanceResourceTiming 采集，已扩展 `dns_ms/connect_ms/tls_ms/wait_ms/download_ms/protocol/delivery_type`）。
- 返回 `{sort, limit, total_matched, count, truncated, items}`；item 字段：`token,url,domain,initiator,start_ms,dur_ms,transfer_kb,encoded_kb,decoded_kb,third_party,render_blocking,dns_ms,connect_ms,tls_ms,wait_ms,download_ms,protocol,delivery_type`。
- 跨域且无 `Timing-Allow-Origin` 时部分 timing 字段可能为 0；`transferSize` 同理；这是浏览器限制，返回中保持真实 0 值，不伪造。
- 错误：`invalid_argument`、`recording_not_found`。

### `coverage(session, kind="js"|"css", duration_ms=500, wait_until="load")`（P1 已实现）

- 会刷新当前页面：先启用 Profiler/Debugger（JS）或 CSS rule usage（CSS），reload + wait_until + 观察 `duration_ms`（0..30000）后采集。
- 返回 `{kind, totals:{count,total_kb,used_kb,unused_kb,unused_pct}, count, total_items, truncated, items:[{token,id,url,total_kb,used_kb,unused_kb,unused_pct}], wait_until, duration_ms, diagnostics}`；token 为本次 coverage 结果内的 `sN`。
- JS：统计 `http://`、`https://`、`file://` 与 inline 脚本（最多 120 个；其它 scheme 如 `chrome-extension://` 忽略）；使用覆盖率区间的“最内层 count”计算 used/unused，字节数按源码 UTF-8 大小比例估算；未执行函数计为 unused。
- CSS：按 styleSheetId 分组（最多 80 个样式表）；CDP 模式下通过 `CSS.StyleSheetAdded` 的 header 补齐 `url`（如 `file:///.../style.css`，inline 样式表标为 `(inline)`），standard/uc 分支 url 仍可能为 null。
- 限制/诊断：`coverage_script_limit`、`coverage_stylesheet_limit`、`coverage_script_source_unavailable`、`coverage_script_source_partial`、`coverage_no_scripts`、`wait_until_timeout`。

### `performance_cold_start(session, executable, args=None, cwd=None, env=None, target_url_contains=None, target_title_contains=None, wait_until="load", duration_ms=1500, trace=True, keep_open=False)`（P1 Electron 增补）

- 仅支持 cdp 模式；session 必须是新会话名；selsnap 以 `[executable, --remote-debugging-port=<free port>, (*trace-startup flags), *args]` 启动应用，等待 `/json/version` 与匹配 page 目标后附加，不依赖外部预先启动。
- `trace=True` 时追加 `--trace-startup --trace-startup-file=<artifact> --trace-startup-duration=<ceil((duration_ms+1500)/1000)s> --trace-startup-format=json`；trace 从进程启动开始，写入 artifact 后返回 `{available, format, event_count, truncated, top_events, timeline, artifact:{path,bytes,sha256}, duration_s}`。
- `trace.timeline`：`{available, document_url, renderer_pid/tid, dom_content_loaded_ms, load_ms, long_task_count, long_tasks_truncated, long_tasks:[{start_ms,dur_ms,blocking_ms,attribution:[{name,dur_ms}]}]}`；长任务取自主线程 `ThreadControllerImpl::RunTask`（dur≥50ms，blocking=dur-50），与页面侧 buffered 数据互补。
- 返回：`{ok, session, keep_open, session_closed?, ...performance_summary_payload(recording), cold_start:{launch, timings:{spawn_to_cdp_ready_ms,spawn_to_target_ready_ms,spawn_to_attached_ms,spawn_to_load_ready_ms,spawn_to_collected_ms}, trace, diagnostics, note}}`；recording mode=`cold_start`，可从 `performance_items/detail/summary` 下钻（keep_open 时）。
- 诊断：`startup_trace_enabled_overhead`、`startup_trace_unavailable`、`attached_after_document_complete`、`paint_timing_unavailable`、`wait_until_timeout`、`collector_attached_after_document_complete`；页面 buffered 数据在 attach 过晚或 Electron 不提供 paint 条目时可能缺失，不伪造。
- 生命周期：`launch_info.owned_process=True`；`keep_open=False`（默认）采集后自动 `session_close` 并结束自有进程/进程树；`keep_open=True` 保留会话供 snapshot/coverage 等后续操作，`session_close` 时结束进程。冷启动会话占用浏览器池许可，但不占用 profile，也不随空闲挂起；应用在就绪前退出、端口超时或目标缺失返回 `cdp_launch_failed` / `cdp_target_not_found` 并清理进程。

### `performance_start(session)` / `performance_stop(session)`（P1 已实现）

- `performance_start`：write 权限；要求当前页面已加载；注入 collector（并注册新文档早注入，SPA 硬导航后仍可工作但会丢失跳转前事件）、记录 CDP metrics 基线；已有进行中的采集或 `performance_record` 正在使用时报 `invalid_argument`。
- `performance_stop`：返回与 `performance_record` 相同的 summary payload；recording `mode="interactive"`；`script_ms/layout_ms/recalc_style_ms/task_ms/layout_count/recalc_style_count` 为相对 start 的增量（`diagnostics` 含 `metrics_are_deltas_since_start`）；`performance_record` 在有进行中的交互采集时报 `invalid_argument`。
- 错误：未 start 就 stop → `invalid_argument`；页面已跳转/关闭导致 collector 丢失 → `performance_failed`。

### `performance_trace(session, mode="reload"|"collect", duration_ms=1000, wait_until="load")`（P1 已实现，CDP-only）

- 非 cdp 会话返回 `unsupported_action`（hint：`session_escalate(session, mode="cdp")`）。
- CDP Tracing categories=`devtools.timeline,v8.execute,loading,blink.user_timing`，transfer_mode=ReportEvents；最多保留 400000 个事件（超出 `truncated=true`），等待 `TracingComplete` 最多 10s（`complete` 字段表示是否收到）。
- 原始事件写入 artifact JSON（通过 `_artifact_file` 生成路径），不进入上下文；返回 `{mode, wait_until, duration_ms, wait_timed_out, complete, truncated, event_count, top_events:[{name,count,total_dur_ms}...最多10], artifact:{path,bytes,sha256}, hint}`。
- 当前不提供长任务 token `[tN]` 到调用栈的映射，列在 P2。

## 11. 验收标准（P0）

1. 5 个工具完成并注册到 MCP；参数校验与错误符合 §6/§8。
2. 单元测试（无浏览器）：`analyze` 对构造 raw 数据生成正确 vitals/长任务/资源/偏移/insights/tokens/截断；`render_summary`/`items`/`detail`/`diff` 与边界（空数据、缺失 capability、未知 ref/recording）；backend `performance_record` 可用 fake driver 验证注入/reload/dump/清理与保留策略。
3. 真实浏览器冒烟（可选运行）：本地测试页包含长任务（`while` 忙等 >50ms）、大量/慢资源、布局偏移（动态插入 banner）、FCP/LCP；standard 与 cdp 模式各跑一次，验证 `performance_record(mode=reload/collect)`、summary/items/detail/diff、capabilities/partial 字段合理。
4. 不出现把原始 trace/大数组直接塞进 summary 的回归；所有 items 有 limit/truncated；token 在 recording 内稳定，跨 recording 不复用。
5. README 工具表与 `docs/architecture.md` 更新，pytest 全绿。
