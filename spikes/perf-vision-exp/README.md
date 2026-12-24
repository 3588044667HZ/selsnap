# perf-vision-exp

对照实验脚手架：**同信息量**下，纯文本 vs 文字+图（人类 DevTools 风格视图 vs LLM 优化视图）对 LLM 性能分析推理的影响。

> 状态：harness 已可用并通过 mock 端到端验证；**尚未跑真实 VLM**（需要模型/API key）。

## 实验问题

固定同一份 trace 事实，只改变信息的**呈现形式**：

| 臂 | 内容 |
|---|---|
| `T` | 纯文本：overview 文本（全部事实）+ 可下钻 `CALL detail <task_token>` 获取调用链文本 |
| `I_H` | 同 `T` 的文本 + **人类 DevTools 风格**总览图；下钻返回同 `T` 的文本 + 人类风格调用链放大图 |
| `I_L` | 同 `T` 的文本 + **LLM 优化**总览图；下钻返回同 `T` 的文本 + LLM 优化调用链放大图 |

- 文本与图片的**事实集合完全一致**：由 `perfvision/facts.py` 的 canonical facts 定义，`perfvision/ledger.py` 校验每个臂/每个 scope 的 `facts_shown == expected_ids`。
- 三臂使用同一套 `CALL detail` 下钻协议和同一套题集；`T` 与 `I_H`/`I_L` 的文本完全相同，只差图片；`I_H` 与 `I_L` 只差图片布局。
- 图片不添加 facts 之外的答案提示（如 "biggest bottleneck" 之类结论）。

## Canonical trace

`build_bilibili_like()`（`perfvision/model.py`）按用户提供的 B 站 DevTools Performance 截图构造的合成 trace，内部完全自洽：

- 15 个顶层任务、30 个任务节点（token `t1..t30`），可下钻调用链
- 范围 5520ms；category 汇总：script 2372 / system 742 / render 166 / load 40 / paint 36 / message 0（与截图一致）
- source 归因：unattributed 1832.1ms/284kB、hdslb.com 670.8ms/2016kB、Jiffy Reader 524.4ms、SnapWC 178.6ms、Wappalyzer 88.6ms、Zotero Connector 61.5ms（扩展合计 853.1ms）
  - 注：截图里未属性化为 1755.9ms；为了让总耗时与 category 汇总严格闭合，fixture 调整为 1832.1ms
- 3 个资源（`n1..n3`）、2 次 layout shift（`l1/l2`，CLS 0.12）、2 个元素（`e1/e2`）、4 条 insights（`i1..i4`，`insights_total=16`）
- LCP 2480ms / element `e1`，FCP 1240ms，DCL 960ms，load 4091.5ms

一个 canonical trace 的全部事实：**45 条 overview facts**；每个 task token 对应一个 detail scope（30 个）。

## 两种图片风格

- **人类风格（`I_H`）**：深色 DevTools-like 面板，约 1680×1100。顶部时间线 + FCP/DCL/LCP/Load 标记 + 按时间排序的顶层任务条，底部 Summary / Source groups / Resources / Layout shifts / Insights 面板（小字号、密排）。下钻图为嵌套火焰条 + 调用链事实表。
- **LLM 优化（`I_L`）**：浅色高对比，约 1760×1530。大字号（主行 ≥16px）、按耗时降序的 Top tasks 表/条形（token、名称、dur、start、category、source 直标），独立摘要/分组/资源/偏移/insight 区块，底部紧凑时间线；下钻图为大字号缩进树/条形。
- 两图都覆盖**同一组 facts**，视觉差异只在布局/排序/字号/信息密度（由 `validate_ledger` 强制校验）。

## 题集与协议

14 题（`perfvision/questions.py`，ground truth 由 trace 程序化计算）：

- 概览类：最长顶层任务 token/耗时、script 总耗时、扩展总耗时、非扩展最大 source 分组、最大资源 token/大小、CLS 合计、LCP 时间/元素 token、Legacy JS 节省量
- 下钻类：`q11`（t21 最长子任务）、`q12`（t25 子任务按耗时降序）、`q13`（t10 最短子任务）——需要 `CALL detail <token>` 获取调用链

