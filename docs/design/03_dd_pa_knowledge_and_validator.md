# 03 · Step 3 详细设计书：本地 Price Action 知识编译与“写两遍”硬校验引擎

> **所属层级**：Harness（规则地图 + 确定性护栏）  
> **核心理念**：落实《Harness, Loop, Graph》中的 **“Write It Twice（写两遍）”** 原则——任何只靠提示词口头嘱咐的交易纪律，早晚会被大模型遗忘；每一条重要的 Price Action 纪律都必须**既写成 AI 易读的规则指南（Guide），又写成 AI 无法绕过的 Python 硬检查（Check）**。

---

## 1. 四类本地 PA 资料的标准化入库流水线

你手头的 PA 资料同时覆盖 **文档/PDF、复盘截图、口述/笔记规则、TradingView Pine Script**。本模块通过半自动工具 `tools/ingest_pa_knowledge.py` + 人工共审，将其编译为系统的“唯一真相源（Single Source of Truth）”：

```mermaid
flowchart LR
    S1["1. 文档 / PDF / 笔记"] --> ING["ingest_pa_knowledge.py\n(提取 + 规则编号 + 冲突检测)"]
    S2["2. 复盘图表 / 交易截图"] --> ING
    S3["3. 口述 / 零散体系规则"] --> ING
    S4["4. TradingView Pine Script"] --> TRANS["Pine -> Python 确定性转译\n+ TV CSV 数值对齐验证"]

    ING --> REV{"人工逐条共审\n(确认边界、剔除矛盾)"}
    TRANS --> REV

    REV --> G1["第一遍 Guide:\nknowledge/pa_rules/*.md\n(规则地图 + 编号条文)"]
    REV --> G2["第二遍 Check:\nsrc/pa_engine/indicators.py\n& validator.py (硬代码护栏)"]
    REV --> G3["验收黄金题库:\nknowledge/golden_cases/\n(历史截图 + 标准答案)"]
```

---

## 2. 第一遍（Guide）：模块化规则知识库规范

### 2.1 为什么用“规则地图（Map）”而不是一整本大手册？
上下文窗口是模型的**注意力预算**。如果每次分析都把 3 万字交易笔记一股脑塞进 System Prompt，模型会产生严重注意力稀释，甚至把震荡市规则和趋势市规则混为一谈。因此采用 **索引地图 + 模块切片** 结构：

```text
knowledge/pa_rules/
├── INDEX.md                 # <= 80 行总地图：规则编号索引、场景路由表、优先级顺序
├── 01_market_structure.md   # 趋势定义、回撤深度、BOS/CHoCH、震荡区间判定
├── 02_key_levels.md         # 支撑阻力、供需区、流动性扫损、Session 高低点定义
├── 03_entry_setups.md       # 每个具体入场模型（含前置条件、信号K标准、挂单方式）
├── 04_exit_and_rr.md        # 止损放置位置、TP1/TP2 选点、保本移损与时间止损
└── 05_never_rules.md        # 一票否决清单（严禁开单的所有硬性红线）
```

### 2.2 强制规则编号协议（Rule ID Contract）
每条规则必须拥有唯一不可变 ID，便于模型引用、`validator.py` 校验存在性、以及模拟盘统计“哪条规则最赚钱/最亏钱”：

- `PA-STR-001` ~ `099`：市场结构与大小周期规则（例如 `PA-STR-001`: 4H 明确下降趋势下，15M 仅在回踩阻力区且出现看跌信号 K 时做空）
- `PA-KEY-001` ~ `099`：关键位与流动性规则（例如 `PA-KEY-003`: 扫损前日高点 PDH 后实体收回区间内视为假突破流动性获取）
- `PA-ENT-001` ~ `099`：入场 Setup 模型（例如 `PA-ENT-001`: 趋势二次回踩 EMA20 + 强实体吞没确认）
- `PA-EXT-001` ~ `099`：止损与止盈规则（例如 `PA-EXT-002`: 止损必须放在信号结构极值外至少 `0.2 * ATR`）
- `PA-NEV-001` ~ `099`：绝对禁止清单（例如 `PA-NEV-001`: 严禁在区间中轴 30%~70% 位置追单；`PA-NEV-002`: 严禁在重磅 CPI/NFP 前 30 分钟内新开仓）

