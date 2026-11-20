# selsnap 项目交接文档

- 日期：2026-11-11
- 仓库：`E:\selsnap`（remote：https://github.com/3588044667HZ/selsnap.git）
- 分支：`main`；已推送：`743a471`（M0）、`e985a7d`（M1+M2）；M3 dev tools 改动尚未提交
- 当前状态：**M3 进行中**：M2 全部完成，dev tools 三批已完成（渲染等待/snapshot 自动等待/text 定位/element_info/query/wait_for/截图增强/空快照诊断；console/network/js_eval/history/viewport/profile；extract/upload/download/tabs/cookies/wait_for_response/PDF）；2026-11-20 新增 DOM 兜底快照、受控表单 fill/form_state、navigate partial、auto_dialog、CDP 4xx/5xx 响应体、health/version；iframe/shadow、secret、CAPTCHA、超时重启、MCP resources 待做
- 本地未跟踪：`opencode.json`、`.opencode/`、`.idea/`

## 0. 新会话快速恢复

新会话先按顺序读：

1. `README.md`（项目定位与用法）
2. `docs/handover.md`（本文，环境与坑）
3. `docs/architecture.md`（架构决策）
4. `docs/spike-report-2026-10-30.md`（验证结论）

然后执行基线验证：

```powershell
cd E:\selsnap
E:\selsnap\.venv\Scripts\python.exe -m pytest -q
E:\selsnap\.venv\Scripts\python.exe scripts\smoke_m0.py
E:\selsnap\.venv\Scripts\python.exe scripts\smoke_m1.py
E:\selsnap\.venv\Scripts\python.exe scripts\smoke_m2.py
E:\selsnap\.venv\Scripts\python.exe scripts\smoke_m3.py
E:\selsnap\.venv\Scripts\python.exe scripts\smoke_m4.py
E:\selsnap\.venv\Scripts\python.exe scripts\smoke_m5.py
E:\selsnap\.venv\Scripts\python.exe scripts\smoke_m6.py
```

预期：`133 passed`；smoke_m0 `{"checks": 8, "failed": [], ...}`；smoke_m1 `{"checks": 16, "failed": [], ...}`；smoke_m2 `{"checks": 20, "failed": [], ...}`；smoke_m3 `{"checks": 20, "failed": [], ...}`；smoke_m4 `{"checks": 16, "failed": [], ...}`；smoke_m5 `{"checks": 6, "failed": [], ...}`；smoke_m6 `{"checks": 14, "failed": [], ...}`。

可直接复制给新会话的提示词：

> 继续开发 E:\selsnap（selsnap 项目）。先读 docs/handover.md、docs/architecture.md 和 README.md。当前 M0/M1/M2 与 M3 dev tools 两批已完成（M0 已推送，其余本地未提交）。先跑 pytest 和 smoke_m0/m1/m2/m3/m4/m5/m6 确认基线，然后按 handover 的 M3 剩余计划实现 iframe/shadow、secret、CAPTCHA、超时重启与 MCP resources。

## 1. 项目是什么

selsnap = Selenium + semantic snapshot。把 SeleniumBase 浏览器包装成 MCP 服务，让 agent 用**语义文本快照**而不是 HTML/截图理解页面：

- 每个可交互元素带稳定 `ref`（如 `[e12]`）
- 页面文档带 `doc_id`，导航后变化
- 文本预算默认 800 节点 / 16000 字符
- 单进程 Streamable HTTP，多客户端；命名会话；浏览器池上限 4
- 三种后端：`standard` / `uc` / `cdp`（后两者用于反检测场景）

目标场景：单机、Windows、agent team（≤ 4 个 agent）。

## 2. 代码地图

```
E:\selsnap\
├─ pyproject.toml             # 包名 selsnap；入口 selsnap = selsnap.server:main
├─ opencode.json              # opencode 的 remote MCP 配置（未提交）
├─ README.md                  # 对外文档（M1 状态、用法、路线图）
├─ LICENSE                    # MIT
├─ docs\
│  ├─ architecture.md         # ADR：9 条决策、工具面、错误协议、里程碑
│  ├─ spike-report-2026-10-30.md  # Chrome 156 三模式验证结果
│  └─ handover.md             # 本文
├─ src\selsnap\
│  ├─ config.py               # CLI/env 配置（前缀 SELSNAP_）、默认浏览器路径
│  ├─ errors.py               # ToolError + 结构化错误 payload
│  ├─ identity.py             # token→agent 映射、ContextVar、Bearer ASGI 中间件
│  ├─ audit.py                # JSONL 审计、参数脱敏
│  ├─ backend.py              # BrowserBackend：standard/uc/cdp，导航/JS/快照/截图/对话框/challenge
│  ├─ sessions.py             # SessionActor（线程+队列+ACL+挂起）、SessionRegistry（池/空闲清扫）
│  ├─ snapshot.py             # 注入 JS（语义遍历）+ Python 文本渲染/预算/diff
│  ├─ actions.py              # 动作管线：ref 探测、可操作性、重试、settle、观察与 diff
│  ├─ elements.py             # element_info / query 的注入 JS、selector 校验
│  ├─ waits.py                # wait_for 条件轮询
│  ├─ logs.py                 # console/network ring buffer 与 level/url 过滤
│  ├─ js_eval.py              # js_eval 只读守卫、序列化包装、模块校验
│  ├─ extract.py              # text/table/links 结构化提取
│  ├─ screenshots.py          # 视口/整页/元素/clip 截图、JPEG、hash、Pillow ref 标注
│  ├─ maintenance.py          # 启动时清理孤儿 Chrome/chromedriver
│  └─ server.py               # MCPServer、18 个工具、URL 策略、uvicorn+鉴权、main()
├─ tests\
│  ├─ test_snapshot.py        # 渲染、嵌套、转义、截断、空树
│  ├─ test_actions.py         # diff、ref/按键/选项校验、可操作性
│  ├─ test_acl.py             # owner/share/TTL/forbidden
│  ├─ test_audit.py           # 审计写入与脱敏
│  ├─ test_identity.py        # token map 解析与校验
│  ├─ test_sessions_lifecycle.py # 挂起/恢复/自动恢复 hook
│  ├─ test_challenge.py       # challenge 规则
│  ├─ test_screenshot_annotate.py # 标注绘制/缩放/越界
│  ├─ test_devtools.py        # diagnostics/selector/clip/wait 校验
│  ├─ test_logs.py            # console/network 缓冲与过滤
│  ├─ test_js_eval.py         # 只读守卫/序列化/校验
│  ├─ test_profile.py         # profile owner 归属
│  └─ test_url_policy.py      # scheme/凭据/无 scheme/端口
├─ scripts\smoke_m0.py        # 端到端 M0：起服务 → MCP 客户端 → standard+cdp
├─ scripts\smoke_m1.py        # 端到端 M1：动作、diff、stale_ref、standard/uc/cdp
├─ scripts\smoke_m2.py        # 端到端 M2：双 agent ACL/TTL、401、审计、截图、dialog、escalate、idle
├─ scripts\smoke_m3.py        # 端到端 dev tools：延迟渲染、首屏截图、query/element_info/wait_for
├─ scripts\smoke_m4.py        # 端到端 dev tools 2：日志、js_eval、history、viewport、profile
├─ scripts\smoke_m5.py        # 端到端 dev tools 2 修复：snapshot 自动等待/text/js_eval/restart
├─ scripts\smoke_m6.py        # 端到端 dev tools 3：extract/upload/download/tabs/cookies/response/PDF
├─ spikes\                    # 历史验证脚本与结果（含旧路径，见 §12）
├─ browsers\                  # 项目内 CFT Chrome（被 git 忽略）
└─ .venv\                     # Python 虚拟环境（被 git 忽略）
```

