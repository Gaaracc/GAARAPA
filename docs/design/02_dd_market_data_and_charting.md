# 02 · Step 2 详细设计书：跨资产统一实时行情、时段锚点与多周期标注绘图引擎

> **所属层级**：Harness（跨资产感知器官与确定性预处理工具）  
> **核心目标**：屏蔽加密货币、外汇/黄金、美股三个市场在数据源、交易时间、品种命名、点差结构上的巨大差异，向上层输出统一的 UTC 多周期 K 线、Session 流动性锚点与高清标注图表，并用 0-Token 触发器把无效 LLM 分析砍掉 80% 以上。

---

## 1. 统一跨资产数据模型（`src/market/models.py`）

```python
from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel

AssetClass = Literal["crypto", "fx_gold", "us_equity"]
Timeframe = Literal["5m", "15m", "30m", "1h", "4h", "1d", "1w"]

class InstrumentConfig(BaseModel):
    symbol: str                           # 系统内部规范名，如 "BTC/USDT", "XAUUSD", "SPY"
    asset_class: AssetClass
    provider: Literal["ccxt", "mt5", "twelvedata", "polygon", "yfinance"]
    provider_symbol: str                  # 映射到具体数据源的代码，如 MT5 可能是 "XAUUSDm" 或 "GOLD"
    htf_timeframes: list[Timeframe]       # 大周期背景，如 ["1d", "4h"]
    ltf_timeframe: Timeframe              # 主执行周期，如 "15m" 或 "1h"
    tick_size: float                      # 最小价格跳动，如 0.01
    typical_spread: float                 # 模拟盘默认点差（价差单位）
    commission_bps: float = 0.0           # 单边手续费（基点，如加密 4 bps = 0.04%）
    key_level_buffer_atr: float = 0.5     # 价格距关键位多少倍 ATR 内激活监控
    cooldown_minutes: int = 60            # 同方向/同周期防重复分析冷却时长

class SessionAnchors(BaseModel):
    current_session: Literal[
        "ASIA", "LONDON", "NEW_YORK", "LONDON_NY_OVERLAP",
        "US_PREMARKET", "US_REGULAR", "US_AFTERHOURS", "CRYPTO_24_7", "CLOSED"
    ]
    is_market_open: bool
    pdh: float                            # Previous Day High (前日高点)
    pdl: float                            # Previous Day Low  (前日低点)
    pwh: float                            # Previous Week High
    pwl: float                            # Previous Week Low
    day_open: float                       # 当日开盘价
    asia_high: Optional[float] = None     # 外汇/黄金极关键的亚洲盘流动性区间
    asia_low: Optional[float] = None
    london_high: Optional[float] = None
    london_low: Optional[float] = None
    opening_gap_pct: Optional[float] = None  # 美股/外汇周一开盘跳空幅度
```

---

## 2. 抽象接口与三大资产 Provider 详细设计

### 2.1 统一 Provider 契约（`src/market/providers/base.py`）

```python
from abc import ABC, abstractmethod
import pandas as pd

class MarketDataProvider(ABC):
    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def fetch_ohlcv(
        self,
        provider_symbol: str,
        timeframe: str,
        limit: int = 200,
        include_forming: bool = False,    # 默认严格只返回已收盘 K 线，杜绝未闭合形态误报
    ) -> pd.DataFrame:
        """返回标准 DataFrame: index=UTC DatetimeIndex, columns=[open, high, low, close, volume]"""

    @abstractmethod
    async def fetch_quote(self, provider_symbol: str) -> tuple[float, float, float]:
        """返回最新 (bid, ask, last) 用于点差校验与模拟盘精确撮合"""

    @abstractmethod
    def is_market_open(self, now_utc: datetime) -> bool: ...
```

### 2.2 分市场适配器细节

