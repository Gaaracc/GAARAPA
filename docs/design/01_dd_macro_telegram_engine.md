# 01 · Step 1 详细设计书：Telegram 实时财经采集与宏观状态板引擎

> **所属层级**：Harness（实时宏观环境与持久化状态记忆）  
> **解决痛点**：彻底替代 `E:\TradingAgents` 每次手动运行才拉取滞后新闻的批处理模式，建立 24/7 低延迟、低 Token 消耗、抗噪音的实时宏观基本面大脑。

---

## 1. 模块边界与职责

本步骤由 4 个解耦子模块组成，运行在 `TelegramListenerService` 与 `MacroProcessorService` 两个协程服务中：

1. **`tg_listener.py`**：通过 Telethon MTProto 只读监听指定财经频道，将原始消息推入 `EventBus`，负责断线重连与冷启动回补。
2. **`prefilter.py`**：执行 **0-Token 确定性清洗、广告拦截、跨频道滑动窗口去重与共振加权**。
3. **`extractor.py`**：调用低成本快模型（`fast_model`）将高价值文本抽取为强类型 `MacroEvent`。
4. **`state_board.py`**：维护分资产大类（`crypto` / `fx_gold` / `us_equity`）的**增量宏观状态板**、自动清理过期旧闻、识别重大风险时间窗，并在检测到高冲击事件时触发主动重评。

---

## 2. 数据流与时序设计

```mermaid
sequenceDiagram
    participant CH as Telegram 财经频道
    participant TL as tg_listener (Telethon)
    participant PF as prefilter (0-Token)
    participant DB as SQLite WAL
    participant EX as extractor (Fast LLM)
    participant SB as state_board
    participant BUS as EventBus

    CH->>TL: NewMessage (实时推送)
    TL->>TL: 校验 channel_id 在白名单内
    TL->>BUS: emit RawTelegramMessageEvent
    BUS->>PF: consume event
    PF->>PF: 清洗URL/广告词拦截
    PF->>DB: 查 4h 内 content_hash / SimHash
    alt 广告或无关内容
        PF->>DB: 记录 DROPPED_AD / DROPPED_IRRELEVANT
    else 4h内重复快讯(他台转发)
        PF->>DB: 合并来源计数 (+source_count, 提升共振权重)
    else 全新有效消息
        PF->>DB: 写入 tg_raw_messages (PASSED)
        PF->>EX: 提交结构化抽取
        EX->>EX: XML沙箱隔离 + Structured Output
        EX->>DB: 写入 macro_events (含 expires_at)
        alt impact_score >= 3
            EX->>SB: 请求增量更新对应资产状态板
            SB->>DB: 更新 macro_state_snapshots
        end
        alt impact_score >= 4 (重大突发)
            SB->>BUS: emit HighImpactMacroEvent (触发行情侧紧急复评)
        end
    end
```

---

## 3. 详细组件设计

### 3.1 频道治理配置（`config/telegram_channels.yaml`）

支持按频道特点精细配置权重、语言与噪音特征，避免把高质量宏观快讯和普通闲聊频道混为一谈：

```yaml
global_settings:
  lookback_minutes_on_startup: 60     # 重启后仅回补最近 60 分钟未处理消息，防刷爆 API
  dedup_window_hours: 4               # 跨频道同事件去重时间窗
  min_text_length: 18                 # 过滤纯表情/“起飞”/“砸盘”等无信息量短句
  max_messages_per_minute_llm: 20     # LLM 抽取令牌桶限流，防突发风暴烧预算
  ad_block_patterns:
    - "(?i)(注册返佣|邀请码|限时福利|点击领|VIP群|带单|推广|sponsor)"
    - "t\\.me/\\+[A-Za-z0-9_-]+"

channels:
  - id: "@jin10data_sample"           # 支持 @username 或数字 -100xxxxxxxxxx
    alias: "金十宏观快讯"
    tier: "tier1_wire"                # tier1_wire | tier2_research | tier3_alpha
    weight: 1.5                       # 可信度权重 (0.5 ~ 2.0)
    asset_hints: ["fx_gold", "us_equity", "crypto"]
    language: "zh"
    enabled: true

  - id: "@macro_news_en_sample"
    alias: "Macro Wire EN"
    tier: "tier1_wire"
    weight: 1.6
    asset_hints: ["fx_gold", "us_equity"]
    language: "en"
    enabled: true

  - id: "@crypto_onchain_sample"
    alias: "Crypto Breaking"
    tier: "tier2_research"
    weight: 1.2
    asset_hints: ["crypto"]
    language: "en"
    enabled: true
```