## 3. 环境与依赖（本机实测）

| 项 | 值 |
|---|---|
| OS | Windows（Git Bash 可用） |
| Python | 3.11.9（基础解释器 `D:\python311`） |
| venv | `E:\selsnap\.venv`（项目改名后仍可用；editable 已重装） |
| seleniumbase | 4.56.5 |
| selenium | 4.51.0 |
| mcp | 2.3.0（v2 API，见 §6.1） |
| pillow | 13.0.0 |
| Chrome（主） | CFT **156.0.8078.80**：`E:\selsnap\browsers\chrome-win64\chrome.exe` |
| chromedriver / uc_driver | 156.0.8078.80，位于 venv 的 `seleniumbase\drivers\` |
| 旧 Chrome | 109.0.5414.120：`%LOCALAPPDATA%\Google\Chrome\Bin\chrome.exe`（保留，不再作为测试目标） |
| Edge | 156.0.4314.50（备选；CDP+Edge 在 sannysoft 会卡 loading） |
| 代理 | `127.0.0.1:10808`（HTTP/SOCKS 都可用） |
| 磁盘 | E: 约 6.8GB 可用（`browsers\*.zip` 约 210MB，可删） |

安装/修复：

```powershell
E:\selsnap\.venv\Scripts\python.exe -m pip install -e E:\selsnap --no-deps
```

> 若项目目录再次移动，必须重跑上面的 editable 安装；Windows venv 本身可随目录移动，但 `.pth` 指向旧 `src` 路径。
> 版本号唯一来源是 `src/selsnap/__init__.py` 的 `__version__`（pyproject 用 dynamic attr）；改版本后必须重装 editable，否则 `importlib.metadata.version("selsnap")` 仍是旧值。

下载 Chrome 的注意点：

- Google Storage 经当前代理返回 **403**（地区限制）
- 可用镜像：`https://cdn.npmmirror.com/binaries/chrome-for-testing/156.0.8078.80/win64/chrome-win64.zip`
- SeleniumBase 会自动下载匹配 driver；显式传浏览器路径可避免它误选系统旧 Chrome 109

## 4. 运行方式

```powershell
# 启动服务（先确保 8765 端口空闲）
E:\selsnap\.venv\Scripts\selsnap.exe --port 8765

# 或
E:\selsnap\.venv\Scripts\python.exe -m selsnap.server --port 8765
```

- MCP 端点：`http://127.0.0.1:8765/mcp`（Streamable HTTP）
- 默认绑定 `127.0.0.1`，池 4，headless
- 环境变量前缀：`SELSNAP_`（`SELSNAP_BROWSER`、`SELSNAP_PORT`、`SELSNAP_POOL_SIZE` 等）

