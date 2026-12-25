# selsnap

**Semantic, token-efficient Selenium MCP for agent teams**

`sel` + `snap` = Selenium + semantic snapshot

![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![MCP](https://img.shields.io/badge/MCP-streamable%20HTTP-7c3aed)
![Browser](https://img.shields.io/badge/browser-SeleniumBase%204.56-43b02a)
![Status](https://img.shields.io/badge/status-M3--partial-yellow)
![License](https://img.shields.io/badge/license-MIT-green)

selsnap 把 SeleniumBase 浏览器自动化包装成 MCP 服务。agent 不需要读原始 HTML 或截图，而是拿到一份裁剪后的**语义文本快照**：每个可交互元素带稳定 `ref`，页面带 `doc_id`，导航后自动返回快照。

> 状态：**M3 进行中（dev tools 第三批）**：渲染等待、元素信息、selector/text 查询、条件等待、截图增强、console/network 日志、受控 js_eval、history/viewport、profile、extract、上传下载、tabs、cookies、wait_for_response、PDF 已可用；DOM 兜底快照、受控表单 fill/form_state、导航 partial、CDP 响应体采集、auto_dialog、performance P0+P1（record/summary/items/detail/diff/view/network_timing/coverage/start/stop/trace）、附加已有 CDP/Electron 目标（`cdp_url`）、启动 Electron 冷启动采集（`performance_cold_start`，含 `--trace-startup` trace 与 `file://` coverage）已加入；iframe/shadow 完善、CAPTCHA、超时重启与 MCP resources 仍在路线图中，暂不适合生产环境。

## 为什么是 selsnap

- **省 token**：快照默认限制 800 个节点 / 16000 字符，只保留标题、地标、链接、表单、按钮等有意义内容。
- **可操作**：元素带稳定引用 `[e12]`，同一文档内跨快照复用；ref 编号按会话跨文档单调递增，导航后旧 ref 不会误命中新元素。
- **动作自带观测**：`click` / `type` / `select` / `press` / `hover` / `scroll` 会等待页面稳定（settle），默认只返回变更行与新 ref，变化过大或导航时自动返回完整快照。
- **团队可控**：会话默认私有；owner 可 `read` / `write` / `revoke` 共享并设置 TTL；Bearer token 映射到 agent 身份；JSONL 审计记录身份、owner、工具与耗时。
- **AI 调试友好**：`navigate`/`screenshot` 默认等待首屏渲染；`element_info` 查 rect/computed style/祖先链；`query` 支持 CSS/XPath 并返回临时 ref；`wait_for` 支持 text/selector/ref/url/network_quiet；截图支持 clip/JPEG/hash。
- **前端调试闭环**：`console_logs` / `network_logs` 缓冲浏览器日志与请求；`js_eval` 受控执行只读表达式；`reload` / `back` / `forward` / `viewport` 补齐导航与尺寸调试。
- **资料抓取/文件流**：`extract` 直接提取正文/表格 JSON/链接；`download`/`upload` 处理文件；`tabs` 接管弹窗；`cookies` 导入导出；`wait_for_response` 等接口；`print_to_pdf` 存档。
- **视觉辅助**：视口 / 整页 / 元素截图，可叠加 ref 标注气泡，PNG/JPEG 以 MCP image content 返回。
- **面向团队**：单进程 Streamable HTTP 服务，命名会话可按名字重连，浏览器池默认上限 4。
- **需要时更隐蔽**：`standard` / `uc` / `cdp` 三种后端；挑战页检测 + `session_escalate` 手动/自动升级，profile 保留登录态。
- **Selenium 生态**：基于 SeleniumBase，可以继续复用现有 Selenium 资产与浏览器管理能力。

## 已实现（M2 + M3 dev tools）

- Streamable HTTP MCP 服务（`mcp` 2.3）+ Bearer 鉴权中间件（token → agent，401 覆盖 POST/GET/DELETE）
- 命名会话 + 每会话 actor 线程串行执行 + 浏览器池上限 4
- 会话 ACL：owner、`read` / `write` / `revoke` 共享、TTL、越权返回 `forbidden`
- 审计 JSONL：时间、agent、owner、工具、脱敏参数、耗时、结果、URL、`doc_id`
- 三种浏览器后端：`standard`、`uc`、`cdp`；每会话独立持久 profile
- 附加已有 CDP 目标：`session_open(mode="cdp", cdp_url="http://127.0.0.1:9222", target_url_contains=...)` 可接入已带 `--remote-debugging-port` 启动的 Chromium/Electron（如 LibrePen），不启动新浏览器；支持只读 / 写操作、性能工具、coverage、trace 与日志；`session_close` 只断开连接，不关闭外部应用
- 真实 Electron 冷启动：`performance_cold_start(session, executable, args=[...], ...)` 由 selsnap 启动应用并自动附加 `--remote-debugging-port`，采集首次文档的 buffered vitals/navigation/resources、CDP metrics，以及 `--trace-startup` 从进程启动写入 artifact 的 trace；`cold_start.trace.timeline` 提供 trace 推导的 DCL/load 与启动期主线程长任务（含 EvaluateScript/Layout 归因）；默认采集完关闭会话与进程，`keep_open=True` 可保留检查
- 真实 bundle coverage：`coverage` 的 JS 统计包含 `http(s)://`、`file://` 与 inline 脚本；CSS 通过 `CSS.StyleSheetAdded` 补齐 stylesheet URL（`file://` 外部样式可识别），可量化 Electron `file://` bundle 的 used/unused
- `navigate` 自动返回页面快照 + 挑战检测；`auto_escalate` 可自动升级模式
- 语义快照：稳定 ref、`doc_id`、节点/字符预算、可见性与 `aria-hidden` 过滤、开放 Shadow DOM 遍历、iframe 占位
- DOM 兜底快照：`snapshot(mode="auto"|"semantic"|"dom")`；`auto` 在语义节点为 0 时自动回退到 DOM，收集按钮/链接/输入框/`[role]`/`[tabindex]`/`[contenteditable]`/`cursor:pointer`/`onclick` 与文本块，并返回 `mode`、`interactive_count`
- 受控表单：`fill` 用原生 setter 赋值并派发 `input`/`change`，适配 React/Vue value tracker；返回写入值（密码脱敏）、`validation_message` 与表单错误；`form_state` 返回全部字段值/有效性/错误
- 动作管线：`click` / `type` / `fill` / `select` / `press` / `hover` / `scroll` / `click_at`
  - `click` 原生点击失败/被遮挡时自动回退到 JS `element.click()`（仍会先做 ref/文档校验）
  - ref 失效检测（`stale_ref` 自动附最新快照）
  - 滚动到视口、跨帧稳定、可见/启用/遮挡检查
  - Stale / 遮挡类错误自动重试 2 次
  - settle：MutationObserver 静默 300ms + readyState + 网络静默 500ms，封顶超时
  - 动作后按 ref 对比快照，返回 `added` / `removed` / `updated` 变更行；导航或变化超过 50% 时返回完整快照
- `dialog`：处理原生 alert/confirm/prompt（standard/uc 原生 API，CDP 通过 `Page.handleJavaScriptDialog`）；动作触发对话框时返回 type/message，`session_open(auto_dialog="accept"|"dismiss"|"off")` 可选自动处理，默认 off
- `screenshot`：视口 / 整页 / 元素 / clip，Pillow 叠加 ref 标注，PNG/JPEG、sha256、产物写入 artifact 目录
- 渲染等待：`navigate`/`screenshot` 支持 `wait_until`（load / domcontentloaded / networkidle / render / none）、`settle_timeout`、`min_nodes`；render 对空壳 SPA 有 1.5s 渲染宽限；`navigate` 页面加载超时返回 `ok: true, partial: true` + 当前快照，不再硬失败
- `element_info`：rect（视口/文档）、computed style、祖先链、遮挡、祖先 z-index
- `query`：CSS/XPath 查询，登记临时 ref + rect/text，可直接用于动作；支持 `prefer="interactive"`、`visible_only`、`exact`；text 查询同时匹配 innerText/aria-label/关联 label/placeholder/name
- `wait_for`：text / selector / ref / url / network_quiet，条件之间为 AND
- 空快照诊断：返回 `diagnostics.empty/reason/hint`，区分 no_dom / all_hidden / no_meaningful_nodes / render_budget；`no_meaningful_nodes` 会提示 `snapshot(mode="dom")`，首次为空时自动等待一次并重采
- `extract`：text/table/links；表格转 headers+rows JSON，链接返回绝对 href；支持 selector 与 `text=` 定位
- `download` / `upload`：会话下载目录，点击后等待完成并返回路径；上传限制在 `--upload-root`
- `tabs`：list/new/switch/close，可接管 target=_blank 弹窗；切换/新建会重置旧 ref
- `cookies`：list/export/import/clear；导出写入 artifact，导入支持文件或内联数组；审计脱敏 value
- `wait_for_response`：URL 包含/正则 + method/status 过滤；支持 `include_body` / `include_headers`；`print_to_pdf`：返回 PDF 路径/hash
- text 定位：`query` / `element_info` / `wait_for` 支持 `kind=text` 或 `text=资料范围`（去空白、大小写不敏感，排除 script/style）
- `console_logs`：standard/uc 走 browser+performance 日志，CDP 走 Runtime/Log 事件；支持 level/text/limit/clear
- `network_logs`：method/url/status/ms/mime/error；4xx/5xx 可附带脱敏/截断的响应体与响应头（响应体仅 CDP 模式采集），支持 URL 过滤、limit、clear
- `performance_*`（P0）：`performance_record/summary/items/detail/diff`；用 PerformanceObserver 采集 FCP/LCP/CLS、长任务、资源、布局偏移，并在可用时合并 CDP 运行时指标；返回文本摘要与 recording 作用域 token（`tN`/`nN`/`lN`/`iN`），支持下钻与前后 diff；P1 已加 `performance_view`（LLM 优化图）、`network_timing`（DNS/connect/TLS/等待/下载分解）、`coverage`（未用 JS/CSS）、`performance_start/stop`（交互录制）与 `performance_trace`（CDP 原始 trace artifact + 事件摘要）；长任务调用栈映射仍待后续（见 `docs/performance-spec.md`）
- `js_eval`：默认 `readonly`，可配 `off|readonly|full`；JSON 序列化、大小上限、脚本超时；readonly 做静态写操作拦截（非安全边界）
- 导航：`reload` / `back` / `forward` 返回快照与 challenge；`viewport(width,height)` 返回实际 innerWidth/innerHeight
- profile：`session_open(profile="xxx")` 串行复用登录态；同 profile 不允许并发，owner 文件限制跨 agent 复用；Chrome `--restore-last-session` 保留 session cookie/localStorage，服务重启后重开同 profile 可恢复登录
- `session_escalate`：standard → uc → cdp，同 profile 重启并恢复 URL
- 空闲挂起（默认 2h）：释放浏览器与池许可，下次访问自动恢复；启动时清理孤儿 Chrome/chromedriver
- `page_info`：URL、标题、`doc_id`、`readyState`、`visible_text_len`、`interactive_count`、挑战检测
- `health` / `version`：启动自检与版本查询
- URL 策略：仅允许 http/https
- 结构化错误返回（`ok: false` + `error.code/message/hint`）

### 工具

| 工具 | 说明 |
|---|---|
| `session_open(name, mode="standard", headless=None, auto_escalate=False, profile=None, auto_dialog="off", cdp_url=None, target_url_contains=None, target_title_contains=None)` | 打开或复用会话；`mode` 为 `standard` / `uc` / `cdp`；`auto_dialog` 为 off / accept / dismiss；`cdp_url` 附加已有 CDP 目标（仅 `mode="cdp"`、仅本机回环地址，支持 `http://host:port` 或 `ws://host:port/devtools/page/<id>`），`target_*_contains` 用于在多个 page 目标中筛选 |
| `session_attach(name)` | 附加到已存在的会话（挂起会话自动恢复） |
| `session_list()` | 列出当前 agent 可见的会话 |
| `session_close(name)` | 关闭会话并释放浏览器（仅 owner） |
| `session_share(name, agent, mode="read", ttl=None)` | 共享会话：read / write / revoke，可带 TTL |
| `session_escalate(session, mode=None)` | 升级浏览器模式并恢复当前 URL |
| `navigate(session, url, wait_until="render", settle_timeout=None, min_nodes=0)` | 导航并等待首屏渲染后返回快照；加载超时返回 `partial: true` + 当前状态 |
| `reload(session, wait_until="render", …)` | 刷新并返回快照 |
| `back(session, …)` / `forward(session, …)` | 浏览器历史前进/后退并返回快照 |
| `viewport(session, width, height)` | 设置窗口尺寸并返回实际视口 |
| `snapshot(session, wait_until="render", …, mode="auto", prefer=None)` | 返回快照；语义节点为空时自动 DOM 兜底，`prefer="interactive"` 优先可交互元素 |
| `page_info(session)` | URL、标题、`doc_id`、`readyState`、可见文本长度、可交互数量与挑战检测 |
| `element_info(session, ref=None, selector=None, kind="css")` | rect、computed style、祖先链、遮挡 |
| `query(session, selector, kind="css", limit=20, prefer=None, visible_only=False, exact=False)` | CSS/XPath/text 查询并登记临时 ref；可优先可点击元素、只看可见、精确匹配 |
| `wait_for(session, text=None, selector=None, ref=None, url=None, …)` | 等待条件成立（AND） |
| `wait_for_response(session, url_contains=None, url_regex=None, …, include_body=True, include_headers=False)` | 等待匹配的网络响应；可返回 4xx/5xx 脱敏响应体/响应头 |
| `extract(session, mode="text", selector=None, …)` | 提取正文/表格/链接 |
| `download(session, ref, timeout=30)` | 点击触发下载并返回路径 |
| `upload(session, ref, paths)` | 上传本地文件到 file input |
| `tabs(session, action="list", index=None, url=None, window=False)` | 标签页管理 |
| `cookies(session, action="list", path=None, cookies=None)` | cookie 导入导出 |
| `print_to_pdf(session, landscape=False, …)` | 生成 PDF |
| `console_logs(session, level=None, text_contains=None, limit=100, clear=False)` | 返回浏览器 console 日志 |
| `network_logs(session, url_contains=None, limit=100, clear=False, include_body=True, include_headers=False)` | 返回网络请求概览；4xx/5xx 可带脱敏/截断响应体（CDP）与响应头 |
| `performance_record(session, mode="reload", duration_ms=1000, wait_until="load")` | 录制性能（`reload` 刷新页并录制 / `collect` 观察当前页）；返回 `recording_id`、文本摘要与 token |
| `performance_summary(session, recording_id=None)` | 返回指定/最新 recording 的 Web Vitals、长任务、资源、偏移、insights 文本摘要 |
| `performance_items(session, recording_id=None, kind="longtask", sort="duration", limit=20, min_ms=None, url_contains=None, third_party=None)` | 列出带 token 的长任务/资源/偏移/insights，支持排序与过滤 |
| `performance_detail(session, ref, recording_id=None)` | 按 token 下钻：字段、归因、时间占比、关联 insights |
| `performance_diff(session, before, after)` | 对比两次 recording 的指标/长任务/资源/偏移 delta 与证据 token |
| `performance_view(session, recording_id=None, style="llm")` | 返回 MCP 图像（LLM 优化布局；可选 `devtools` 风格）+ token 图例/摘要；精确数值仍用 summary/items/detail |
| `network_timing(session, recording_id=None, url_contains=None, limit=20, sort="duration", min_ms=None, third_party=None)` | 返回资源时间分解：DNS/connect/TLS/等待 TTFB/下载 + protocol/delivery_type |
| `coverage(session, kind="js"\|"css", duration_ms=500, wait_until="load")` | 刷新页面后测量未使用 JS/CSS（CDP Coverage），支持 `file://` Electron bundle 与 CSS URL，返回总/已用/未用字节与 `[sN]` token 条目 |
| `performance_start(session)` / `performance_stop(session)` | 交互式录制：在操作序列开始/结束时调用；`stop` 返回与 `performance_record` 同结构的 recording（mode=interactive，runtime 计数为增量） |
| `performance_trace(session, mode="reload", duration_ms=1000, wait_until="load")` | 仅 cdp：采集原始 CDP trace 写入 artifact，返回事件计数与 top_events 摘要（调用栈映射待后续） |
| `performance_cold_start(session, executable, args=None, cwd=None, env=None, target_url_contains=None, target_title_contains=None, wait_until="load", duration_ms=1500, trace=True, keep_open=False)` | 启动 Electron/Chromium 并采集真实冷启动首次文档指标与启动 trace；默认结束后关闭会话/进程 |
| `js_eval(session, expression, await_promise=False, timeout=5, max_chars=8192)` | 受控执行 JS 表达式 |
| `screenshot(session, ref=None, full_page=False, annotate=False, clip=None, format="png", …)` | 返回图像、hash 与元数据 |
| `click(session, ref, button="left", count=1, full=False, settle_timeout=None)` | 点击元素；原生点击失败/被遮挡时自动 JS 兜底 |
| `click_at(session, x, y, button="left", count=1, full=False)` | 按视口坐标点击 |
| `type(session, ref, text, clear=True, submit=False, full=False)` | 输入文本；真实键盘序列，可清空、可回车提交 |
| `fill(session, ref, value, verify=True, full=False)` | 受控表单填充：原生 setter + input/change，返回校验与错误文本 |
| `form_state(session)` | 返回全部表单字段值/有效性/错误提示（密码脱敏） |
| `select(session, ref, option, full=False)` | 选择原生下拉框选项 |
| `press(session, keys, ref=None, full=False)` | 发送按键或组合键 |
| `hover(session, ref, full=False)` | 悬停元素 |
| `scroll(session, ref=None, dy=600, full=False)` | 滚动页面或将元素滚动到视口中央 |
| `dialog(session, action="accept", text=None, full=False)` | 处理原生 alert/confirm/prompt；返回 type/message，支持 auto_dialog |
| `health()` / `version()` | 启动自检 / 版本查询 |

所有动作工具额外接受 `settle_timeout` 覆盖服务端 settle 超时。

## 快照长什么样

```text
- document "Web Testing Page":
  - form [e1]:
    - table [e2]:
      - row [e3]:
        - cell [e4]:
          - heading "Demo Page" [e5] level=1
        - cell [e6]:
          - heading "SeleniumBase" [e7] level=2
      - row [e11]:
        - cell [e13]:
          - textbox [e14] type="text"
        - cell [e16]:
          - textbox "textareaName" [e17]
      - ...
        - button "Click Me (Green)" [e24]
```

每条元素行的格式是 `- role "name" [ref] attrs`；属性只保留对操作有意义的项，例如 `level`、`value`、`checked`、`disabled`、`href`、`type`。密码框的值恒为掩码 `•••`。

## 快速开始

要求：Python 3.11+，Chrome / Chrome for Testing。

```powershell
git clone https://github.com/3588044667HZ/selsnap.git
cd selsnap
python -m venv .venv
.venv\Scripts\activate
pip install -e .
```

### 浏览器

推荐使用 Chrome for Testing（已验证 **156.0.8078.80**）：

1. 从 [Chrome for Testing](https://googlechromelabs.github.io/chrome-for-testing/) 下载 `chrome-win64.zip`
2. 解压到 `browsers\chrome-win64\chrome.exe`（项目会默认从这里找）
3. 或者启动时用 `--browser "C:\path\to\chrome.exe"` 显式指定

匹配的 chromedriver 由 SeleniumBase 自动管理。

### 启动

```powershell
selsnap --port 8765
```

MCP 端点：`http://127.0.0.1:8765/mcp`

### 连接 MCP 客户端

不带鉴权（仅本机）：

```json
{
  "mcpServers": {
    "selsnap": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

启用 Bearer 鉴权后需要带 header：

```json
{
  "mcpServers": {
    "selsnap": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer YOUR_TOKEN" }
    }
  }
}
```

不同客户端对 Streamable HTTP 的 `type` 命名可能是 `http` 或 `streamable-http`，按客户端文档调整。

### 典型调用顺序

1. `session_open(name="researcher", mode="standard")`
2. `navigate(session="researcher", url="https://example.com")` → 返回快照与挑战检测
3. `click(session="researcher", ref="e12")` → 返回 diff（无变化时 `changed: false`）
4. `fill(session="researcher", ref="e14", value="selsnap")` → 受控表单填充并返回校验结果
5. `screenshot(session="researcher", full_page=True, annotate=True)` → 返回 PNG + 元数据
6. `snapshot(session="researcher")` → 重新观察完整页面
7. `session_close(name="researcher")`

动作工具默认只返回变更行；`full=true` 可强制返回完整快照。`stale_ref` 错误会附带最新快照，直接使用其中的新 ref 重试即可。

## 配置

CLI 参数与环境变量（环境变量前缀 `SELSNAP_`）：

| CLI | 环境变量 | 默认值 | 说明 |
|---|---|---|---|
| `--host` | `SELSNAP_HOST` | `127.0.0.1` | 监听地址 |
| `--port` | `SELSNAP_PORT` | `8765` | 监听端口 |
| `--path` | `SELSNAP_PATH` | `/mcp` | MCP 路径 |
| `--browser` | `SELSNAP_BROWSER` | 自动查找 | Chrome 可执行文件路径 |
| `--headless` / `--no-headless` | `SELSNAP_HEADLESS` | `true` | 无头模式 |
| `--pool-size` | `SELSNAP_POOL_SIZE` | `4` | 并发浏览器上限 |
| `--command-timeout` | `SELSNAP_COMMAND_TIMEOUT` | `90` | 单次会话命令超时（秒） |
| `--page-load-timeout` | `SELSNAP_PAGE_LOAD_TIMEOUT` | `30` | 页面加载超时（秒） |
| `--settle-timeout` | `SELSNAP_SETTLE_TIMEOUT` | `5` | 动作后 settle 封顶超时（秒） |
| `--snapshot-max-nodes` | `SELSNAP_SNAPSHOT_MAX_NODES` | `800` | 快照最大节点数 |
| `--snapshot-max-chars` | `SELSNAP_SNAPSHOT_MAX_CHARS` | `16000` | 快照最大字符数 |
| `--token` | `SELSNAP_TOKEN` | 无 | 单 token，映射到 `--agent-name` |
| `--tokens-json` | `SELSNAP_TOKENS` | 无 | `{token: agent}` JSON 映射，可多 agent |
| `--agent-name` | `SELSNAP_AGENT_NAME` | `local` | 单 token / 无鉴权时的 agent 名 |
| `--audit` / `--no-audit` | `SELSNAP_AUDIT` | `true` | 是否写审计 JSONL |
| `--audit-dir` | `SELSNAP_AUDIT_DIR` | `var/` | 审计目录，文件名 `audit-YYYY-MM-DD.jsonl` |
| `--artifact-dir` | `SELSNAP_ARTIFACT_DIR` | `var/artifacts/` | 截图/PDF/cookie 导出目录 |
| `--download-dir` | `SELSNAP_DOWNLOAD_DIR` | `var/downloads/` | 下载根目录（按会话分目录） |
| `--upload-root` | `SELSNAP_UPLOAD_ROOT` | `var/uploads/` | 上传文件与 cookie 导入白名单根目录 |
| `--profile-root` | `SELSNAP_PROFILE_ROOT` | `var/profiles/` | 每会话 Chrome profile 根目录 |
| `--idle-timeout` | `SELSNAP_IDLE_TIMEOUT` | `7200` | 空闲挂起秒数；0 表示禁用 |
| `--idle-check-interval` | `SELSNAP_IDLE_CHECK_INTERVAL` | `60` | 空闲扫描间隔（秒） |
| `--capture-logs` / `--no-capture-logs` | `SELSNAP_CAPTURE_LOGS` | `true` | 是否采集 console/network 日志 |
| `--js-eval` | `SELSNAP_JS_EVAL` | `readonly` | off / readonly / full；readonly 仅静态拦截常见写操作 |
| `--restore-session` / `--no-restore-session` | `SELSNAP_RESTORE_SESSION` | `true` | Chrome `--restore-last-session`，恢复 session cookie/localStorage |

鉴权示例：

```powershell
$env:SELSNAP_TOKENS='{"token-a":"agent-a","token-b":"agent-b"}'
selsnap --port 8765
```

未配置任何 token 时鉴权关闭，所有请求按 `local`（或 `--agent-name`）身份处理。

## 架构

```mermaid
flowchart LR
    A[Agent A] -->|MCP Streamable HTTP| S[selsnap]
    B[Agent B] -->|MCP Streamable HTTP| S
    C[Agent C] -->|MCP Streamable HTTP| S
    S --> R[Session Registry<br/>pool = 4]
    R --> W1[Session Actor<br/>Chrome #1]
    R --> W2[Session Actor<br/>Chrome #2]
    R --> W3[Session Actor<br/>Chrome #N]
    W1 --> P[standard / uc / cdp]
    W2 --> P
    W3 --> P
```

- MCP 层负责工具路由、Bearer 鉴权与请求/响应
- Session Registry 管理命名会话、ACL/share、空闲挂起与池上限
- 每个会话一个 actor 线程，串行执行该浏览器上的命令，避免 WebDriver 竞态
- 浏览器后端统一暴露导航、JS 注入、快照、截图与对话框能力
- 审计与截图产物写入本地 `var/`（可配置），不上传第三方

更完整的设计见 [`docs/architecture.md`](docs/architecture.md)。

## 开发与测试

```powershell
pip install -e .
pytest
python scripts/smoke_m0.py
python scripts/smoke_m1.py
python scripts/smoke_m2.py
python scripts/smoke_m3.py
python scripts/smoke_m4.py
python scripts/smoke_m5.py
python scripts/smoke_m6.py
```

当前基线：

- 单元测试 133 个，全部通过（快照/diff、动作、ACL、审计脱敏、身份映射、challenge、截图标注、挂起恢复、dev tools、日志、js_eval、profile、text 定位、extract/cookies/wait_for_response）
- smoke M0 端到端 8 项检查（standard + cdp），全部通过
- smoke M1 端到端 16 项检查（standard + uc + cdp 的动作、导航后 diff 与 stale_ref），全部通过
- smoke M2 端到端 20 项检查（双 agent share/ACL/TTL、401、审计、截图、click_at、dialog、escalate、auto_escalate、空闲挂起恢复）
- smoke M3 端到端 20 项检查（延迟渲染等待、首屏截图、clip/JPEG/hash、element_info、query CSS/XPath、wait_for、空快照诊断、CDP 兼容）
- smoke M4 端到端 16 项检查（console/network、js_eval readonly、viewport、reload/back/forward、profile 复用与隔离、CDP 日志）
- smoke M5 端到端 6 项检查（空 snapshot 自动等待、text= 定位、js_eval 默认 readonly、服务重启后 profile 登录态）
- smoke M6 端到端 14 项检查（extract text/table/links、download/upload、tabs 弹窗接管、cookies、wait_for_response、PDF、cookie 审计脱敏）
- 三后端快照、动作、截图与对话框在 Chrome for Testing 156 上验证

版本号唯一来源是 `src/selsnap/__init__.py` 的 `__version__`；改动版本后需重跑 `pip install -e . --no-deps` 刷新 editable 元数据。

实现说明与 spike 结论见 [`docs/spike-report-2026-10-30.md`](docs/spike-report-2026-10-30.md)。

## 路线图

| 阶段 | 状态 | 内容 |
|---|---|---|
| M0 | ✅ 已完成 | HTTP 服务、会话 actor、`navigate` / `snapshot`、稳定 ref |
| M1 | ✅ 已完成 | `click` / `type` / `select` / `press` / `hover` / `scroll`、settle、遮挡检测、stale 重试、动作后 diff |
| M2 | ✅ 已完成 | share/ACL/TTL、审计 JSONL、Bearer 鉴权、截图与 ref 标注、`click_at`、dialog、模式升级、空闲挂起、孤儿清理 |
| M3 | 进行中 | ✅ dev tools 三批（渲染等待/element_info/query/wait_for/截图/空快照诊断；console/network/js_eval/history/viewport/profile；extract/upload/download/tabs/cookies/wait_for_response/PDF）；下一步 iframe/shadow、secret、CAPTCHA、超时重启、MCP resources |

## 已知限制

- `wait_until=domcontentloaded` 受当前 `pageLoadStrategy=normal` 限制，只能 best-effort
- 附加已有 CDP 目标（`cdp_url`）：仅支持 `mode="cdp"` 与本机回环地址（127.0.0.1 / localhost / ::1）；目标应用启动时需带 `--remote-debugging-port`；DevTools 已连接同一 target 时可能抢占调试会话；多窗口时建议传 `target_url_contains` / `target_title_contains`；附加会话不占用 profile 与浏览器池、不随空闲挂起，`session_close` 只 detach 不关闭外部应用；`performance_record(mode="reload")` / `coverage` 会刷新当前附加页面
- 冷启动（`performance_cold_start`）：`trace=True` 使用 Chromium `--trace-startup`，会带来一定启动开销；页面侧 vitals/navigation/resources 来自首次文档的 buffered timeline，attach 较晚时未缓冲的事件或 Electron 未提供的 paint/LCP 可能为 null（`cold_start.diagnostics` 会标记）；启动期主线程长任务以 `cold_start.trace.timeline.long_tasks` 为准；默认 `keep_open=False` 会在采集后结束自有进程，`keep_open=True` 时需 `session_close` 才会结束进程；仅支持 cdp 模式与本机启动
- `js_eval` readonly 只是静态黑名单，不是安全边界；不可信页面建议 `--js-eval off`
- `console_logs` 在 standard/uc 下带 “URL 行号「文本」” 前缀；`network_logs` 只返回已收到响应的请求
- profile 跨 agent 复用需删除 `var/profiles/<profile>.owner`；服务重启后会话对象不保留，需用同 name/profile 重新 `session_open`
- render 的自动渲染宽限最多 1.5s；更慢的 SPA 仍需 `wait_for` 显式等待
- 动作后 diff 按 ref 对比；不支持跨文档 diff（导航时直接返回完整快照）
- 部分站点有多个并发弹窗；`dialog` 一次处理一个，需要连续调用
- 共享写权限不做强锁，多个 agent 同时写同一会话需自行协调
- 审计写入本地 JSONL，不做集中日志与防篡改
- 截图最大 4000 万像素；超长页面会直接报 `screenshot_failed`
- 超时命令不会自动重启会话（M3）
- 跨源 iframe 只保留占位符，closed shadow root 不可见
- 自定义下拉（非原生 `<select>`）需用 `click` 序列操作
- 仅提供 HTTP 传输，暂无 stdio
- 会话默认 2h 空闲挂起（保留 profile），需显式 `session_close` 才会释放 profile

## 使用边界

- 服务默认只监听 `127.0.0.1`。需要跨机器访问时，**务必启用 Bearer 鉴权**并放在反向代理/内网之后。
- 共享写权限意味着被授权 agent 可以操作你的登录态与页面数据，只共享给可信 agent。
- `uc` / `cdp` 的绕过能力仅用于你被授权访问的目标；它是提高通过率的手段，不是通用绕过保证。

## 参考项目

- [microsoft/playwright-mcp](https://github.com/microsoft/playwright-mcp) — 语义快照 + ref 的先例
- [seleniumbase/seleniumbase-mcp](https://github.com/seleniumbase/seleniumbase-mcp) — SeleniumBase 官方 MCP
- [ChromeDevTools/chrome-devtools-mcp](https://github.com/ChromeDevTools/chrome-devtools-mcp)
- [angiejones/mcp-selenium](https://github.com/angiejones/mcp-selenium)
- [browser-use/browser-use](https://github.com/browser-use/browser-use) — 元素索引与 DOM 裁剪思路

## License

[MIT](LICENSE) © 2026 3588044667HZ