| 适配器文件 | 适用资产 | 核心实现机制 | 坑点与防御措施 |
| :--- | :--- | :--- | :--- |
| `crypto_ccxt.py` | 加密货币 (`BTC/USDT`, `ETH/USDT` 等) | `ccxt.async_support.binance` / `okx`；支持 WebSocket 实时 Tick + K 线闭合后 REST 校验确认 | ① 通过 `asyncio` 限速器防止触发交易所 IP 权重封禁；② 支持 `aiohttp` 代理配置；③ 严格按 `timestamp + tf_ms <= now_utc` 裁掉正在跳动的未收盘尾柱 |
| `fx_mt5.py` | 外汇 / 黄金 / 指数 CFD (Windows 本地) | 调用官方 `MetaTrader5` Python 包。由于 MT5 Python SDK 为同步 C 扩展，封装至专用单线程 `ThreadPoolExecutor(max_workers=1)` 异步化调用 | ① 不同经纪商品种后缀各异（如 `XAUUSD.a` / `GOLD`），由 `provider_symbol` 显式映射；② MT5 服务器时间常为 `UTC+2/+3`（冬夏令时切换），初始化时自动计算 `server_offset` 并统一转回标准 UTC；③ 周末休市自动静默 |
| `fx_twelvedata.py` | 外汇 / 黄金 / 指数 (Docker/Linux 备选) | `httpx.AsyncClient` 异步拉取 TwelveData REST/WS 接口，含响应缓存与速率控制 | 当 `MT5_ENABLED=false` 或运行在 Linux 容器时由路由器无缝接管，上层零感知 |
| `equity_provider.py` | 美股 / ETF (`SPY`, `QQQ`, `NVDA` 等) | 主接口 `Polygon.io`（或 `Alpaca`）支持实时分钟级聚合；开发/低频降级接口 `yfinance` | ① 内置 `America/New_York` 时区与美股休市/半日市日历，非交易时段不轮询；② 自动标注盘前/盘中/盘后状态，默认仅在常规交易时段或用户指定的盘前窗口触发 PA 分析 |

---

## 3. 多周期对齐、本地缓存与 Session 锚点计算

### 3.1 K 线时间对齐与完整性校验（`src/market/router.py`）
- 每个品种在内存中维护滚动窗口 `dict[Timeframe, pd.DataFrame]`（默认保留最近 300 根已收盘 K 线），并持久化最新快照至 SQLite，重启秒级恢复。
- **防“假闭合”延迟**：整点/15 分钟收盘瞬间，部分数据源最后一根 K 线可能延迟 1~3 秒落库。因此触发调度器在整点后 **+3 秒**拉取，并校验最新一根已收盘 K 线时间戳是否严格等于预期闭合时刻；若尚未更新则每 2 秒重试一次（最多 3 次）。
- **缺洞检测**：检查相邻 K 线时间间隔，在交易时段内若发现数据缺口（如断网 20 分钟），自动触发补拉回填，确保 ATR 与结构计算不失真。

### 3.2 跨资产交易时段锚点计算
- **外汇/黄金**：以纽约收盘（美东 17:00，即 UTC 21:00/22:00 随夏令时自动切换）作为新交易日分界点，精确计算 `PDH/PDL` 及 `Asia (00:00-08:00 UTC)`、`London (07:00-16:00 UTC)`、`New York (12:00-21:00 UTC)` 区间极值。
- **加密**：按 `UTC 00:00` 划分日线，同时仍可选计算亚洲/欧美活跃时段高低点（加密市场同样存在显著的欧美盘流动性扫损特征）。
- **美股**：严格按美东 `09:30-16:00` 计算常规盘前日高低点（`PDH/PDL`）及当日开盘跳空缺口（`opening_gap_pct`）。

---

## 4. 双轨 0-Token 触发与防抖机制

如果不做代码层预筛，6 个品种 × 15 分钟线 = 每天调用大模型近 576 次，既烧钱又充满垃圾震荡信号。因此设计**双轨门禁 + 冷却防抖**：

