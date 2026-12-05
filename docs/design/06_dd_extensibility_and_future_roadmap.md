# 06 · 后续开发扩展方向预留设计书（Extensibility & Future Architecture）

> **文档定位**：本设计书遵循 **“今天不过度开发，但把未来的接口接缝（Seams）提前留平”** 的原则。明确哪些极轻量抽象必须在 Phase 1~4 落地时同步写进代码骨架，从而确保未来接入实盘下单、历史回测、多源情报、Web 工作台或云端集群时，**无需重构核心业务代码**。

---

## 1. MVP 阶段必须预埋的 6 个架构接缝（Zero-Overhead Seams）

以下 6 个接缝在 MVP 阶段只需要几十行代码即可到位，零额外运维成本，但能为未来省下 80% 的重构返工：

| 预埋接缝 | 所在位置 | MVP 阶段实现（极简） | 未来无痛解锁的扩展能力 |
| :--- | :--- | :--- | :--- |
| **Seam 1: `Clock` 抽象时钟** | `src/core/clock.py` | 封装 `SystemClock.now_utc()`，禁止业务代码直接散落调用 `datetime.now()` | 全历史事件驱动回测（切换为 `SimulatedClock` 零改业务代码） |
| **Seam 2: `IntelSourceAdapter`** | `src/macro/sources/base.py` | MVP 仅实现 `TelegramSourceAdapter` | 无缝接入经济日历 API、X/Twitter、链上费率/清算、美股期权异动 |
| **Seam 3: `EventBus` 抽象基类** | `src/core/event_bus.py` | MVP 使用内存 `InProcessEventBus` | 平滑替换为 `RedisStreamsEventBus` 拆分多进程/云端 Worker |
| **Seam 4: `Repository` 仓储接口** | `src/storage/repositories.py` | MVP 使用 `SQLiteRepository` (WAL) | 无痛升级 PostgreSQL / TimescaleDB，同时支持 Web API 只读共享 |
| **Seam 5: `OrderExecutionGateway` 空协议** | `src/execution/base.py` | MVP 仅提供 `PaperOnlyExecutionGateway`（只记模拟盘，禁止实盘调用） | 接入带人工二次确认门禁的半自动实盘下单（CCXT / MT5 / IBKR） |
| **Seam 6: `schema_version` & `metadata_json`** | `src/storage/schema.sql` | 关键表预留 `schema_version` 表迁移机制与 `ext_meta_json` 扩展列 | 新增指标、新市场字段、订单回执 ID 无需破坏旧历史记录 |

---

## 2. 扩展方向一：半自动实盘执行层（Human-in-the-Loop Execution Engine）

> [!CAUTION]
> **不可撤销（NO UNDO）红线**：无论系统未来运行多稳定，**严禁默认开启无人值守全自动实盘下单**。本扩展层仅设计为**“人类一键授权 + 账户级硬风控总闸”**的半自动执行网关。

### 2.1 架构与安全确认流

```mermaid
sequenceDiagram
    participant BOT as Telegram Bot
    participant USER as 交易员本人
    participant RISK as PortfolioRiskGuard (硬风控总闸)
    participant GW as ExecutionGateway (CCXT / MT5 / IBKR)
    participant EX as 交易所 / 券商

    BOT->>USER: 推送交易计划 + 按钮 [🚀 请求实盘下单 (有效期120s)]
    USER->>BOT: 点击 [🚀 请求实盘下单]
    BOT->>USER: 二次弹窗展示精确手数/预估亏损美元 + [✅ 确认提交订单]
    USER->>BOT: 点击 [✅ 确认提交订单] (携带一次性签名 Token)
    BOT->>RISK: 校验 Token 时效 + 账户净值 + 日回撤 + 同向敞口 + 最新市价偏离度
    alt 任一风控红线触发
        RISK-->>USER: 硬拦截并说明原因 (绝不发单)
    else 全部风控通过
        RISK->>GW: submit_bracket_order(client_order_id=幂等键)
        GW->>EX: 下发主单 + 交易所侧硬止损 SL + 止盈 TP (OCO/Bracket)
        EX-->>GW: 返回真实 order_id 与成交均价
        GW-->>USER: 推送实盘成交回执 + 绑定监控
    end
```