模型协议（system prompt 已内置）：

```text
需要查看某个任务的调用子树时，单独输出一行：CALL detail t21   （最多 3 次）
最终答案单独输出一行：ANSWER: <答案>
```

回答格式：数值题只给数字（可带 ms/kB 单位）；token 题给 `t21`/`n2`/`e1`；列表用逗号分隔；文本题给分组名。评分在 `perfvision/scoring.py`，数值题有容差。

## 运行

在 `F:\selsnap` 下：

```powershell
.venv\Scripts\python.exe -m pytest spikes\perf-vision-exp\tests -q
```

在 `F:\selsnap\spikes\perf-vision-exp` 下：

```powershell
# 生成 trace/questions/两张 overview 图 + 信息账本校验
..\..\.venv\Scripts\python.exe -m perfvision.runner generate --out out

# 只做信息账本校验（overview 三臂 + 文本 detail ×30 + 图片 detail ×60）
..\..\.venv\Scripts\python.exe -m perfvision.runner validate --out out

# Mock 端到端演练（不调用真实模型，验证多轮下钻/评分/汇总链路）
..\..\.venv\Scripts\python.exe -m perfvision.runner run --out out --provider mock --repeats 2
```

真实模型（OpenAI 兼容接口；`requests` 会自动读取 `HTTPS_PROXY`/`HTTP_PROXY`）：

```powershell
$env:OPENAI_API_KEY = "..."
$env:OPENAI_BASE_URL = "https://api.openai.com/v1"   # 或任意兼容端点
$env:HTTPS_PROXY = "http://127.0.0.1:10808"          # 如需代理
..\..\.venv\Scripts\python.exe -m perfvision.runner run --out out --provider openai --model gpt-4.1 --repeats 5
```

产物（`out/` 已 gitignore）：

- `trace.json`、`questions.json`
- `overview_ih.png`、`overview_il.png`
- `ledger_report.json`
- `results/<run_id>.jsonl`（每个 trial 一行）
- `results/<run_id>.summary.json` / `.summary.md`（各臂准确率、平均 tokens/延迟/轮次/下钻次数、每题×臂准确率、I_H-T / I_L-T / I_L-I_H 配对差）

## 当前验证结果

- `pytest spikes/perf-vision-exp/tests`：**44 passed**
  - 核心：fixture 内部一致性、token/调用链、facts/ledger、ground truth
  - 渲染：全部臂/scope 的 `facts_shown` 严格相等、30 个 detail scope × 两风格可渲染
  - runner：评分、Mock 多轮下钻端到端、OpenAI provider 缺 key/错误处理
- `generate/validate`：信息账本通过（overview 臂 3、图片 2、文本 detail 30、图片 detail 60；45 facts / 30 tokens）
- `run --provider mock --repeats 2`：84 trials 全链路跑通（mock 全对是预期，不是实验结果）
- 真实 VLM 尚未跑：需要提供可用视觉模型/API key；建议至少 2 个视觉模型 + 1 个纯文本模型，`--repeats 5`，再统计。

## Agent-as-subject pilot（已完成）

为验证 harness 并先拿一轮真实受试数据，把 **dispatch 子代理当受试者**跑了一轮 pilot（同一底层模型，不是多模型 benchmark）：

- 规模：6 题（`q01/q02/q04/q06/q11/q12`）× 3 臂 × 2 次重复 = **36 trials**
- 方法：`scripts/prepare_agent_trials.py` 生成匿名 trial 目录（temp 下，不含 ground truth，arm-blind 编号，材料只有 `overview.txt`、`view.png`、`details/*`、`prompt.txt`）；子代理只能读自己的目录，自行看图、按需读 detail，写回 `answer.json`
- 合规：图片臂看图 **24/24**；T 臂无图 0 误报；detail 只被用在 q11/q12 共 12 次，token 全部正确（q11→t21、q12→t25）；0 个缺失/错误答案
- 结果：`scripts/collect_agent_trials.py` 用同一评分器汇总，三臂准确率均为 **100%（12/12）**