### 2.3 动态切片加载策略
在调用节点 B（纯 PA 分析员）前，代码先根据 `indicators.py` 算出的当前市场状态（趋势 vs 震荡、顺势 vs 关键位反转）自动装配最相关的规则模块：
- **必载模块**：`INDEX.md` + `04_exit_and_rr.md` + `05_never_rules.md`（永远不可省略）；
- **按需模块**：始终加载 `01_market_structure.md`、`02_key_levels.md` 与当前市场状态匹配的 `03_entry_setups.md` 片段，严格将规则文本控制在 **2,000 ~ 2,500 tokens** 以内，保持模型注意力高度集中。

---

## 3. Pine Script 转译与确定性 PA 结构计算（`src/pa_engine/indicators.py`）

### 3.1 Pine Script → Python 转译铁律
1. **零未来函数（No Look-ahead Bias）**：Swing High/Low（分形点）确认必须显式计入右侧确认延迟 `right_bars`（例如 `ta.pivothigh(high, 5, 5)` 只有在第 `t + 5` 根 K 线闭合后才能被系统看见，绝不在 `t` 时刻偷看未来）。
2. **数值对齐测试**：从你的 TradingView 导出 500 根历史 K 线及原 Pine Script 输出列（CSV），编写 `tests/unit/test_pine_parity.py` 逐 Bar 比对 Python 计算结果与 TradingView 输出，要求关键信号 Bar 匹配率 **100%**、浮点误差 `< 1e-6`。

### 3.2 确定性结构快照模型（`PAStructureSnapshot`）
凡是能用代码精确算出来的数值事实，全部先算好再喂给大模型，杜绝大模型“肉眼估算价格”产生幻觉：

```python
from typing import Literal, Optional
from pydantic import BaseModel

class KeyLevelZone(BaseModel):
    level_id: str                         # 如 "HTF_RES_01", "PDH", "ASIA_LOW"
    kind: Literal["RESISTANCE", "SUPPORT", "SUPPLY", "DEMAND", "PDH", "PDL", "SESSION_HIGH", "SESSION_LOW", "FVG_BULL", "FVG_BEAR"]
    price_low: float
    price_high: float
    timeframe: str
    touches: int
    distance_in_atr: float                # 当前价距该区域多少倍 ATR（正数在上方，负数在下方）

class BarFeature(BaseModel):
    label: str                            # "B-4" .. "B0"（与标注 K 线图上的编号 1:1 对应）
    open: float
    high: float
    low: float
    close: float
    body_ratio: float                     # |close - open| / (high - low)
    upper_wick_ratio: float
    lower_wick_ratio: float
    is_bull: bool
    patterns: list[str]                   # ["PIN_BAR_BULL", "ENGULFING_BEAR", "INSIDE_BAR", "OUTSIDE_BAR"]

class PAStructureSnapshot(BaseModel):
    symbol: str
    asset_class: str
    htf_timeframe: str
    ltf_timeframe: str
    current_price: float
    bid: float
    ask: float
    atr_14_ltf: float
    atr_14_htf: float
    ema20_ltf: Optional[float] = None
    ema20_htf: Optional[float] = None
    htf_structure: Literal["UPTREND", "DOWNTREND", "TRADING_RANGE"]
    ltf_structure: Literal["UPTREND", "DOWNTREND", "TRADING_RANGE"]
    recent_bos_choch: list[str]           # 最近 20 根内已确认的结构突破事件
    nearest_key_levels: list[KeyLevelZone]
    recent_bars: list[BarFeature]         # 最近 10 根闭合 K 线特征，供精确引用
    range_position_pct: float             # 当前价在近期波段区间中的百分位 (0.0=底, 1.0=顶)
    custom_pine_signals: dict[str, object]# 移植自用户 Pine Script 的专属信号输出
```

---

## 4. 第二遍（Check）：确定性硬校验引擎（`src/pa_engine/validator.py`）

节点 B 输出的每一份 `PurePASetup`，只要 `has_valid_setup == True`，都必须通过下列 **10 条确定性 Python 校验规则**。任何一条失败均生成精准结构化反馈，绝不允许带病流向节点 C 或推送给用户。

### 4.1 校验规则清单