opencode 配置（`E:\selsnap\opencode.json`，未提交）：

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "selsnap": {
      "type": "remote",
      "url": "http://127.0.0.1:8765/mcp",
      "enabled": true
    }
  },
  "experimental": { "mcp_timeout": 120000 }
}
```

使用前提：

1. 先启动 selsnap 服务
2. 从 `E:\selsnap` 启动 opencode 才会加载该配置
3. 改配置后必须重启 opencode
4. 当前默认工作区（`...\Default Project`）有自己的 `opencode.json`（含 ppt/word MCP），不会自动加载这份；要用需把同一段复制过去

## 5. 已实现能力（M2）

| 工具 | 行为 |
|---|---|
| `session_open(name, mode, headless, auto_escalate)` | 打开/复用会话；mode = standard/uc/cdp |
| `session_attach(name)` | 返回已有会话信息（挂起会自动恢复） |
| `session_list()` | 列出当前 agent 可见会话 |
| `session_close(name)` | 关闭并释放浏览器（仅 owner） |
| `session_share(name, agent, mode, ttl)` | read/write/revoke 共享，可选 TTL |
| `session_escalate(session, mode)` | standard → uc → cdp，同 profile 重启并恢复 URL |
| `navigate(session, url, wait_until, settle_timeout, min_nodes)` | 导航；等待首屏后返回快照与 challenge |
| `reload` / `back` / `forward` | 刷新/历史导航，返回快照 |
| `viewport(session, width, height)` | 设置窗口并返回实际视口 |
| `snapshot(session)` | 返回当前页面语义快照 |
| `page_info(session)` | URL、标题、`doc_id`、`readyState`、challenge |
| `element_info(session, ref｜selector, kind)` | rect、computed style、祖先链、遮挡 |
| `query(session, selector, kind, limit)` | CSS/XPath 查询，登记临时 ref |
| `wait_for(session, text/selector/ref/url/..., timeout)` | 条件等待（AND） |
| `console_logs(session, level, text_contains, limit, clear)` | console 日志 |
| `network_logs(session, url_contains, limit, clear)` | 网络请求概览 |
| `js_eval(session, expression, await_promise, timeout, max_chars)` | 受控 JS 表达式 |
| `screenshot(session, ref, full_page, annotate, clip, format, quality)` | image content + hash/等待元数据 |
| `click(session, ref, button, count, full)` | 左键/右键单击、左键双击 |
| `click_at(session, x, y, button, count, full)` | 按视口坐标点击 |
| `type(session, ref, text, clear, submit, full)` | 清空后输入，可选 Enter 提交 |
| `select(session, ref, option, full)` | 原生 select，按 value 或可见文本匹配 |
| `press(session, keys, ref, full)` | Enter/Tab/Escape/方向键/F1-F12/单字符/组合键 |
| `hover(session, ref, full)` | 鼠标悬停 |
| `scroll(session, ref, dy, full)` | 页面滚动或滚动元素到视口中央 |
| `dialog(session, action, text, full)` | 处理原生 alert/confirm/prompt |

`navigate` / `session_escalate` / `screenshot` 及所有动作支持 `settle_timeout` 覆盖；`navigate` 额外支持 `wait_until` / `min_nodes`。

- URL 策略：仅 http/https；拒绝 URL 内凭据；无 scheme 自动补 `https://`
- 浏览器池：`threading.BoundedSemaphore(4)`；第 5 个请求最多等 30s，然后 `resource_busy`
- 会话级 actor 线程：命令串行，避免 WebDriver 竞态
- 动作默认只返回 diff；`full=true` 强制完整快照
- `stale_ref` 错误自动附最新快照、`doc_id`、`url`

### 5.1 动作管线（M1）

每次动作按以下顺序执行：

1. `_assert_doc`：当前 `data-mcp-doc` 必须等于会话最近快照的 `doc_id`
2. 原生对话框检测（standard/uc/CDP）：存在则 `dialog_open`
3. `scrollIntoView({block:"center"})`，轮询探测直到 bounding rect 跨两帧稳定
4. 可操作性检查：found / disabled / visible / in_viewport / covered（`elementFromPoint`）/ editable / select
5. 执行动作；Stale 或 not_actionable 重试 2 次（共 3 次尝试）
6. 动作后再次检测原生对话框
7. settle：MutationObserver 静默 300ms + `readyState` + 最近 500ms 无新资源，封顶 `settle_timeout`（默认 5s）
8. 重新采集快照并按 ref 对比，返回 diff

动作响应示例：

```json
{
  "ok": true,
  "action": "type",
  "ref": "e14",
  "doc_id": "d...",
  "settle": {"settled": true, "reason": "quiet", "elapsed_ms": 537},
  "changed": true,
  "diff": {
    "added": [], "removed": [],
    "updated": ["- textbox [e14] value=\"hello\" type=\"text\""],
    "new_refs": [], "removed_refs": [], "updated_refs": ["e14"],
    "change_ratio": 0.012
  }
}
```

全量快照返回条件：导航（`doc_id` 变化）、没有历史快照、`change_ratio > 0.5`、显式 `full=true`；此时响应含 `snapshot` 与 `full_snapshot_reason`。

### 5.2 身份 / ACL / 审计（M2）

- **身份**：`SELSNAP_TOKENS='{"token":"agent"}'` 支持多 token；`SELSNAP_TOKEN` 单 token 映射到 `SELSNAP_AGENT_NAME`（默认 `local`）。未配置 token 时鉴权关闭，所有请求按默认 agent 处理。
- **鉴权**：纯 ASGI middleware 校验每个 HTTP 请求的 `Authorization: Bearer ...`（POST/GET SSE/DELETE）；失败返回 401 JSON。token 只存在于配置与请求头，不写日志/审计。
- **ACL**：会话默认私有；owner 拥有 read/write/close/share；`session_share` 支持 `read` / `write` / `revoke`，`ttl` 秒（上限 30 天），授权按 agent 记录并在访问时惰性过期。写权限不做服务端强锁。
- **审计**：默认写 `var/audit-YYYY-MM-DD.jsonl`，字段：`ts/agent/owner/tool/session/args/ok/error_code/duration_ms/url/doc_id`。`type` 的文本只记录长度与 SHA256 前缀；token/password/secret 等参数键替换为 `***`。写失败只告警，不影响工具。
- **截图**：`screenshot` 返回 MCP image content（PNG）+ JSON 元数据；支持视口/整页/元素，`annotate=true` 用 Pillow 叠加 ref 标签。产物保存在 `var/artifacts/<session>/`（可配 `--artifact-dir`），单图上限 4000 万像素。
- **对话框**：standard/uc 走 Selenium alert API；CDP 注册 `Page.javascriptDialogOpening/Closed` 事件并通过 `Page.handleJavaScriptDialog` 处理。
- **模式升级**：`session_escalate` 关闭当前 driver，以同一 profile 重启到目标模式并恢复 URL；`session_open(auto_escalate=true)` 在导航检测到挑战页时自动升级。每会话 profile 位于 `var/profiles/<name>`，持久 cookie 可跨重启保留。
- **空闲生命周期**：默认 2h 未使用后挂起（关闭浏览器、保留 profile、释放池许可）；再次访问 `get`/`call` 自动恢复并重新采集快照。启动时按 profile 根目录清理孤儿 Chrome，并清理 venv 下父进程已消失的 chromedriver。