### 2.2 预留接口签名（`src/execution/base.py`）
```python
from abc import ABC, abstractmethod
from pydantic import BaseModel

class BracketOrderRequest(BaseModel):
    client_order_id: str          # 强制幂等键: f"{run_id}_{attempt}"，防双击/网络重试重复下单
    symbol: str
    direction: Literal["LONG", "SHORT"]
    order_type: Literal["MARKET", "LIMIT", "STOP"]
    quantity: float               # 由 PortfolioRiskGuard 按账户净值 * risk_pct / |Entry - SL| 精确算出
    entry_price: float
    stop_loss: float              # 强制必填！系统级禁止裸奔无止损下单
    take_profit_1: float
    take_profit_2: float | None = None
    approval_token: str           # 一次性 HMAC 签名的用户确认令牌
    approval_expires_at_utc: datetime

class ExecutionGateway(ABC):
    @abstractmethod
    async def get_account_equity_usd(self) -> float: ...
    @abstractmethod
    async def get_open_positions(self) -> list[dict]: ...
    @abstractmethod
    async def submit_bracket_order(self, req: BracketOrderRequest) -> dict: ...
    @abstractmethod
    async def move_stop_to_breakeven(self, position_id: str, new_sl: float) -> dict: ...
    @abstractmethod
    async def cancel_order(self, order_id: str) -> bool: ...
```

### 2.3 账户级硬风控总闸（`PortfolioRiskGuard`）
在发往交易所前的最后一道纯代码校验：
1. **单笔风险锁定**：强制按 `risk_usd = equity * max_risk_per_trade_pct`（如 `1.0%`，节点 C 减仓指令则 `0.5%`）反算下单手数，拒绝超仓；
2. **日内/周内回撤熔断**：当日已实现亏损 + 浮亏达到 `-3R` 或 `-3%`，自动锁死实盘下单通道直至次日 UTC 00:00；
3. **跨资产相关性敞口限制**：例如同时持有多笔高相关美元空头（`EURUSD LONG` + `XAUUSD LONG` + `BTC LONG`），限制总同向敞口上限（如 `<= 2.5R`）；
4. **现价滑点保护**：用户点击确认瞬间若市价已偏离计划入场价超过 `0.4 ATR`，拒绝追高追空。

---

## 3. 扩展方向二：全历史事件驱动回测与 A/B 评估引擎（Historical Backtester）

由于提前预埋了 **Seam 1（`Clock`）** 与 **Seam 2/4**，未来无需另写一套策略代码，直接用**同一套生产代码**跑数月/数年的历史回放：

1. **零未来数据泄露时间屏障**：
   - `HistoricalMarketProvider` 读取本地 Parquet/CSV 多周期历史数据，任何 `fetch_ohlcv()` 请求严格过滤 `timestamp <= clock.now_utc()`；
   - `HistoricalMacroReplayer` 读取 SQLite 中过去积累的真实 `tg_raw_messages` / `macro_events`，按 `published_at <= clock.now_utc()` 逐条推进重放；
2. **两级回测模式（控成本）**：
   - **L1 极速纯代码回测（0 Token）**：批量扫描过去 2 年历史数据，验证 `indicators.py`（Pine 移植信号）+ 0-Token 预筛触发器的候选点召回率与基础统计优势；
   - **L2 LLM 抽样 / 黄金集 A/B 回放**：固定 100 个历史关键触发切片，对比 `PA 规则 v1 vs v2`、`Gemini vs Claude`、`纯 PA vs PA+宏观融合` 的胜率、净 R、夏普与单次成本，所有决策靠数据说话。

---

## 4. 扩展方向三：多源非电报宏观与另类情报插件（Multi-Source Intelligence）

电报频道只是第一类信息源。通过 `IntelSourceAdapter` 抽象（输出统一 `NormalizedIntelItem` 进入 `prefilter -> extractor -> state_board`），未来可按需插拔以下高价值插件：

| 插件名称 | 数据来源 | 解决什么短板 | 接入难度 |
| :--- | :--- | :--- | :--- |
| **`EconomicCalendarAdapter`** | ForexFactory / Investing / TradingEconomics API | 电报有时会漏报数据预告；官方日历精确到秒提供 **CPI / NFP / FOMC / PCE 倒计时**，自动精准填充 `upcoming_risk_windows` 静音窗！ | 低（强烈建议作为 Phase 5 首个扩展） |
| **`CryptoDerivativesAdapter`** | Binance/Bybit/Coinglass 公开 API | 为加密 PA 补充**资金费率极值、未平仓合约（OI）突变、多空爆仓清算池**（极佳的流动性扫损佐证） | 低 |
| **`XStreamAdapter`** | X/Twitter 指定宏观/央行记者/美联储传声筒（如 Nick Timiraos）白名单列表 | 弥补部分一手英文宏观快讯比中文电报快 30~60 秒的时差 | 中 |
| **`EquityCatalystAdapter`** | Polygon / SEC EDGAR / 财报日历 | 美股个股必配！自动识别“未来 48 小时内发布财报”并写入 `VAL-009` 风险窗，防止裸 K 踩财报跳空雷 | 低 |