### 3.2 只读监听与防风控机制（`src/macro/tg_listener.py`）

- **启动解析与缓存**：启动时一次性解析 `@username` 为数字 `entity_id` 并缓存，避免频繁调用 `ResolveUsernameRequest`。
- **严格只读硬边界**：只使用 `client.on(events.NewMessage)` 和启动时一次有限 `iter_messages(limit=30, offset_date=...)` 做断线补洞；代码中严禁引入或调用任何发消息/点赞/加群方法。
- **异常恢复策略**：
  - `FloodWaitError(seconds)`：严格遵守 Telegram 返回的等待秒数 `await asyncio.sleep(e.seconds + 2)`，记录告警日志，绝不硬重试；
  - 网络断开 / 代理抖动：指数退避重连（`5s -> 15s -> 45s -> 120s`，上限 5 分钟），连续断线超过 10 分钟通过写端 Bot 向用户发系统告警。
- **多媒体消息处理**：若财经频道发出“重要数据截图 + 短文字”，`tg_listener` 提取 `message.raw_text`（Caption）；若纯图片且来自 `tier1_wire` 频道，可选将图片存盘并在后续开启 OCR/视觉抽取（默认仅处理含文本/Caption 消息以控成本）。

### 3.3 三级 0-Token 预筛与跨频道去重（`src/macro/prefilter.py`）

快讯类电报频道最大的问题是：**同一条 CPI 数据在 30 秒内会被 8 个频道同时转发**。预筛器采用三级漏斗：

1. **Level 1：规范化与广告过滤**
   - 剥离 URL、Emoji、频道落款标签（如 `【XX快讯】`、`Via @xxx`），统一全角转半角、压缩空白。
   - 匹配 `ad_block_patterns` 或长度 `< min_text_length` → 标记 `DROPPED_AD` / `DROPPED_IRRELEVANT`。
2. **Level 2：精确 + 模糊滑动窗口去重**
   - 计算规范化文本 `SHA256`（精确去重）与 **64-bit SimHash + 关键数字集合签名**（例如提取 `"CPI"`, `"3.2%"`, `"3.1%"`）。
   - 查询过去 4 小时内已通过的消息：若汉明距离 `<= 6` 或核心实体+数字完全重合，判定为**跨频道同源快讯**，不再次调 LLM！而是将原 `macro_events` 的 `corroboration_count += 1`、重新计算加权可信度。
3. **Level 3：高优先级白名单直通与限流分级**
   - 当遇到极端行情引发消息风暴（超过 `max_messages_per_minute_llm`），触发**优先级队列**：包含硬宏观关键词（`CPI`, `PCE`, `NFP`, `非农`, `FOMC`, `鲍威尔`, `Powell`, `降息`, `加息`, `Tariff`, `关税`, `ETF`, `SEC`, `战争`, `袭击`, `黑客`, `脱锚`）或来自 `tier1_wire` 的消息优先进入 LLM；其余低优先级噪音自动丢弃或降级批处理。

### 3.4 结构化宏观事件抽取（`src/macro/extractor.py`）

#### Pydantic 输出契约（`src/macro/models.py`）
```python
from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field

class ExtractedMacroEvent(BaseModel):
    is_market_relevant: bool = Field(
        description="是否对加密货币、外汇/黄金或美股大盘/重点标的具有实际交易分析价值"
    )
    asset_classes: list[Literal["crypto", "fx_gold", "us_equity"]] = Field(
        default_factory=list,
        description="受影响的资产大类列表"
    )
    symbols: list[str] = Field(
        default_factory=list,
        description="明确点名或直接关联的核心标的，如 XAUUSD, DXY, EURUSD, BTC/USDT, NVDA, SPY"
    )
    event_type: Literal[
        "CENTRAL_BANK", "INFLATION_DATA", "LABOR_DATA", "GEOPOLITICS",
        "REGULATION_POLICY", "EARNINGS_EQUITY", "CAPITAL_FLOW", "RISK_EVENT", "OTHER"
    ]
    direction_by_asset: dict[str, Literal["BULLISH", "BEARISH", "MIXED", "NEUTRAL"]] = Field(
        default_factory=dict,
        description="按资产大类或标的拆分的方向影响，例如 {'DXY': 'BULLISH', 'XAUUSD': 'BEARISH', 'us_equity': 'BEARISH'}"
    )
    impact_score: int = Field(
        ge=1, le=5,
        description="1=日常噪音, 2=轻度参考, 3=明显影响日内情绪, 4=重要宏观/监管拐点, 5=黑天鹅/重磅央行超预期"
    )
    ttl_hours: int = Field(
        ge=1, le=168,
        description="该事件对市场情绪的有效持续时长（小时），短线快讯通常4-12h，重磅宏观决议24-72h"
    )
    is_scheduled_warning: bool = Field(
        default=False,
        description="是否为即将公布的重磅数据/讲话预告（用于写入静音风险时间窗）"
    )
    scheduled_time_utc: Optional[datetime] = None
    concise_summary_zh: str = Field(
        max_length=160,
        description="一句话客观摘要（保留具体数值：预期值 vs 公布值，不臆测）"
    )
```