### 5.3 AI 调试 dev tools（M3 第一批）

- **渲染等待**：`navigate` / `screenshot` / `session_escalate` 支持 `wait_until=load|domcontentloaded|networkidle|render|none`、`settle_timeout`、`min_nodes`。`render` = readyState complete + MutationObserver/网络静默 + 空壳内容宽限（最多 1.5s 等待 meaningful/text 出现）；实现见 `BrowserBackend.wait_until`。
- **element_info**：`ref` 或 `selector`（CSS/XPath/text）返回 viewport rect、document rect、computed style（position/z-index/display/visibility/overflow/transform/pointer-events）、祖先链、visibility/covered/disabled/checked、attributes。用于弹层定位与布局断言。
- **query**：CSS/XPath/text 查询（`text=资料范围` 简写），最多 50 个匹配，返回临时 `ref` + rect/text/visible/covered；ref 写入 `data-mcp-ref` 并推进会话 ref 计数器，可直接交给 click/type 等动作。适合快照预算裁剪或 ref 失效后的二次定位。
- **wait_for**：text（innerText 包含）/ selector / ref / url（包含）/ network_quiet；条件之间为 AND；支持 `state=visible|attached|hidden`、timeout、poll。超时返回 `timeout` + last_state。
- **截图增强**：`clip={x,y,width,height}`（视口坐标；整页为文档坐标）、`format=png|jpeg`、`quality`、`sha256`；截图前可等待渲染。`ref` 与 `clip` 互斥。
- **snapshot 自动等待**：`snapshot` 首次采集为空时会自动执行一次 `wait_until=render` 并重采，返回 `auto_wait`；可用 `wait_until=none` 关闭。
- **空快照诊断**：`navigate`/`snapshot` 在快照为空时返回 `diagnostics: {empty, reason, hint, stats}`，reason 取值 `no_dom` / `all_hidden` / `no_meaningful_nodes` / `render_budget`，用于区分“未渲染”“全隐藏”“无 role 文本”“预算截断”。

### 5.4 前端调试与导航（M3 dev tools 第二批）

- **console_logs**：返回会话缓冲的 console 条目（time/level/text/source）；支持 level 逗号过滤、文本包含、limit 1..500、clear。standard/uc 来自 `Driver(log_cdp_events=True)` 的 browser 日志，CDP 来自 `Runtime.consoleAPICalled` / `Runtime.ExceptionThrown` / `Log.entryAdded`。
- **network_logs**：返回已完成请求的 method/url/status/ms/mime/error；支持 URL 包含、limit、clear。standard/uc 解析 performance 日志的 Network 事件，CDP 用 Network 事件 handler；请求/响应/完成/失败按 requestId 聚合，未收到响应的 pending 请求不返回。
- **js_eval**：`--js-eval off|readonly|full`（默认 readonly）。readonly 对常见写操作做静态拦截（DOM 写入、事件、导航、存储、网络、定时器、eval/Function），但仍**不是安全边界**；返回 JSON 序列化结果（DOM 节点转 tag/ref/text/rect），有 max_chars 截断与 timeout。写入类表达式在 readonly 下返回 `policy_blocked`。
- **history/viewport**：`reload` / `back` / `forward` 走 `_observe_navigation`，返回快照、challenge、wait；`viewport(width,height)` 设置窗口并返回实际 innerWidth/innerHeight（含滚动条/窗口边框差异）。
- **profile 复用**：`session_open(profile="login")` 使用 `var/profiles/login`；同一 profile 只允许一个活跃会话（`profile_busy`），归属写入 `var/profiles/<profile>.owner`，其他 agent 复用返回 `forbidden`。Chrome 加 `--restore-last-session` 后 session cookie + localStorage 可跨服务重启恢复；重开时只保留当前标签页。

### 5.5 资料抓取与文件流（M3 dev tools 第三批）

- **extract**：`mode=text|table|links`，`selector` 可选（CSS/XPath/text=），缺省 body。text 返回 innerText（max_chars）；table 返回 caption/headers/rows/row_count/column_count/truncated；links 返回 text/href/ref/visible/target。
- **download**：点击 ref 触发下载，轮询会话下载目录（`--download-dir/<session>`）直到 `.crdownload` 完成；返回 name/path/bytes/mtime。只支持页面点击触发的下载。
- **upload**：`paths` 必须位于 `--upload-root` 下；standard/uc 用 `send_keys` 多路径，CDP 用 `send_file`；支持多文件 input。
- **tabs**：`list` / `new` / `switch` / `close`；`new` 可带 url 与 window；target=_blank 弹窗出现在 list 中，按 index 接管。切换/新建/关闭后旧 ref 失效（会话快照状态被清空），需重新 snapshot/query。
- **cookies**：`list` / `export` / `import` / `clear`。export 写入 `--artifact-dir/<session>/cookies-*.json` 并返回 sha256；import 支持 `path`（限制在 upload-root/artifact 目录）或内联 `cookies` 数组；审计只记录 name/domain，不记录 value。
- **wait_for_response**：在 network buffer 中等待已完成响应；支持 `url_contains` / `url_regex`（二选一）、method、status、timeout、poll、clear。`clear` 会清空 network 缓冲后等待新响应。
- **print_to_pdf**：Chrome `Page.printToPDF`，可配 landscape/print_background/paper size/margin；写 artifact 目录，返回 path/bytes/sha256。

