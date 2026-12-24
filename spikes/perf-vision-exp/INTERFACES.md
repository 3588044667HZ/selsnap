# perf-vision-exp 内部接口约定

本文件是并行开发的接口契约。核心模块已完成：

- `perfvision/model.py`：`Recording` / `Task` / `Resource` / `LayoutShift` / `Insight` / `Element` / `SourceGroup`，`build_bilibili_like()` 生成 canonical trace（15 个顶层任务 / 30 个任务节点，45 条 overview facts）。
- `perfvision/facts.py`：`Fact(id, scope, text, token)`，`overview_facts(rec)`、`detail_facts(rec, token)`。
- `perfvision/ledger.py`：`expected_ids(rec, scope)`、`check_scope(rec, scope, shown)`、`all_scopes(rec)`。
- `perfvision/questions.py`：`Question`、`build_questions(rec)`（14 题，含 q11/q12/q13 需要 `CALL detail`）。

约定：
- `scope` 取 `"overview"` 或 `"detail:<task_token>"`。
- **信息等量**：每个 scope 的 `facts_shown` 必须精确等于 `expected_ids(rec, scope)`，不能多也不能少。
- 渲染器不得在图上添加 facts 之外的答案提示（如 "biggest bottleneck" 之类结论）。

## 1. `perfvision/render.py`（由渲染线实现）

```python
from dataclasses import dataclass
from PIL import Image
from .model import Recording

@dataclass
class Rendered:
    text: str | None
    image: Image.Image | None
    facts_shown: set[str]

def render_text_overview(rec: Recording) -> Rendered
def render_text_detail(rec: Recording, token: str) -> Rendered
def render_human_overview(rec: Recording) -> Rendered      # image only, text=None, facts_shown == overview ids
def render_llm_overview(rec: Recording) -> Rendered        # image only, text=None, facts_shown == overview ids
def render_human_detail(rec: Recording, token: str) -> Rendered  # image only, facts_shown == detail ids
def render_llm_detail(rec: Recording, token: str) -> Rendered    # image only, facts_shown == detail ids

def render_overview(rec: Recording, arm: str) -> Rendered
    # arm in {"T", "I_H", "I_L"}:
    #   T  -> text overview only, image=None
    #   I_H-> text overview + human overview image
    #   I_L-> text overview + LLM-optimized overview image
    #   facts_shown == expected overview ids

def render_detail(rec: Recording, token: str, arm: str) -> Rendered
    # T  -> text detail only
    # I_H-> text detail + human detail image
    # I_L-> text detail + LLM-optimized detail image
    # facts_shown == expected detail ids
```

硬性要求：

- 纯 Pillow 绘制；字体从 `C:\Windows\Fonts` 选（如 `segoeui.ttf` / `segoeuib.ttf` / `consola.ttf` / `consolab.ttf`），缺失时回退 `ImageFont.load_default()`；不要依赖 matplotlib/浏览器。
- `render_text_overview(rec).text` 必须包含 `overview_facts(rec)` 中每条 fact 的完整内容（可用固定 `[F:id]` 前缀 + fact.text，方便校验与定位）。
- `render_text_detail(rec, token).text` 必须包含 `detail_facts(rec, token)` 每条 fact 的完整内容。
- 图片必须实际编码对应 scope 的全部 facts（标签、数值、token、时间、source、category、shift、insight 等），不得添加 facts 之外的结论性文字/答案提示；`facts_shown` 精确等于该 scope 的 `expected_ids`。
- 图片要有差异明显、可读的布局：
  - `human` 风格：Chrome DevTools Performance 风格（时间轴顺序、类别配色、密集的摘要/分组/资源/偏移/insight 面板、小字号、工具感），目标约 1600x1100 或更大，保证文字在生成分辨率下仍可见。
  - `llm` 风格：LLM 优化布局（高对比、大字号、按耗时排序的 Top tasks 条形/表、直接标注 token/数值/来源/开始时间，独立摘要/分组/资源/偏移/insight 区块，底部可有紧凑时间线带 token），同样覆盖全部 facts。
  - detail 图：针对 `token` 的调用链子树（含 `path.*` 祖先、当前节点、全部后代 task facts），human 用嵌套火焰条/时间轴风格，llm 用大字号缩进树/排序条。对叶子任务也要能渲染（path + 叶节点）。