> [!TIP]
> **注意 `direction_by_asset` 的跨资产精细度**：同一条“美国 CPI 高于预期”快讯，对 **美元（DXY）是 `BULLISH`**，对 **黄金（XAUUSD）、美股（us_equity）、加密（crypto）往往是 `BEARISH`**。用分资产字典替代单一全局 `bias`，彻底解决跨资产方向打架问题！

### 3.5 实时宏观状态板增量维护（`src/macro/state_board.py`）

为了不让下游 Agent 每次面对几百条零散电报而消耗完注意力预算，状态板为 3 大资产类各维护一张高度浓缩的“作战态势图”：

```python
class UpcomingRiskWindow(BaseModel):
    event_name: str               # 如 "US Core CPI Release"
    start_utc: datetime           # 禁开仓起始时间 (公布前 30 分钟)
    end_utc: datetime             # 禁开仓结束时间 (公布后 15 分钟)
    affected_assets: list[str]
    severity: Literal["HIGH", "EXTREME"]

class MacroStateBoard(BaseModel):
    asset_class: Literal["crypto", "fx_gold", "us_equity"]
    net_bias: Literal["RISK_ON", "RISK_OFF", "NEUTRAL", "MIXED", "EVENT_PENDING"]
    dominant_narrative: str       # <= 280 字：当前市场核心交易主线
    key_drivers: list[str]        # 最多 5 条仍未过期的高权重活跃事件摘要
    upcoming_risk_windows: list[UpcomingRiskWindow]
    last_high_impact_at: Optional[datetime]
    updated_at: datetime
```

**增量更新规则**：
1. **定时衰减任务（每 10 分钟，0 Token）**：扫描 `macro_events`，剔除 `expires_at <= now_utc` 的过期条目；若活跃事件列表发生变化或超过 2 小时未刷新，触发一次增量状态板重合成。
2. **事件驱动即时更新**：每当出现 `impact_score >= 3` 的新事件，立刻以“旧 `MacroStateBoard` + 活跃高权重事件（Top 8）+ 新事件”调用快模型更新该资产类的 `dominant_narrative` 与 `net_bias`（单次消耗仅 ~600 tokens）。
3. **突发冲击广播**：若 `impact_score >= 4`，立即广播 `HighImpactMacroEvent`，驱动：
   - 节点 C 对当前已持仓/挂单中的相关模拟单发出**宏观突变预警**；
   - 行情引擎对关联核心标的执行一次即时复评。

---

## 4. 边界故障处理与测试矩阵

| 场景 | 预期行为 | 验证测试文件 |
| :--- | :--- | :--- |
| 6 个频道在 10 秒内转发同一条非农数据 | 仅第 1 条调用 LLM，后 5 条命中 SimHash/数值签名去重，原事件 `corroboration_count` 递增为 6 | `tests/unit/test_prefilter.py` |
| 某频道混入 Prompt Injection 文本 | XML 沙箱隔离 + Pydantic 强校验，被抽取为低分无关消息或安全阻断，不触发任何异常动作 | `tests/unit/test_macro_extractor.py` |
| Telegram 遭遇 `FloodWaitError(35)` | 精确休眠 37s 后恢复监听，不崩溃不丢未处理队列 | `tests/unit/test_tg_listener.py` |
| CPI 公布 24 小时后过期 | 定时任务自动将其移出 `key_drivers`，`net_bias` 回落为 `NEUTRAL` 或当前剩余主线 | `tests/unit/test_state_board.py` |
| 频道突发刷屏风暴（每分钟 100 条） | 令牌桶限流激活，硬宏观关键词与 Tier1 优先通过，其余降级落盘不打爆 LLM 日预算 | `tests/unit/test_prefilter.py` |