## 6. 关键实现细节与坑（务必读）

### 6.1 mcp 2.3.0 是 v2 API，不要按旧文档写

- 服务端：`from mcp.server.mcpserver import MCPServer`
- M2 起用 `app = mcp.streamable_http_app(...)` + `uvicorn.run(app)`，以便挂 Bearer 中间件；不要再调 `mcp.run()`（它内部同样走 `streamable_http_app`）
- 客户端（测试用）：`from mcp.client.streamable_http import streamable_http_client`，返回 `(read, write)` 两元组
- session id 走 HTTP 头 `mcp-session-id`，不在 URL
- 协议版本实测 2025-11-25
- 工具函数是**同步**的，SDK 会放到工作线程执行；我们的会话 actor 再串行化每个浏览器
- dict 返回值会进 `structured_content`（可能包一层 `result`）；smoke 的 `payload()` 兼容两种

### 6.2 WebDriver 与 CDP 的 execute_script 语义不同

- CDP（`sb_cdp`）：按**表达式**求值，不能写 `return {...}`
- WebDriver：需要 `return`，且必须写成 `"return (" + expr + ")"`
- **坑**：`"return\n(expr)"` 会触发 JS 自动分号插入，结果是 `undefined` → Python 收到 `None`（M0 已修）

### 6.3 UC 模式用 `Driver(uc=True)`，不要用 `SB(uc=True)`

- 本机实测：`SB(uc=True)` 能启动/导航，但 `sb.driver.execute_script` 会断连（WinError 10061）
- `Driver(uc=True, binary_location=CFT)` 稳定：Chrome 156 下 sannysoft 31/0，webdriver=false
- `Driver` 不暴露 `solve_captcha`；CAPTCHA 通过升级到 CDP 会话处理（M2）

### 6.4 快照 ref 生命周期

- JS 在 `<html>` 上维护：
  - `data-mcp-doc`：文档 id（导航后重建）
  - `data-mcp-ref-counter`：ref 计数器
- 元素首次出现时写 `data-mcp-ref="eN"`；后续快照复用
- ref 按文档顺序预分配（父节点先于子节点）
- ref 编号按会话跨文档单调递增：新文档从上一文档最大 ref 继续（`SessionActor.next_ref_base`），因此导航后旧 ref 不会误命中新元素
- 导航后 `doc_id` 变化 → 旧 ref 失效；M1 动作工具已强制校验（`stale_ref`）
- 隐藏节点、`aria-hidden="true"`、脚本/样式/SVG 被剔除
- 开放 Shadow DOM 会遍历；跨源 iframe 只保留占位；closed shadow root 不可见
- 结构型 role（document/navigation/list/listitem/table/row/cell 等）不把 innerText 当 name，避免重复

### 6.5 会话与池

- `SessionRegistry.open`：先拿池许可，再查重名；已存在则复用并释放许可
- `SessionActor`：每会话一个线程 + `queue.Queue` + `concurrent.futures.Future`
- 工具调用超时后，命令**仍可能**在 actor 中继续执行，后续命令排队；M2 可考虑超时重启会话
- 没有空闲回收（ADR 计划 2h，未实现）；退出进程才会清理
- `session_close` 会 quit 浏览器并释放池许可

### 6.6 M1 动作实现细节

- **状态**：`SessionActor.last_doc_id / last_tree / last_snapshot_text / last_url`，只在 actor 线程内读写；每次 `navigate`、`snapshot`、动作后的采集都会 `record_snapshot`
- **ref 定位**：统一用 CSS `[data-mcp-ref="eN"]`，三种后端一致；不跨调用传元素句柄
- **动作实现分支**：
  - standard/uc：WebDriver 原生 `element.click()` / `ActionChains.double_click` / `context_click` / `send_keys`；异常按类名与消息翻译成 `stale_ref` / `not_actionable` / `dialog_open`
  - cdp：左键单击用 `sb_cdp.click()`；右键/双击用 `mycdp.input_.dispatch_mouse_event`（`click_count` 1 再 2 触发 dblclick）；输入用 `element.send_keys`；按键用 `dispatch_key_event` + modifiers 位掩码
- **settle 是异步脚本**：`backend.execute_async_script` 对 WebDriver 用 `execute_async_script` 包装 Promise，对 CDP 用 `page.evaluate(await_promise=True)`；动作触发导航时脚本上下文会被销毁，返回 `reason="context_destroyed"`，随后 `wait_document_ready` 等待 `readyState=complete`
- **diff 协议**：结构化 patch + 渲染后的文本行（`added` / `removed` / `updated` 各为行数组，另附 `*_refs`）；按 ref 对比，跨文档导航不计算 diff，直接返回完整快照
- **重试边界**：只重试 `stale_ref`（且不是 doc 不匹配）与 `not_actionable`；每次重试重新滚动、探测、检查。动作执行后若已发生部分输入再重试，可能出现重复输入（已知风险）
- **原生对话框**：standard/uc 用 `switch_to.alert` 检测；CDP 通过 `Page.javascriptDialogOpening/Closed` handler 维护状态。动作打开对话框会返回 `dialog_open` 且不再采集快照
- **性能实测**（demo 页，standard）：click ~0.82s、type ~0.78s、select ~0.78s（smoke_m1 计时，含 settle ~0.5s 与快照）

### 6.7 M2 实现细节与坑