- 相同输入多次渲染应产生确定性结果（不要随机数/时间戳）。

## 2. `perfvision/provider.py`、`scoring.py`、`runner.py`（由 runner 线实现）

只允许编辑：`perfvision/provider.py`、`perfvision/scoring.py`、`perfvision/runner.py`、`tests/test_runner.py`。

### provider.py

```python
@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

@dataclass
class ChatResult:
    text: str
    usage: Usage
    latency_ms: float

class ProviderError(RuntimeError): ...

class BaseProvider:
    name: str = "base"
    def complete(self, messages: list[dict], question: "Question | None" = None) -> ChatResult: ...

class MockProvider(BaseProvider):
    # 用于跑通 harness：先按题目 expected 生成答案；若 question.detail_ref 存在且当前
    # messages 里还没有 "DETAIL_RESULT" 标记，则返回 "CALL detail <detail_ref>"，
    # 收到 detail 结果后返回 "ANSWER: <expected>"。
    # usage 用字符数//4 粗略估计；latency_ms 很小（如 0.1）。

class OpenAICompatibleProvider(BaseProvider):
    def __init__(self, model: str, base_url: str | None = None, api_key: str | None = None,
                 timeout: float = 120.0, temperature: float = 0.0, max_tokens: int | None = None): ...
    # base_url 默认 env OPENAI_BASE_URL 或 PERFEXP_BASE_URL 或 https://api.openai.com/v1
    # api_key 默认 env OPENAI_API_KEY 或 PERFEXP_API_KEY；缺失时 raise ProviderError("缺少 API key...")
    # POST {base_url}/chat/completions，messages 原样支持 text / image_url data URL；
    # 用 requests（已安装，会自动读取 HTTPS_PROXY/HTTP_PROXY 环境变量）；
    # 解析 choices[0].message.content（str 或 list）与 usage（prompt_tokens/completion_tokens/total_tokens）。
```

消息格式：纯文本时 `content` 为字符串；带图时 `content` 为 OpenAI 兼容的 list：
`[{"type":"text","text":...}, {"type":"image_url","image_url":{"url":"data:image/png;base64,..."}}]`。

### scoring.py

```python
def parse_answer_line(text: str) -> str
    # 取最后一个 "ANSWER:" 之后的内容（可跨行取第一行）；没有则取最后一条非空行；去除 markdown 粗体/反引号

def score(question: Question, raw_text: str) -> tuple[bool, Any]
    # 返回 (correct, parsed_value)
    # number: 提取第一个数字（允许逗号/小数），abs(parsed-expected) <= tolerance（tolerance<=0 用 1e-9）
    # token: 提取答案行中第一个 t/n/e/l/i 前缀 token（忽略 [] 引号 大小写），与 expected 比较
    # tokens: 提取全部 token，按顺序比较列表
    # text: 归一化（小写、去引号/标点/多余空白）后与 expected 或 aliases 匹配（相等或包含均可）
    # 无法解析时返回 (False, None)
```

### runner.py