```mermaid
flowchart TD
    T1["时钟驱动: LTF K线收盘 (+3s校验)"] --> OPEN{"市场当前是否开市\n且不在用户静音时段?"}
    T2["实时价格监控: 价格触达关键位\n(|price - key_level| <= buffer_atr)"] --> OPEN
    T3["宏观驱动: HighImpactMacroEvent\n(impact >= 4)"] --> OPEN

    OPEN -- "否" --> DROP1["静默跳过 (0 Token)"]
    OPEN -- "是" --> COOL{"检查冷却锁\n(symbol + timeframe + level_zone)"}
    COOL -- "冷却期内且非高危宏观" --> DROP2["跳过防重复刷屏 (0 Token)"]
    COOL -- "通过" --> CALC["运行 PA 确定性预计算\n(indicators.py)"]
    CALC --> GATE{"预筛条件 (可配置):\n是否处于关键位缓冲区 OR 刚发生 BOS/CHoCH/强信号K?"}
    GATE -- "否 (纯无聊中继震荡)" --> DROP3["记录预筛未命中 (0 Token)"]
    GATE -- "是" --> EMIT["渲染标注图 -> 进入节点B (纯PA分析)"]
```

---

## 5. 双模板高清标注绘图引擎（`src/market/chart_renderer.py`）

Price Action 交易者在看盘时高度依赖**空间比例、影线吞吐关系与关键位重叠**，纯 JSON 数字容易丢失直观形态感。本模块使用 `mplfinance` 渲染两套用途分明的 PNG 图表：

### 模板 A：AI 分析输入图（`analysis_view.png`，供节点 B 多模态模型查看）
- **布局**：左右双联图（`1600 × 760 px`，高分辨率清晰可读），**左图 = 大周期背景（如 4H，最近 80 根 K 线）**，**右图 = 执行周期（如 15M，最近 60 根 K 线）**。
- **风格**：深灰/纯净浅色高对比度裸 K（阳线翠绿、阴线珊瑚红，清晰影线），去除多余网格线与干扰指标。
- **确定性标注层**（由 `indicators.py` 计算后直接画上，**不让 AI 靠猜价位**）：
  - 水平虚线标注 `PDH`、`PDL`、当前 Session 高低点（附带精确右轴价位标签）；
  - 半透明矩形色带标注代码算出的 HTF 支撑/阻力区或供需区；
  - 细线标注 EMA20（若你的 PA 体系使用，例如 Al Brooks / 趋势回调体系，支持按配置开关）；
  - 在最近 5 根关键 K 线上方标注序号（`B-4, B-3, B-2, B-1, B0`），方便模型在推理中精确引用“哪一根 K 线形成了信号柱”，与代码校验对齐！

### 模板 B：人工决策推送图（`plan_view.png`，随 Telegram Bot 发送给你）
- 在执行周期图右侧延伸空白区，叠加最终审批通过的交易计划色块：
  - 绿色半透明盈利目标区（`Entry -> TP1 -> TP2`）
  - 红色半透明止损风险区（`Entry -> SL`）
  - 明确数字标签：`ENTRY`、`SL`、`TP1 (x.xR)`、`TP2 (x.xR)`，让你在手机 Telegram 上 **3 秒内一眼看懂整笔交易的结构与盈亏比**。

---

## 6. 单元测试与对齐验证矩阵

- `test_market_models.py`：验证三类资产的 `is_market_open` 在冬令时、夏令时、周末及美股节假日边界的准确性。
- `test_crypto_ccxt.py`：Mock CCXT 返回含未收盘尾柱的数据，验证 `include_forming=False` 严格裁剪尾柱。
- `test_session_anchors.py`：用真实历史 15m CSV 数据验证 `PDH/PDL`、亚洲盘高低点及跳空百分比计算 100% 精确。
- `test_trigger_cooldown.py`：验证同一关键位震荡来回穿越 10 次时，冷却锁仅放行 1 次分析；但收到 `HighImpactMacroEvent` 时允许突破冷却强制重评。
- `test_chart_renderer.py`：验证无头模式下 1 秒内输出合法 PNG 文件、分辨率正确且无中文字体乱码（内置跨平台中文字体探测与降级）。