| arm | n | correct | accuracy | image viewed |
|---|---:|---:|---:|---:|
| T | 12 | 12 | 100% | - |
| I_H | 12 | 12 | 100% | 12/12 |
| I_L | 12 | 12 | 100% | 12/12 |

**结论：天花板效应，本轮没有区分度。** 当纯文本臂已经给出 45 条显式事实（含 dur/start/source），这些 lookup/简单聚合题对该模型太容易；图没有提升准确率。这与文献中“完整表格基本消除图像收益”的发现一致。本轮验证了 harness、等信息账本、下钻协议与合规性；下一轮需要更难/更大的任务才能测出图的价值：

1. 放大 trace（100+ 顶层任务 / 500+ 事件）让文本显著变长、扫描成本上升；问题改为 Top-K、时间重叠、最长空档、嵌套深度、跨 source/insight/shift 多跳计算
2. 记录每 trial 的 token 用量（子代理没有逐 trial usage；真实模型应走 `provider openai` runner 的 usage 字段）
3. 增加锚点臂（full text table / image-only / text-as-image）与视觉/空间类问题

结果文件：`out/agent_trials_results.md`、`out/agent_trials_results.json`（`out/` 已 gitignore）。

## Round 2: long_session pilot（已完成）

为打破 Round 1 的天花板，新增 `build_long_session()`（`perfvision/model.py`）与 8 道难题（`build_hard_questions()`）：

- Trace：**45 个顶层任务 / 89 个节点 / 83 条 overview facts**；range 13600ms；script 6720 / system 1600 / render 820 / load 105 / paint 228；hdslb.com 2010ms，扩展合计 1660ms（Jiffy 840 / SnapWC 400 / Wappalyzer 235 / Zotero 185）；8 个资源、4 次 layout shift（CLS 0.21）、5 条 insights
- 图：人类风格 1680×1910，LLM 优化 1760×2752（按耗时降序 45 行 + 面板 + 时间线）；信息账本校验：overview 3 臂、图片 2、文本 detail 89、图片 detail 178，全部一致
- 题目：top-3 token 排序（多 token 列表）、最长任务耗时、top-3 耗时合计、扩展总耗时、**最长空闲间隔（相邻任务 start/end 差值）**、耗时 ≥300ms 的任务计数、call-chain 子任务最长（下钻 t21）、子任务耗时降序（下钻 t60）
- 受试：子代理，8 题 × 3 臂 × 2 次重复 = **48 trials**；合规：图片臂看图 32/32，T 臂 0 误报；下钻仅发生在 h07/h08（含 1 次 h02 额外下钻），token 全部正确；0 答案错误
- 结果：三臂仍全部 **100%（16/16）**

| arm | n | correct | accuracy | image viewed |
|---|---:|---:|---:|---:|
| T | 16 | 16 | 100% | - |
| I_H | 16 | 16 | 100% | 16/16 |
| I_L | 16 | 16 | 100% | 16/16 |

**结论：仍是天花板，但信息很有价值。**

- 对“信息完全显式、可计算”的题，子代理从结构化文本（甚至 45 行）也能稳定完成计数/求和/最长空档/Top-K；图像布局没有带来准确率收益。
- 当前设计里 `I_H/I_L` = 同一份完整文本 + 图，因此图是**冗余通道**：准确率相同的情况下反而多花视觉 token（真实 API 才会体现用量；子代理无逐 trial usage）。
- 下钻协议和账本在更大 trace 上继续工作正常，问题不在 harness。

**下一轮（要有区分度）应改设计而不是只加题：**

1. **等信息 ≠ 相同初始文本**：`T` 给完整事实/下钻；`I` 只给 token 索引（不给全部事实文本）+ 图 + 相同下钻工具，让图承担初始信息呈现；或加 `image-only` 臂。这样才是在比较“信息形式”，而不是“文本 vs 文本+冗余图”。
2. 用真实 VLM API 跑 `provider openai`，记录 text/visual tokens、延迟，比较 accuracy@matched-token；子代理实验只适合验证协议。
3. 规模再上一个量级（100+ 顶层任务 / 500+ 节点）需要多图分页/tiling，否则整图被视觉编码器缩放；同时测单图 vs 分页。
4. 增加真正的视觉/空间/模式题（如异常模式、区域定位、变化趋势）与开放题（rubric 评分），而不是全部可被文本直接算出的数值题。