| 规则代码 | 校验维度 | 确定性判定逻辑 | 失败反馈示例（`Expected vs Saw`） |
| :--- | :--- | :--- | :--- |
| `VAL-001` | 价格几何合法性 | LONG 必须 `SL < Entry < TP1 (<= TP2)`；SHORT 必须 `SL > Entry > TP1 (>= TP2)` | `EXPECTED: SL < Entry < TP1 for LONG; SAW: SL=2660 >= Entry=2650` |
| `VAL-002` | 净盈亏比硬门槛 | 扣除 `typical_spread + 2 * commission` 后精确计算 `net_rr >= min_rr`（默认 `2.0`，从 `risk_guards.yaml` 读取） | `EXPECTED: net_rr >= 2.00; SAW: net_rr=1.42 (Entry=2650, SL=2638, TP1=2667)` |
| `VAL-003` | 止损宽度 ATR 边界 | `min_sl_atr * ATR <= |Entry - SL| <= max_sl_atr * ATR`（默认 `0.3 ~ 3.5 ATR`） | `EXPECTED: SL distance in [1.8, 21.0] (0.3~3.5 ATR); SAW: 0.7 (too tight)` |
| `VAL-004` | 入场价格现实性 | 市价单 `Entry` 必须在当前市价 `± 0.25 ATR` 内；限价单不得已穿破或偏离超过 `max_limit_distance_atr` | `EXPECTED: LIMIT entry within 2.0 ATR of 91200; SAW: 87000 (4.8 ATR away)` |
| `VAL-005` | 规则编号真实性 | `matched_rule_ids` 非空，且每一个 ID 均真实存在于已加载的 `knowledge/pa_rules/` 索引中 | `EXPECTED: valid rule IDs from INDEX.md; SAW: unknown ID 'PA-ENT-999'` |
| `VAL-006` | 结构止损外置保护 | 止损价不得落在最近有效结构摆动点（Swing Low/High）内侧（需预留结构保护缓冲） | `EXPECTED: LONG SL below recent swing low 2641.2; SAW: SL=2644.0` |
| `VAL-007` | 区间中轴禁止追单 | 若当前为 `TRADING_RANGE` 且启用了 `PA-NEV-001`，`range_position_pct` 落在 `[0.35, 0.65]` 时硬否决 | `EXPECTED: Range trade near extremes (<0.35 or >0.65); SAW: mid-range 0.52` |
| `VAL-008` | 大周期逆势门禁 | 若 `direction` 与 `htf_structure` 相反，必须同时命中规则库允许的“逆势反转 Setup ID”，否则拦截 | `EXPECTED: Counter-HTF trade requires reversal rule (PA-ENT-REV-*); SAW: trend continuation rule` |
| `VAL-009` | 重大宏观静音窗拦截 | 校验 `MacroStateBoard.upcoming_risk_windows`：若距重大数据发布处于禁开仓窗内，硬拦截新单 | `EXPECTED: No active high-impact risk window; SAW: US CPI in 18 mins` |
| `VAL-010` | 失效条件完备性 | `invalidation_condition` 必须包含具体价位或结构破坏条件，禁止模糊措辞（如“行情不好时离场”） | `EXPECTED: Explicit price/structure invalidation; SAW: generic prose` |

> [!NOTE]
> **关于 `VAL-009`（静音窗拦截）与上下文隔离的兼容**：`VAL-009` 由确定性 Python 代码在节点 B 外部执行（或在进入节点 C 门禁处执行），**不会把任何电报文本透露给节点 B 的大模型**，既保证了硬风控拦截，又不破坏节点 B 的纯技术面上下文隔离。

### 4.2 校验器核心接口签名

```python
class HardRuleValidator:
    def __init__(self, risk_guards: RiskGuardConfig, valid_rule_ids: set[str]):
        self.guards = risk_guards
        self.valid_rule_ids = valid_rule_ids

    def validate_pa_setup(
        self,
        setup: PurePASetup,
        snapshot: PAStructureSnapshot,
        instrument: InstrumentConfig,
    ) -> ValidationResult:
        """纯确定性校验：零外部 IO、零随机性、可 100% 单元测试覆盖"""
```

---

## 5. 黄金案例验收题库规范（`knowledge/golden_cases/`）

每条复盘截图或历史案例组织为一个自包含目录，用于客观衡量系统到底准不准：

```text
knowledge/golden_cases/
└── case_001_xauusd_pdh_sweep_short/
    ├── meta.yaml            # 品种、时间、你的标准答案(SHOULD_TRADE/SHOULD_SKIP)、预期方向、预期SL/TP区间、核心考察规则ID
    ├── htf_candles.csv      # 当时时刻截断的大周期历史 K 线（零未来数据）
    ├── ltf_candles.csv      # 当时时刻截断的执行周期历史 K 线
    ├── macro_snapshot.json  # 当时模拟的宏观状态板（可选）
    └── reference_chart.png  # 你原始的复盘截图（供人工对照）
```

每次你调整了某条 PA 规则、更新了 Pine 转译逻辑、或者切换了大模型，只需跑一遍 `uv run pytest tests/golden_eval -m golden_eval`，就能立刻量化看到**准确率是提高了还是退化了**，彻底告别凭感觉调提示词。