```python
def generate(out_dir: str | Path) -> dict[str, Any]
    # build_bilibili_like，写 out/trace.json、out/questions.json、out/overview_ih.png、out/overview_il.png
    # 并调用 validate_ledger(rec, out_dir) 做信息账本校验；返回 summary dict（含 ledger 结果）

def validate_ledger(rec: Recording, out_dir: str | Path | None = None) -> dict[str, Any]
    # 校验：
    #   overview: T/I_H/I_L 的 render_overview facts_shown == expected overview ids
    #   text detail: render_text_detail 对所有 task token 的 facts_shown == expected
    #   image detail: 对所有有 children 的 task（至少）render_human_detail / render_llm_detail
    #                的 image-only facts_shown == expected detail ids
    #   render_overview("I_H"/"I_L") 的 image 存在且 image-only facts_shown == expected
    # 失败时返回 {"ok": False, "issues": [...]}；ok 时才返回 ok True。可写 out/ledger_report.json。

def run_eval(out_dir, *, provider, model="mock", repeats=1, arms=("T","I_H","I_L"),
             question_ids=None, max_detail_calls=3, seed=7, temperature=0.0,
             run_id=None) -> dict[str, Any]
    # 若 out/trace.json 不存在先 generate。
    # 对每个 repeat × question：按 seed 随机化 arm 顺序（确定性），新建 messages。
    # system prompt：中文；说明只能依据给定材料；允许输出一行 `CALL detail <task_token>`
    #   下钻（最多 max_detail_calls 次）；最终必须输出 `ANSWER: <答案>`；数值/ token/列表格式说明。
    # 初始 user：render_overview(rec, arm).text + "\n\nQuestion: " + question.prompt
    #   + 图片臂附 image（I_H/I_L 用对应 arm 图）。
    # 若模型输出 CALL detail tX：
    #   - 合法 token 且未超限：append assistant 原文，append user 消息：
    #     "DETAIL_RESULT <token>\n" + render_detail(rec, token, arm).text (+ 图片臂的 detail 图)
    #   - 非法 token：append user 提示 unknown token；继续循环（受总轮次上限保护）
    #   - 超过上限：提示必须直接 ANSWER；继续一次
    # 最终用 scoring.score 打分；记录：
    #   run_id, provider, model, arm, repeat, question_id, answer_type, requires_detail, detail_ref,
    #   answer_raw, parsed, correct, prompt_tokens, completion_tokens, total_tokens,
    #   latency_ms, turns, detail_calls, error
    # 写 out/results/<run_id>.jsonl、<run_id>.summary.json、<run_id>.summary.md；
    # summary 含整体 per-arm（accuracy, mean tokens, mean latency, mean turns）与 per-question per-arm 准确率。
    # provider 异常：记录该 trial error 并设 correct False，不中断整批；若全部 trial 都错则照常输出。
    # 返回 {"ok": True, "run_id": ..., "results_path": ..., "summary_path": ..., "summary": ...}

def main(argv=None) -> int
    # 子命令：
    #   generate --out out
    #   validate --out out
    #   run --out out --provider mock|openai --model <name> --repeats N
    #       [--arms T,I_H,I_L] [--questions q01,q02] [--max-detail-calls 3]
    #       [--temperature 0] [--seed 7] [--run-id id] [--base-url URL] [--max-tokens N]
    #   openai provider 需要 OPENAI_API_KEY / PERFEXP_API_KEY（或环境变量注入），失败给出清晰中文提示与退出码。
```

测试（`tests/test_runner.py`）：

- `score()` 覆盖 number 容差、带 `[t21]` 的 token、token 列表、text 别名、ANSWER 解析、无 ANSWER 回退。
- `MockProvider` 端到端：`generate(tmp)` → `run_eval(tmp, provider=MockProvider(), repeats=2, question_ids=["q01","q11","q12"])`，断言结果数 = 3 arms × 3 q × 2 repeats、全部 correct、q11/q12 的 detail_calls ≥ 1、summary 文件存在、ledger 校验 ok。
- 验证 `OpenAICompatibleProvider` 缺 API key 时报 `ProviderError`；可用 monkeypatch 测试 payload 含 image_url data URL（可选）。

## 3. 目录与运行

在 `F:\selsnap` 下运行：

```powershell
.venv\Scripts\python.exe -m pytest spikes\perf-vision-exp\tests -q
```

在 `F:\selsnap\spikes\perf-vision-exp` 下运行：

```powershell
..\..\.venv\Scripts\python.exe -m perfvision.runner generate --out out
..\..\.venv\Scripts\python.exe -m perfvision.runner validate --out out
..\..\.venv\Scripts\python.exe -m perfvision.runner run --out out --provider mock --repeats 2
```

真实模型运行（示例，需要环境变量）：

```powershell
$env:OPENAI_API_KEY = "..."
$env:OPENAI_BASE_URL = "https://api.openai.com/v1"
..\..\.venv\Scripts\python.exe -m perfvision.runner run --out out --provider openai --model gpt-4.1 --repeats 5
```

## 4. 文件所有权（并行开发，禁止越界修改）

- 渲染线：`perfvision/render.py`、`tests/test_render.py`
- runner 线：`perfvision/provider.py`、`perfvision/scoring.py`、`perfvision/runner.py`、`tests/test_runner.py`
- 核心/README/最终集成：lead（`model.py` / `facts.py` / `ledger.py` / `questions.py` / `README.md` / 集成修复）