- **鉴权上下文**：`identity.py` 用 ContextVar 保存当前 agent；ASGI 中间件在每个请求开始时 set、结束时 reset。MCP 同步工具由 anyio 线程池执行，会复制 context，所以工具里 `current_agent()` 能看到请求身份。多 token 用 `SELSNAP_TOKENS` JSON，单 token 仍兼容 `SELSNAP_TOKEN`。
- **会话 ACL**：owner/share/TTL 状态在 `SessionActor`；`SessionRegistry.get(session, agent, access)` 是唯一入口，读工具用 `read`、动作/导航/升级用 `write`、close/share 仅 owner。`session_share` 在 server 层再检查 owner。
- **审计包装**：`server._tool` 装饰器包住所有工具（保留 `__signature__`），根据返回 dict/CallToolResult 提取 `ok/error_code/url/doc_id`；`type` 文本只存长度 + SHA256 前 16 位。审计写失败不会影响工具调用。
- **截图返回类型坑**：`from __future__ import annotations` 会让 `-> CallToolResult` 变成字符串注解，MCPServer 无法识别 CallToolResult 特例，会生成 `{"result": ...}` 输出模型导致 `ValidationError`。因此 screenshot 注册时必须 `@_tool(structured_output=False)`，返回 `CallToolResult(content=[ImageContent, TextContent], structured_content=meta)`。
- **截图坐标**：整页截图尺寸等于 `documentElement.scrollWidth/scrollHeight * DPR`，而 `innerWidth` 可能含滚动条；标注/裁剪用 `scrollWidth` 计算 scale，并加 `scrollX/scrollY` 偏移。元素截图先 `scrollIntoView`，再整页截图裁剪。
- **CDP 对话框**：在 open 时注册 `Page.javascriptDialogOpening/JavascriptDialogClosed` handler；打开的对话框会让 Page 命令阻塞，检测到标志后不要再执行普通 JS，直接 `Page.handleJavaScriptDialog`。
- **模式升级 / profile**：`SessionActor.escalate_locked` 只允许在 actor 线程内调用；关闭旧 backend、用同一 `var/profiles/<name>` 新建 backend、恢复 URL。持久 cookie 会保留，但 session cookie（无 expiry）不会。
- **空闲挂起**：`SessionActor.suspend()` 关闭浏览器并保留 profile；registry 释放池许可；`call()` 在检测到挂起时调用 `_resume_hook`（`_ensure_active`）重新申请许可并恢复。suspend 内还有一次 idle 复核，避免浏览器启动期间被误挂起。
- **孤儿清理**：`maintenance.cleanup_orphans` 用 psutil 按 profile 根目录匹配 chrome 命令行；对 venv 下 seleniumbase chromedriver，仅当父进程已消失时清理，避免误杀另一个运行中的 selsnap。

### 6.8 M3 dev tools 实现细节

- **render 等待宽限**：`settle` 只能观察到“当下没有动静”，无法知道未来定时器；`wait_until=render` 在 settle 后若 `meaningful_count==0 && text_len==0`，最多再等 1.5s（受 settle_timeout 约束）等待 SPA 首屏，然后二次 settle。这个宽限是启发式，不是通用保证；更慢/条件复杂的页面用 `wait_for`。
- **DOM 就绪语义**：当前 Driver 使用默认 `pageLoadStrategy=normal`，`driver.get` 已等到 load，因此 `domcontentloaded` 只能 best-effort；若将来需要真正的 early-return，需要改会话级 eager 或 CDP 导航事件。
- **query 与 ref**：`query` 直接写 `data-mcp-ref` 并推进 `data-mcp-ref-counter`；返回的 `ref_counter` 通过 `SessionActor.observe_query` 回写，保证后续快照和跨文档 ref 基数一致。`query` 也会在缺 `data-mcp-doc` 时创建 doc_id，并更新会话 last_doc（清空旧 last_tree），因此 query 返回的 ref 可立即动作。
- **wait_for 轮询**：在 actor 线程内执行 JS 轮询，条件 AND；selector 语法错误立即 `invalid_argument`，其他 JS 错误继续重试直到 timeout。`network_quiet` 用 `performance.getEntriesByType("resource").length` 稳定判断，要求 readyState complete。`wait_for` 的 actor.call 超时按 `max(command_timeout, timeout+10)` 放宽。
- **截图坐标**：clip 使用 CSS 像素；viewport 截图按 `image.width/innerWidth` 缩放，整页按 `image.width/scrollWidth`；ref 截图仍先整页再按 `rect + scrollX/Y` 裁剪。JPEG 在裁剪/标注后转码，返回 `mime_type` 与 sha256。
- **空快照诊断**：`snapshot_diagnostics` 只看统计字段，不重新执行快照；reason 依次按 total/visible/included/rendered 判断。

### 6.9 M3 dev tools 第二批细节

- **日志采集方式**：standard/uc 依赖 `Driver(log_cdp_events=True)` 设置 `goog:loggingPrefs`；`get_log("performance")` 解析 Network 事件，`get_log("browser")` 读取 console。每次 actor 命令结束都会 `poll_logs()`，因此日志会跨工具调用累积；若 `get_log` 不支持（后端/选项不匹配），会置 `_logs_unavailable` 并让工具返回 `enabled: false`。
- **network 聚合**：以 `requestId` 维护 pending entry；response 时入 ring，loadingFinished 更新 ms，loadingFailed 记 error；未响应请求不返回。ring 容量 console 1000 / network 2000，超出丢最旧。
- **CDP 日志域**：open 时注册 Runtime/Network/Log handler，并显式 `Runtime.enable` / `Network.enable` / `Log.enable`；事件回调直接写 LogCollector，不走 actor 线程。
- **js_eval 包装**：表达式通过 `eval(EXPR)` 执行（`EXPR` 由 JSON 注入），结果用带 Element/Node/Error/BigInt/Circular 处理的 replacer 序列化；DOM 元素返回 tag/id/class/ref/text/rect，而不是整棵对象。`await_promise` 用 async IIFE + `execute_async_script`；CDP 的 timeout 用 `asyncio.wait_for`，页面里同步死循环仍可能无法中断，因此不可信页面用 `--js-eval off`。默认是 readonly。
- **profile 归属**：`claim_profile_owner` 用独占创建 `.owner` 文件；已存在且 agent 不同 → `forbidden`，空文件首次写入。profile 占用映射 `_profile_owners` 只在会话关闭/启动失败时释放；挂起会话仍保留占用。
- **viewport**：CDP `set_window_rect`、WebDriver `set_window_size` 设置的是窗口尺寸，不是严格的 viewport；返回实际 innerWidth/innerHeight，agent 应以返回值判断断点是否生效。
- **text 定位**：`text=xxx` 简写会转为 kind=text；遍历 `body *`，排除 script/style/svg 等，按 innerText/textContent/aria-label 做去空白、大小写不敏感包含匹配，并过滤掉有匹配后代的祖先，保留最深层匹配。
- **restore session**：standard/uc 传 `chromium_arg=--restore-last-session`，CDP 传 `browser_args`；打开后关闭多余恢复标签页，只保留当前页。quit 前 sleep 0.1s 给 localStorage/session 状态刷盘。