Round 2 结果文件：`out/agent_trials_results_long_session.md` / `.json`。

## Round 3: index_text + image / image-only pilot（已完成，首次有区分度）

改动：不再让图片臂携带完整事实文本。`prepare_agent_trials.py --trace long_session --design index_image`：

- 5 臂：
  - `T`：完整结构化文本 overview + 下钻
  - `I_H` / `I_L`：**只有 token 索引文本**（仅 token 列表，无名称/耗时/来源等事实）+ 人类/LLM 优化图 + 相同下钻
  - `H_only` / `L_only`：纯图（无 overview.txt）+ 相同下钻
- 6 题 × 5 臂 × 2 重复 = **60 trials**：h01 top-3 token、h03 top-3 耗时合计、h04 扩展总耗时、h05 最长空闲间隔、h06 ≥300ms 计数、h08 下钻 hdslb A 子任务排序
- 图片臂 48/48 看了图；T 臂无图 0 误报；下钻 11 次（h08 ×10 + 一次 h04 额外下钻），token 正确；0 缺失答案
- 注：t032 曾因操作者路径笔误跑到旧目录，已单独重跑并覆盖

| arm | n | correct | accuracy | 看图合规 |
|---|---:|---:|---:|---:|
| T | 12 | 12 | 100% | - |
| I_H | 12 | 10 | 83.3% | 12/12 |
| I_L | 12 | 11 | 91.7% | 12/12 |
| H_only | 12 | 10 | 83.3% | 12/12 |
| L_only | 12 | 10 | 83.3% | 12/12 |

**按题看：唯一有差异的是 h05（最长空闲间隔）**

| question | T | I_H | I_L | H_only | L_only |
|---|---:|---:|---:|---:|---:|
| h01 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 |
| h03 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 |
| h04 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 |
| h05 | **2/2** | 0/2 | 1/2 | 0/2 | 0/2 |
| h06 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 |
| h08 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 |

- 全部 7 个错误都集中在 h05；图片臂给出 250 / 260 / 280 / 568 / 261，正确值 240ms（容差 0.5）——即从图中读取数值后做**跨 45 个任务的时间差计算**容易出错
- 其他题（Top-3、求和、扩展合计、计数、下钻）图片臂全对：图像里的排序表/汇总面板足以支撑 lookup 和简单聚合
- `I_L` 比 `I_H` 多对 1 题（都在 h05），但每格 n=2，只能算**方向性信号**，不能宣称 LLM 布局显著优于人类布局

**结论：** 当初始化信息由图片承担时，模型对“查找/聚合/排序”仍可靠，但在“精确时序推导”（最长空闲间隔）上明显弱于完整文本；这符合“文字给精确计算、图像给结构与模式”的假设。下一轮应把 h05 类题扩到多题、每格 repeats≥5，并加重叠/时长差/区间查询题，才能验证 I_H vs I_L 的真实差异；同时用真实 API 测 token 成本。

Round 3 结果文件：`out/agent_trials_results_round3.md` / `.json`；脚本参数：`--design index_image`。

## Round 4: temporal stress（已完成，最强区分度）

设计：3 臂（`T` / `I_H` / `I_L`）× 5 道时序计算题 × **5 次重复** = 75 trials；仍用 `long_session` + `index_image`（T 完整文本；I 仅 token 索引 + 图 + 下钻）。

题目（全部 number，容差 0.5–1.0）：`r01` 最长空闲间隔（240ms）、`r02` 第二长空闲间隔（210ms）、`r03` 所有空闲间隔合计（3950ms）、`r04` 空闲间隔 ≥200ms 的个数（4）、`r05` start 在 [5000,9000] 区间的任务 dur 合计（2710ms）。

