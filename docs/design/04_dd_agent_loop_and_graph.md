# 04 · Step 4 详细设计书：隔离上下文 3 节点分析图、证据验证循环与 LLM 网关

> **所属层级**：Loop（证据验证与退出） + Graph（最小必要编排与上下文隔离）  
> **核心目标**：既不用 `TradingAgents` 那种 12 个节点互相吵架的臃肿辩论图，也杜绝“同一个模型既看新闻又看图、既当选手又当裁判”的认知污染与自夸漏洞。

---

## 1. 统一异步 LLM 网关（`src/llm/client.py`）

借鉴 [E:\TradingAgents\tradingagents\llm_clients](file:///E:/TradingAgents/tradingagents/llm_clients) 的多厂商解耦设计，构建轻量直连网关：

### 1.1 接口协议
```python
from pathlib import Path
from typing import Type, TypeVar
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

class LLMUsage(BaseModel):
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    estimated_cost_usd: float

class LLMResponse(BaseModel):
    parsed: BaseModel
    usage: LLMUsage
    raw_text_hash: str

class LLMGateway:
    async def generate_structured(
        self,
        role: Literal["fast", "vision_pa", "reasoning_review"],
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
        image_paths: list[Path] | None = None,
        temperature: float = 0.1,
        timeout_sec: float = 45.0,
    ) -> tuple[T, LLMUsage]: ...
```

### 1.2 核心治理能力
1. **原生 Structured Output 强制约束**：
   - Gemini (`google-genai`) → `response_mime_type="application/json"` + `response_schema`
   - OpenAI / DeepSeek / OpenAI-compatible → `response_format` JSON Schema
   - Anthropic (`anthropic`) → 强制单 Tool Call Schema 约束
   - 统一封装 `normalize_content`，兼容推理模型输出的多块内容。
2. **多模态视觉适配**：仅 `vision_pa` 角色允许传入 `image_paths`（`analysis_view.png`），自动编码 Base64 / 校验分辨率上限（避免超大图片消耗过多视觉 Token）。
3. **弹性容错与日预算守卫**：
   - 瞬态网络/429/5xx 错误：指数退避重试 2 次（`2s -> 6s`）；若配置了备用模型（`fallback_model`），超时或连续失败自动切换备选 Provider。
   - **每日成本硬熔断**：每次调用前先检查 `daily_spend_usd < LLM_DAILY_BUDGET_USD`；超额时直接抛出 `BudgetExceededError`，阻断新分析并向管理员发 Bot 警告。

---

## 2. 节点 B：纯 PA 分析员（`src/agents/pa_analyst.py`）

### 2.1 严格的上下文隔离设计（Clean-Room Isolation）
交易中最致命的心理偏差是“**先看了看多新闻，然后强行在图表上找做多形态**”。因此节点 B 在架构层被物理隔离在洁净室里：
- **允许输入（Whitelist）**：
  1. 动态切片后的本地 PA 规则文档（`knowledge/pa_rules/`）；
  2. `PAStructureSnapshot`（纯代码算出的多周期结构、ATR、关键位、最近 10 根闭合 K 线特征、Pine 信号）；
  3. 标注 K 线图 `analysis_view.png`（左 HTF + 右 LTF，带 `B-4..B0` K 线序号）；
  4. （仅重试轮次）上轮 `HardRuleValidator` 返回的结构化错误清单 + 历史 `dead_ends`。
- **绝对禁止输入（Blacklist，代码审计与单元测试强制断言）**：
  - 禁止传入任何 `MacroStateBoard`、`MacroEvent`、Telegram 频道原文、情绪评分或新闻标题！

### 2.2 输出契约（`PurePASetup`）
```python
class PurePASetup(BaseModel):
    has_valid_setup: bool = Field(
        description="仅当完全满足本地 PA 规则且无任何 never 红线时才为 true；模糊不清必须为 false"
    )
    direction: Literal["LONG", "SHORT", "NONE"]
    setup_name: str = Field(description="命中的本地策略名称，无机会时填 NONE")
    htf_bias: Literal["BULLISH", "BEARISH", "RANGE"]
    signal_bar_label: Optional[str] = Field(
        default=None, description="触发信号的 K 线编号，例如 B0 或 B-1"
    )
    key_level_context: str = Field(description="当前价格与关键位/流动性池的交互事实")
    entry_type: Literal["MARKET", "LIMIT", "STOP", "NONE"]
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit_1: Optional[float] = None
    take_profit_2: Optional[float] = None
    invalidation_condition: str = Field(description="明确到具体价位或K线收盘破坏的失效条件")
    matched_rule_ids: list[str] = Field(default_factory=list)
    rejected_because: Optional[str] = Field(
        default=None, description="当 has_valid_setup=false 时简述未满足的条件"
    )
    pa_evidence_bullets: list[str] = Field(
        max_length=5, description="按客观图表事实列举证据（最多5条）"
    )
```

---

## 3. 证据验证循环与同错熔断算法（`src/agents/pipeline.py`）

严格遵循文章中的 Loop 退出准则：**Don't loop on confidence, loop on evidence**，并且**相同错误出现两次立即中止（Same result twice -> Exit）**。

### 3.1 Loop 核心执行伪代码
```python
MAX_PA_ATTEMPTS = 2  # 首次生成 + 最多 1 次定点修正（避免模型为了凑通过而硬编造不合理价位！）

dead_ends: list[str] = []
seen_error_signatures: set[tuple[str, ...]] = set()
repair_feedback: str | None = None
frozen_pa: PurePASetup | None = None

for attempt in range(1, MAX_PA_ATTEMPTS + 1):
    pa_setup, usage = await pa_analyst.analyze(
        snapshot=snapshot,
        chart_path=analysis_chart_path,
        rule_bundle=rule_bundle,
        repair_feedback=repair_feedback,
        dead_ends=dead_ends,
    )
    trace.record_pa_attempt(attempt, pa_setup, usage)

    # 情况 1：模型诚实判断无标准机会 -> 正常结束，不重试
    if not pa_setup.has_valid_setup:
        return PipelineOutcome(decision="NO_TRADE", trace=trace)

    # 情况 2：进入 Python 确定性硬校验
    val_result = validator.validate_pa_setup(pa_setup, snapshot, instrument)
    trace.record_validation(attempt, val_result)

    if val_result.passed:
        # 通过确定性证据检验！立即冻结该产物，后续节点只读不可篡改
        frozen_pa = pa_setup.model_copy(deep=True)
        break

    # 校验未通过：生成错误签名检测“同错熔断”
    err_sig = tuple(sorted(f"{i.rule_id}:{i.location}" for i in val_result.issues))
    if err_sig in seen_error_signatures:
        trace.mark_circuit_broken("SAME_VALIDATION_ERROR_TWICE")
        return PipelineOutcome(decision="NO_TRADE", trace=trace)
    seen_error_signatures.add(err_sig)

    # 构造精准的 Expected vs Saw 反馈（而非笼统的“请重做”）
    dead_ends.append(f"attempt {attempt}: entry={pa_setup.entry_price}, sl={pa_setup.stop_loss}, tp1={pa_setup.take_profit_1}")
    repair_feedback = format_expected_vs_saw(val_result.issues)

if frozen_pa is None:
    return PipelineOutcome(decision="NO_TRADE", trace=trace)
```

> [!IMPORTANT]
> **为什么把 `MAX_PA_ATTEMPTS` 默认设在 `2`（而不是 5 次）？**
> 在交易场景中，如果一个 Setup 第一次就被硬校验器打回（比如盈亏比不够或止损位置不合理），给模型 1 次检查是不是写错价位或选错结构点的机会是合理的；但如果反复打回 3~5 次，模型会为了“讨好校验器通过测试”而人为把 TP 拉得不切实际或把 SL 缩得极窄！因此严格限制重试次数，**宁可错过（`NO_TRADE`），绝不逼 AI 编造假 Setup**。

---

## 4. 节点 C：宏观融合与魔鬼代言人（`src/agents/macro_reviewer.py`）

当节点 B 的输出通过硬校验并被**冻结（Frozen）**后，系统开启一个**全新独立上下文**调用节点 C（推荐配置不同厂商或独立推理模型以进一步降低同源盲区）。

### 4.1 节点 C 的职责与权责边界
- **只读权限**：节点 C **无权修改**节点 B 已经通过检验的 `entry_price`、`stop_loss`、`take_profit_1`（防止宏观情绪篡改技术结构止损位！）。
- **核心任务**：
  1. 结合该资产类的实时 `MacroStateBoard`（当前主线叙事 + 活跃高权重电报事件 + 即将到来的风险窗），评估宏观面与该 PA 方向是**顺风共振**、**中性无冲突**、**轻度逆风**还是**重大宏观硬冲突**；
  2. **强制魔鬼代言人（Devil's Advocate）**：无论看起来多完美，强制找出至少 **2 条可能让这笔交易止损的具体风险理由**（例如“距离美盘开盘仅 25 分钟存在扫流动性风险”、“近期电报多次出现美联储官员鹰派表态与做多黄金冲突”）；
  3. 依据下表给出最终执行评级与建议风险仓位：

### 4.2 四级宏观融合裁定矩阵

| PA 状态（已冻结） | 宏观状态板共振度 | 风险时间窗检查 | 节点 C 裁定 (`verdict`) | 建议风险仓位 | 下游动作 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 通过硬校验 | **顺风共振** (`ALIGNED`) | 无临近高危数据 | `APPROVE_FULL` | `1.0R` | 高优推送图文卡片 + 模拟盘建单 |
| 通过硬校验 | **宏观中性** (`NEUTRAL`) | 无临近高危数据 | `APPROVE_FULL` | `1.0R` | 标准推送图文卡片 + 模拟盘建单 |
| 通过硬校验 | **轻度逆风** (`CONFLICT_MINOR`) | 无临近高危数据 | `APPROVE_REDUCED_SIZE` | `0.5R` | 推送图文卡片（醒目标红逆风警示）+ 模拟盘按 0.5R 建单 |
| 通过硬校验 | **事件博弈/待确认** | 距中级数据较近 | `WAIT_FOR_CONFIRMATION` | `0R` | 仅发观察预警，不计入正式模拟仓位 |
| 通过硬校验 | **重大宏观硬冲突** (`CONFLICT_MAJOR`) 或 命中静音风险窗 | 重大数据前 30m 内 | `VETO` | `0R` | 拦截否决，仅写入 Trace 供复盘对比（可验证“宏观否决到底帮我躲了多少坑”） |

> [!TIP]
> **影子追踪（Shadow Tracking for VETO）**：连被节点 C `VETO` 掉的纯 PA Setup 也会完整留在 `analysis_runs` 里！月底复盘时可以一键统计“如果当时没听宏观否决会亏还是赚”，用客观数据检验你的电报宏观频道到底是**正 Alpha** 还是**反指噪音**！

---

## 5. 去重、冷却与全链路 Trace 重放

1. **计划去重（Signal Deduplication）**：若同一品种同一方向已有处于 `PENDING`/`OPEN` 状态的同级别模拟单，且新信号与原单入场区重叠度 `> 70%`，不重复推送，仅在必要时追加状态备注。
2. **离线重放调试器（`tools/replay_run.py`）**：
   - 输入任意历史 `run_id`（`uv run python tools/replay_run.py --run-id <id>`），直接从 SQLite `analysis_runs` 加载当时冻结的快照、图表、加载过的规则文件与宏观看板，允许你在本地修改某条规则或换一个新模型重跑对比输出差异，且绝不触发真实 Telegram 推送。