### 6.10 资料抓取/文件流/标签页细节

- **下载行为**：open 后调用 CDP `Browser.setDownloadBehavior`（standard/uc 失败时回退 `Page.setDownloadBehavior`），目录为 `settings.download_dir/<session>`。`wait_for_new_downloads` 以 baseline（path/bytes/mtime）识别新文件，只把非 `.crdownload`/`.tmp` 文件视为完成；超时返回 `download_timeout` 和 partial 列表。
- **上传路径**：server 层 `_resolve_within` 做白名单校验（`--upload-root`），必须是已存在文件；standard/uc 用 `send_keys("
".join(paths))`，CDP 用 element `send_file(*paths)`。隐藏 file input 也可直接发送，不经过 actionability。
- **tabs 实现**：standard 保存原 active handle，逐个切换读取 URL/title 后恢复；CDP 用 `get_tabs()`/`switch_to_tab()`，新建用 `open_new_tab`。新/切/关后清空 last_doc/last_tree，避免旧 ref 命中另一个 tab。CDP 的 target title 可能滞后，URL 更可靠。
- **cookie 导入导出**：export 用 `Network.getAllCookies`（CDP 用 network.get_all_cookies）；import standard 用 `Network.setCookies`（过滤 CookieParam 字段），CDP 用 `CookieParam` dataclass 并转换 sameSite 枚举。cookie 导出/列表是敏感数据，审计只记录 name/domain。
- **wait_for_response**：复用 network ring buffer；默认会返回调用前已缓冲的匹配响应，若只想等待新响应，先 `network_logs(clear=True)` 或 `wait_for_response(clear=True)` 再触发请求。
- **PDF**：standard/uc 用 `Page.printToPDF` 返回 base64；CDP 用 `page.send(print_to_pdf(...))` 返回 `(data, stream)`，取第一项解码。页面渲染前等待复用 `wait_until`。
- **extract**：表格以 `thead` 最后一行或首行 `th` 为 header，其余行作为 data；不展开 colspan/rowspan。text 定位复用 textMatches（排除 script/style/svg）。

## 7. 已知限制

- 共享写权限不做服务端强锁；多个 agent 同时写同一会话需自行协调
- 审计写本地 JSONL，不做集中日志、签名或防篡改
- 截图上限 4000 万像素；超长页面直接返回 `screenshot_failed`
- 元素截图基于当前整页渲染，不展开 iframe / closed shadow root
- 正常退出时 `--restore-last-session` 可保留 session cookie/localStorage；进程被强杀时仍可能丢失
- 服务重启后会话对象不保留，需要用相同 name/profile 重新 session_open
- `js_eval` readonly 只是静态黑名单，不是安全边界；不可信页面保持 `--js-eval off`
- standard/uc 的 console 文本带 URL/行号前缀；network 只返回已收到响应的请求，ring 超限丢旧日志
- `text=` 只做去空白、大小写不敏感的包含匹配，不做正则；不穿透 iframe/closed shadow root
- `snapshot` 空结果自动等待会增加最长约 settle_timeout 的延迟
- 命令超时后不会自动重启会话（M3）
- 动作后 diff 只按 ref 对比；跨文档导航直接返回完整快照，不做行级 diff
- 自定义下拉（非原生 select）需用 click 序列操作
- `press` 在动作重试时可能重复发送部分按键（已知风险）
- 仅 HTTP 传输，没有 stdio；opencode 用 remote 配置
- 空闲 2h 挂起，但不会删除 profile；profile 会持续占用磁盘
- 跨源 iframe 不展开；closed shadow root 不可见
- `extract` 表格不展开 colspan/rowspan；链接只取 `a[href]`
- `download` 只支持页面点击触发的下载；上传文件必须位于 `--upload-root`
- `tabs` 切换/新建/关闭后旧 ref 失效，需要重新 snapshot/query
- `cookies list/export` 返回明文 cookie value，注意访问控制
- `print_to_pdf` 暂不支持 page_ranges/header/footer
- MCP resources 尚未实现，截图/PDF/下载文件只返回路径
- Windows 优先验证（代码本身未绑定平台，但默认浏览器路径按项目目录）
- 状态：**M3 进行中，不适合生产**

## 8. 下一步：M3 剩余项（建议实施顺序）

> 已完成：dev tools 三批（渲染等待、element_info、query、wait_for、截图、空快照诊断；console/network、js_eval、history/viewport、profile；extract、upload/download、tabs、cookies、wait_for_response、PDF，见 5.3/5.4/5.5）。

1. **iframe / Shadow DOM 完善**
   - 同源 iframe 内联快照与动作（ref 空间不冲突）
   - 跨源 iframe 通过 `snapshot scope=<ref>` 单帧快照；动作在 frame 内定位
   - open shadow root 已由 snapshot 支持；query/element_info 目前不穿透，需补