| arm | n | correct | accuracy | 看图合规 |
|---|---:|---:|---:|---:|
| T | 25 | 25 | **100%** | - |
| I_H | 25 | 10 | **40.0%** | 25/25 |
| I_L | 25 | 13 | **52.0%** | 25/25 |

**按题：**

| question | T | I_H | I_L |
|---|---:|---:|---:|
| r01 最长间隔 | 5/5 | 2/5 | 3/5 |
| r02 第二长间隔 | 5/5 | 0/5 | 3/5 |
| r03 间隔合计 | 5/5 | 2/5 | 3/5 |
| r04 ≥200ms 个数 | 5/5 | 2/5 | 0/5 |
| r05 区间耗时合计 | 5/5 | 4/5 | 4/5 |

- 27 个错误全在图片臂；多为“近似但超容差”的误读，例如 r01 答 250/261/560、r02 答 200/240/250、r03 答 3930/3943/3948/3952/3970、r04 答 2/5/6、r05 答 2690/2720
- Fisher 精确检验：T vs 两图像臂合计（25/25 vs 23/50）**p ≈ 1.1e-6**，差异显著
- I_L vs I_H（13/25 vs 10/25）p ≈ 0.57，**不显著**；分题也只看到方向性差异（r02: 3/5 vs 0/5, p≈0.17；r04: 0/5 vs 2/5, p≈0.44）。I_L 在“找第二长间隔”更好，I_H 在“数 ≥200ms 的间隔个数”更好，不能宣称 LLM 布局整体更优
- 结论：**精确时序/数值推导上，完整结构化文本显著优于图像**；图像适合查找、排序、聚合等“读表”任务，但对“跨多行做差值/求和/计数”不可靠——即使是 LLM 优化的表格+时间线，模型也容易给出近似值。若要图像承担这类任务，需要把派生量（每条 gap 数值）也画出来（并同步加入文本事实，保持等信息），否则图像臂在信息可推导性上实际弱于文本臂。

Round 4 结果文件：`out/agent_trials_results_round4.md` / `.json`；`--suite temporal`（`perfvision/questions.py: build_temporal_questions`）。

## 已知边界与下一步

- 当前 `human` 视图为**静态渲染**的 DevTools 风格（为满足同信息量，所有 hover 才有的细节都静态标注在面板里）；不是 Chrome 原始截图的像素级复刻。
- 两图的像素/视觉 token 预算尚未严格对齐：`I_L` 画布更高（1760×1530 vs 1680×1100）以保持主行 ≥16px。pilot 先看方向；正式实验应增加“同分辨率/同视觉 token 预算”的对照臂，或至少把视觉 token 计入 total tokens 比较。
- 当前只有 1 个合成 trace；pilot 之后应增加 2–3 个不同形态的真实 trace（纯计算、网络受限、长列表/滚动），并加入更多“视觉/空间类”问题（最宽块、深度、重叠、顺序）。
- 可选锚点臂（下一轮）：`full text table`（完整表格文本）、`image-only`、`text-as-image`（ICPE 2026 发现渲染形式本身是变量）。
- 分析层：当前 summary 给出准确率/配对差；正式实验可加 paired bootstrap / mixed-effects 置信区间与错误类型分类（数值误读 vs 层级/标签绑定错误）。
- 真实模型运行后，把结果（summary.json/md）保存到 `out/results/` 并决定是否要把胜出的视图固化到 selsnap 的 performance 工具。

## 文件

```text
spikes/perf-vision-exp/
├─ README.md
├─ INTERFACES.md
├─ conftest.py
├─ perfvision/
│  ├─ model.py        # canonical trace + fixture + JSON
│  ├─ facts.py        # 45 overview facts / detail facts
│  ├─ ledger.py       # 等量信息校验
│  ├─ questions.py    # 14 题 + ground truth
│  ├─ render.py       # 文本/人类图/LLM 图 + 下钻渲染
│  ├─ scoring.py      # 答案解析与评分
│  ├─ provider.py     # MockProvider / OpenAICompatibleProvider
│  └─ runner.py       # generate / validate / run CLI
├─ tests/
└─ out/               # 生成物（gitignore）
```