---

## 5. 扩展方向四：本地 Web 可视化复盘工作台（Local Web Dashboard）

当积累了数百笔模拟盘和 Trace 后，纯靠 Telegram 文字指令复盘会受限。预留一个完全独立的轻量只读 Web 服务（`src/web/`，FastAPI + Vue/React + TradingView `lightweight-charts`）：
- **零侵入共享数据**：由于 SQLite 已开启 WAL 模式，Web 服务可直接并发读取 `data/trading.db` 与图表文件，不干扰后台守护进程；
- **核心页面规划**：
  1. **实时态势大屏**：三大市场实时宏观状态板 + 当前监控标的距关键位距离雷达 + 在途模拟单浮盈浮亏；
  2. **Trace X 光透视器**：点击任意一次历史分析 `run_id`，并排查看“AI 当时看到的标注图”、“加载了哪几条 PA 规则”、“硬校验打回日志”、“节点 B 冻结输出”与“节点 C 魔鬼代言人挑刺”；
  3. **策略绩效实验室**：按 `PA-ENT-*` 规则编号、市场、时段、宏观顺逆风交叉透视净 R 资金曲线；
  4. **一键收录黄金案例**：在复盘图上点选某笔历史误判，直接打包生成 `knowledge/golden_cases/case_xxx/` 回归用例。

---

## 6. 扩展方向五：交易员行为风控与防上头教练（Behavioral Guardrails）

最容易毁掉交易账户的往往不是系统不准，而是**人的情绪失控（报复性交易、连亏加码、错过后追单）**。基于你在 Bot 上点击的 `[✅ 我已跟单]` 与备注，后续可启用行为护栏模块：
- **连亏冷静期提示**：当你标记已跟单的交易连续止损 3 笔，系统自动发送温和提醒，并临时建议降仓至 `0.5R` 或切换至只观察模式 24 小时；
- **纪律偏离报告**：月底对比“系统推送且你跟了的单” vs “系统推送但你跳过的单” vs “系统未推送或已 VETO 但你手痒做的单”，直观量化主观干预究竟是加分还是减分。

---

## 7. 扩展方向六：高可用与云端水平扩展路径（Scale-Out Path）

当你的监控品种扩展到 100+、或需要支持多套独立 PA 策略 / 多用户部署时，平滑演进路径如下：

```mermaid
flowchart LR
    subgraph V1["V1: MVP 单机形态 (当前方案)"]
        A1["单进程 Python asyncio"]
        A2["InProcessEventBus (asyncio.Queue)"]
        A3["SQLite WAL 单文件"]
    end

    subgraph V2["V2: 云端高可用形态 (未来演进)"]
        B1["拆分为 4 个独立 Docker 服务:\nmacro-ingestor / market-router /\nanalysis-worker(N副本) / bot-gateway"]
        B2["Redis Streams (持久化消息队列\n+ Consumer Group 负载均衡)"]
        B3["PostgreSQL + TimescaleDB\n(高频 K 线与全量 Trace 时序压缩)"]
    end

    A1 -. "零改核心业务规则" .-> B1
    A2 -. "替换 EventBus 实现类" .-> B2
    A3 -. "替换 Repository 实现类" .-> B3
```

---

## 8. 推荐扩展落地优先级排期

| 优先级 | 扩展模块 | 推荐启动时机 | 核心价值 |
| :---: | :--- | :--- | :--- |
| **P1（最先做）** | `EconomicCalendarAdapter`（经济日历 + 财报日历精确静音窗） | Phase 4 跑通后第 1 个月 | 补齐电报漏报预告短板，彻底杜绝踩 CPI / 非农 / 财报雷 |
| **P2** | `Historical Backtester`（L1 代码回测 + L2 黄金集批量对比） | 积累满 1 个月真实电报 + 行情库后 | 用客观统计验证每条 PA 规则和电报频道的真实 Alpha |
| **P3** | `Local Web Dashboard`（Trace X 光 + 绩效透视 + 黄金集录入） | 模拟盘满 50~100 笔交易后 | 将复盘与规则迭代效率提升 5 倍 |
| **P4** | `CryptoDerivativesAdapter`（资金费率/OI/爆仓流动性） | 加密实盘权重提升时 | 强化加密货币假突破与流动性扫损识别精度 |
| **P5（最审慎）** | `Human-in-the-Loop ExecutionGateway`（半自动实盘一键确认下单） | **仅当模拟盘连续 3 个月正期望值且逻辑零重大事故后** | 降低手动敲单滑点与漏单，同时死守人工授权与风控总闸 |