2. **secret 注入**
   - `${secret:NAME}` 服务端替换（type 的文本不进入模型上下文）
   - secret 只存在服务端配置/环境，不写审计/日志
3. **CAPTCHA best-effort**
   - `captcha_solve(session)`；失败返回截图 + `captcha_present`
   - 区分 Turnstile/reCAPTCHA/hCaptcha 的实测覆盖率
4. **超时重启 / 崩溃恢复**
   - 命令超时或 backend 断开后安全回收 actor，重建 backend（保留 profile），标记会话可恢复
   - 避免超时命令仍在 actor 中继续执行造成竞态
5. **MCP resources（可选）**
   - 把截图/PDF/下载文件暴露为 MCP resources 或 resource link，客户端可直接读取
6. **性能与稳定性**
   - 大 DOM / SPA 快照预算调优；snapshot p50 目标
   - 截图/PDF/动作 p95 纳入 smoke 输出
   - 空闲挂起/恢复的并发测试（池满时恢复返回 `resource_busy`）

验收建议：

- pytest 增加 iframe/secret/timeout 单测
- 后续 smoke 覆盖同源 iframe、secret 替换、CAPTCHA 演示页、超时重启、MCP resources
- 审计确认 secret 与上传路径不泄露

## 9. 验收记录（M2 + M3 dev tools）

- 单测 133 个：`pytest -q`
- smoke_m0 8 项、smoke_m1 16 项、smoke_m2 20 项、smoke_m3 20 项、smoke_m4 16 项、smoke_m5 6 项、smoke_m6 14 项全部通过
- smoke_m2 覆盖：双 agent share/read/write/TTL/revoke、401、审计脱敏、视口/整页/元素截图、`click_at`、`dialog accept`、`session_escalate`、`auto_escalate`、空闲挂起/自动恢复
- smoke_m3 覆盖：延迟渲染等待、首次截图默认等待、clip/JPEG/hash、element_info、query CSS/XPath + 临时 ref 动作、wait_for text/ref/url/network_quiet/超时、空快照 diagnostics、CDP query/element_info
- smoke_m4 覆盖：console/network 采集与过滤、js_eval readonly 拦截、viewport、reload/back/forward、profile 并发占用/跨 agent 隔离/顺序复用、CDP 日志与 js_eval
- smoke_m5 覆盖：navigate 后首次 snapshot 自动等待、text= 定位、js_eval 默认 readonly、服务重启后同 profile 恢复 session cookie + localStorage
- smoke_m6 覆盖：extract text/table/links、download/upload、tabs 新建/切换/关闭/弹窗接管、cookies export/import/clear、wait_for_response、print_to_pdf、cookie 审计脱敏
- 截图实测：viewport 1424x1785、full page 1409x4000、element 220x60；整页标注正常
- 动作实测（demo 页，standard）：click ~0.82s、type ~0.78s、select ~0.78s（含 settle 与快照），满足 p50 < 1.2s
- Chrome 156 stealth 结论（spike，非 SLA）：
  - standard：sannysoft 6/5，browserScan Robot
  - uc：sannysoft **31/0**，BrowserScan Normal
  - cdp：sannysoft **30/0**，BrowserScan Normal
  - CDP Turnstile demo：solve 成功 1.98s（`#captcha-success` 可见）

## 10. Git / 发布状态

- remote：`origin https://github.com/3588044667HZ/selsnap.git`
- 已推送：`743a471`（M0）、`e985a7d`（M1+M2）
- 未提交：M3 dev tools 三批 + 试用修复（elements/waits/logs/js_eval/extract/smoke_m3-m6 等）
- 本地未跟踪：`opencode.json`、`.opencode/`、`.idea/`
- License：MIT
- PyPI 包名 `selsnap` 目前可用（`selenium-mcp` 已被同名项目占用，勿使用）
- 没有 `.gitattributes`；Windows 提交会有 LF→CRLF 警告，属正常

## 12. 历史产物与旧路径

`spikes\` 已提交，包含验证脚本、结果 JSON/MD。注意：

- 这些脚本里仍写着旧路径 `E:\selenium-mcp\...`（项目后来改名为 `E:\selsnap`）
- 归档脚本**不可直接重跑**；结论看 `docs/spike-report-2026-10-30.md`
- profile、下载文件、HTML、PNG/PDF、日志已被 `.gitignore` 排除

## 13. 协作约定（沿用）

- 中文交流；代码注释用中文，只在逻辑不显然时添加
- 不写多余注释与防御性冗余；但 API/外部输入边界要做校验
- 任务清单只用于超过 5 步或跨 3 个文件的任务
- 不主动 commit / push；需要时用户会明确说
- 验证优先于口头结论：改完代码跑 `pytest` 和 smoke

## 14. 待决策问题

1. ~~鉴权身份模型~~：已定 token → agent 映射（`SELSNAP_TOKENS`），单 token 兼容
2. ~~动作后 diff 的协议~~：已定为结构化 patch + 渲染文本行（`added/removed/updated/change_ratio`）
3. ~~全页截图~~：已定 `Page.captureScreenshot(captureBeyondViewport=True)`，元素截图用整页裁剪
4. 是否增加 stdio 传输（如果 opencode 需要 local 模式）
5. 超时重启策略：何时判定 actor 已卡死、是否保留 profile、是否自动恢复
6. 是否发布 PyPI（`selsnap`，当前 0.2.0）、是否需要 GitHub Actions CI
7. 审计是否增加集中式日志/签名，或仅保留本地 JSONL

## 15. 关键参考

- `docs/architecture.md`：9 条决策、工具面、错误协议
- `docs/spike-report-2026-10-30.md`：环境、三模式、MCP SDK、风险
- Playwright MCP（快照 + ref 先例）、SeleniumBase MCP（SeleniumBase 官方）、browser-use（DOM 索引算法）
