# F02 功能详细设计书：美股正股多周期行情同步、大盘基准与财报日历治理

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `DD-F02` |
| **功能编号 / 名称** | `F02` · `US_EQUITY_DATA_SYNC`（美股正股多周期行情同步、大盘基准与财报日历治理） |
| **对应业务流程** | [01_BUSINESS_FLOW_DESIGN.md · BF-02](../01_BUSINESS_FLOW_DESIGN.md#2-功能-f02-业务流程美股正股多周期行情同步大盘基准与财报日历bf-02) |
| **上游参考文档** | [00_README_SPEC_INDEX.md](../00_README_SPEC_INDEX.md)、[02_dd_market_data_and_charting.md](../../design/02_dd_market_data_and_charting.md) |
| **目标实现源码** | `src/market/models.py`、`src/market/calendar.py`、`src/market/equity_provider.py`、`src/market/parquet_store.py`、`src/market/router.py` |
| **配置文件** | `config/watchlist.yaml`、`.env`（`ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `FINNHUB_API_KEY`，可选 `POLYGON_API_KEY`） |
| **最终更新日期** | 2026-11-23 |

---

## 1. 功能边界与架构红线

### 1.1 职责范围内（In-Scope）
1. **官方正规免费主源优先架构（V2.2.1 加固）**：放弃将非官方接口 `yfinance` 作为 24/7 主源的做法，改为 **K 线主源 `Alpaca Market Data`（官方免费层 200 req/min）→ 备选 `Polygon / TwelveData`（官方免费层）→ `yfinance`（仅极端故障兜底与辅助校验）**；**财报日历主源 `Finnhub`（官方免费层 60 req/min）/ `Nasdaq` 公开接口 → `yfinance`（仅兜底）**。
2. 首次冷启动自动分页回溯长历史落盘本地 Parquet（`1W` 5 年、`1D` 5 年、`1H` 1 年），后续按常规盘 `1H`/`1D` 收盘点 `+3s` 增量追加并原子覆盖，确保本地读取耗时 `< 10 ms`。
3. 强制同步美股三大基准锚点：`SPY`、`QQQ`、`^VIX`（大盘顺逆风与波动率体制基准），并每日盘前同步自选股池财报日历计算精确交易日倒计时 `days_to_earnings`。
4. **严格数据质量守卫**：支持美东夏/冬令时与半日市日历、零未来函数尾柱严滤、OHLC 合法性校验、缺洞自动回补、拆股复权跳变（`>0.5%`）自愈，以及**双源交叉质量抽检（主源与校验源收盘/极值偏差 `>0.3%` 即标 `STALE` 告警）**。

### 1.2 绝对禁止事项（Out-of-Scope / 红线）
1. **零未来函数铁律**：所有对外返回的 K 线切片强制 `include_forming=False`，严禁任何未闭合跳动中的尾柱写入 `FS-01` Parquet 或向下游发布 `EV-004`。
2. **纯美股聚焦（V2.2）**：本功能主实现聚焦美股正股与核心 ETF（不轮询 A 股/港股），但底层基类保留 `MarketDataProvider` 跨资产抽象接口。
3. **无实时 Tick 轮询刷接口**：V2.2 仅在 `1H` / `1D` 闭合时刻及手动 `/analyze` 时拉取，杜绝免费数据源 IP 限流封禁。

---

## 2. 接口与数据结构契约

### 2.1 自选股池配置契约（`config/watchlist.yaml`）

| 字段路径 | 类型 | 必填 | 取值范围 / 默认值 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `provider_priority` | `list[Literal]` | 是 | 默认 `["alpaca", "polygon", "yfinance"]` | K 线数据源主备降级顺序（官方主源优先，`yfinance` 仅作兜底） |
| `earnings_provider_priority` | `list[Literal]` | 是 | 默认 `["finnhub", "nasdaq", "yfinance"]` | 财报日历数据源主备顺序 |
| `cross_check_max_diff_pct` | `float` | 是 | 默认 `0.003` (`0.3%`) | 双源收盘价/极值交叉质检最大允许偏差 |
| `benchmarks` | `list[str]` | 是 | 固定含 `["SPY", "QQQ", "^VIX"]` | 强制优先同步的大盘基准 |
| `concurrency_limit` | `int` | 是 | `1 ~ 10`，默认 `4` | 并发拉取信号量上限（防免费源 429） |
| `request_jitter_ms` | `tuple[int, int]` | 是 | 默认 `[150, 450]` | 每次请求随机抖动毫秒区间 |
| `watchlist[].symbol` | `str` | 是 | 大写美股代码 `^[A-Z.\-]{1,8}$` | 如 `NVDA`, `AAPL`, `MSFT`, `META`, `TSLA`, `AMD`, `SMH` |
| `watchlist[].is_etf` | `bool` | 是 | 默认 `false` | 若为 `true` 跳过财报日历拉取与 `STK-NEV-001` 拦截 |
| `watchlist[].sector` | `str` | 是 | 板块枚举 | 与 `F01` 板块偏置对齐 |
| `watchlist[].enabled` | `bool` | 是 | 默认 `true` | 是否参与自动扫描 |

### 2.2 抽象接口契约（`MarketDataProvider`）

```python
class MarketDataProvider(ABC):
    @abstractmethod
    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: Literal["1W", "1D", "1H"],
        start_utc: datetime,
        end_utc: datetime,
        include_forming: bool = False,
    ) -> pd.DataFrame:
        """返回列=['open','high','low','close','volume']，索引=UTC DatetimeIndex(bar_open_utc)，并附带属性 bar_close_utc"""

    @abstractmethod
    async def fetch_earnings_dates(self, symbol: str) -> list[EarningsItem]:
        """返回该股历史与未来财报日清单（美东日期 + BMO/AMC 时段）"""
```

### 2.3 Parquet 文件 Schema 契约（`FS-01`: `data/candles/{symbol}/{tf}.parquet`）

| 列名 | Arrow/Pandas 类型 | NOT NULL | 约束与说明 |
| :--- | :--- | :---: | :--- |
| `bar_open_utc` | `timestamp[ns, tz=UTC]` | 是 | K 线开盘 UTC 时刻（按升序严格唯一单调递增） |
| `bar_close_utc` | `timestamp[ns, tz=UTC]` | 是 | K 线闭合 UTC 时刻（强制满足 `bar_close_utc <= sync_now_utc`） |
| `open` | `float64` | 是 | `> 0.0`（前复权价，`^VIX` 指数点位 `> 0`） |
| `high` | `float64` | 是 | `>= max(open, close)` |
| `low` | `float64` | 是 | `<= min(open, close)` 且 `> 0.0` |
| `close` | `float64` | 是 | `> 0.0` |
| `volume` | `float64` | 是 | `>= 0.0`（`^VIX` 允许为 `0.0`） |
| `adj_factor` | `float64` | 是 | 复权因子快照（用于检测拆股/分红重拉校准，默认 `1.0`） |

---

## 3. 数据库物理表定义与 CRUD 边界（PostgreSQL 16+）

### 3.1 `TBL-06`: `instruments_state`（标的同步与扫描状态表）

| 物理列名 | 逻辑名 | PostgreSQL 类型 | NOT NULL | 键约束 | 默认值 | 取值域/说明 |
| :--- | :--- | :--- | :---: | :---: | :--- | :--- |
| `symbol` | 标的代码 | `TEXT` | 是 | `PK` | — | 如 `NVDA`, `SPY` |
| `is_etf` | 是否 ETF | `INTEGER` | 是 | — | `0` | `0` / `1` |
| `sector` | 所属板块 | `TEXT` | 是 | — | `'OTHER'` | 板块代码 |
| `last_1w_close_utc` | 最新周线闭合时刻 | `TEXT` | 否 | — | `NULL` | ISO-8601 UTC |
| `last_1d_close_utc` | 最新日线闭合时刻 | `TEXT` | 否 | — | `NULL` | ISO-8601 UTC |
| `last_1h_close_utc` | 最新小时线闭合时刻 | `TEXT` | 否 | — | `NULL` | ISO-8601 UTC |
| `data_health` | 数据健康态 | `TEXT` | 是 | — | `'INIT'` | `INIT \| HEALTHY \| STALE \| ERROR` |
| `stage1_status` | Stage1 候选状态 | `TEXT` | 是 | — | `'IDLE'` | `IDLE \| CANDIDATE_ACTIVE \| BLOCKED_EARNINGS \| BLOCKED_TRAP`（供 `F03` 维护） |
| `stage1_anchors_json` | 1D 锚点缓存 JSON | `TEXT` | 否 | — | `NULL` | `F03` 写入，供 `1H` 盘中巡检复用 |
| `last_scan_cooldown_until` | 冷却截止时刻 | `TEXT` | 否 | — | `NULL` | ISO-8601 UTC |
| `updated_at_utc` | 更新时间 | `TEXT` | 是 | — | — | ISO-8601 UTC |

### 3.2 `TBL-07`: `earnings_calendar`（美股个股财报日历表）

| 物理列名 | 逻辑名 | SQLite 类型 | NOT NULL | 键约束 | 默认值 | 取值域/说明 |
| :--- | :--- | :--- | :---: | :---: | :--- | :--- |
| `symbol` | 标的代码 | `TEXT` | 是 | `PK(symbol, earnings_date_et)` | — | 个股代码 |
| `earnings_date_et` | 财报美东日期 | `TEXT` | 是 | `PK` 组成 | — | 格式 `YYYY-MM-DD` |
| `timing` | 发布时段 | `TEXT` | 是 | — | `'UNKNOWN'` | `BMO`（盘前）\| `AMC`（盘后）\| `TNS`（盘中）\| `UNKNOWN` |
| `eps_estimate` | 预期 EPS | `REAL` | 否 | — | `NULL` | 参考值 |
| `source` | 数据源 | `TEXT` | 是 | — | `'yfinance'` | `yfinance \| polygon \| manual` |
| `synced_at_utc` | 同步时间 | `TEXT` | 是 | — | — | ISO-8601 UTC |

**索引**：`INDEX idx_earn_date ON earnings_calendar(earnings_date_et)`。

---

## 4. 详细处理逻辑规格（`F02-P01` ～ `F02-P10`）

### `F02-P01` 美东交易日历与夏冬令时精确换算
- 使用 `zoneinfo.ZoneInfo("America/New_York")` 与 NYSE 交易日历（内置全年美股法定休市日：元旦、马丁路德金日、总统日、耶稣受难日、阵亡将士纪念日、六月节、独立日、劳动节、感恩节、圣诞节，及半日市：`7/3`、感恩节次日、平安夜 `13:00 ET` 提前收盘）。
- 美股常规盘（RTH）`1H` K 线标准切分边界（与主流看盘软件和 `yfinance 60m` 完全对齐）：
  - **常规交易日（`09:30 ~ 16:00 ET`，共 7 根 `1H` 柱）**：
    - 第 1 根：`09:30–10:30 ET`（闭合 `10:30`）；第 2 根：`10:30–11:30`；第 3 根：`11:30–12:30`；第 4 根：`12:30–13:30`；第 5 根：`13:30–14:30`；第 6 根：`14:30–15:30`；第 7 根（半小时尾盘柱）：`15:30–16:00 ET`（闭合 `16:00`）。
  - **半日市（`09:30 ~ 13:00 ET`，共 4 根 `1H` 柱）**：闭合点为 `10:30, 11:30, 12:30, 13:00 ET`。
  - **`1D` 闭合点**：常规日 `16:00 ET`、半日市 `13:00 ET`；**`1W` 闭合点**：本周最后一个美股交易日的 `1D` 闭合点。

### `F02-P02` & `F02-P03` 同步任务调度与 `+3s` 闭合缓冲
- 调度协程计算距下一个预期闭合点 `T_exp` 的秒数，休眠至 `T_exp + 3s`（`1D` 收盘延后 `15s` 等待全市场官方收盘价稳定）。
- 拉取优先级顺序：**第 1 批强制先同步 `SPY`、`QQQ`、`^VIX`**；全部成功后再通过 `asyncio.Semaphore(concurrency_limit)` 并发同步自选股池，每次请求前叠加随机抖动 `random.uniform(150ms, 450ms)`。

### `F02-P04` 冷启动长历史分页回溯
- 检查 `FS-01` 目标 Parquet 是否存在：
  - `1W`：目标深度 `260 根`（约 5 年），单次拉取 `period="5y", interval="1wk"`；
  - `1D`：目标深度 `1,260 根`（约 5 年），单次拉取 `period="5y", interval="1d"`；
  - `1H`：目标深度 `~1,750 根`（约 1 年）；针对 `yfinance` 单次 `interval="60m"` 最大约 `730 天`（约 2 年）特性，按 `start = now - 365d` 拉取 `prepost=False`（仅常规盘 RTH，过滤盘前盘后流动性失真毛刺！）；若使用 `Alpaca`/`Polygon` 则按 90 天每页循环分页拼接。
- 严格采用 `auto_adjust=True`（前复权），保证历史通道线与前高前低不受拆股断层扭曲。

### `F02-P05` 增量同步与多源故障降级
- 增量同步仅拉取最近 `5` 个交易日（对 `1H`）或 `10` 个交易日（对 `1D`/`1W`），兼顾低流量与重叠比对复权跳变。
- 异常重试与降级矩阵：

| 异常类型 | 重试次数 | 退避间隔 | 降级行为 |
| :--- | :---: | :--- | :--- |
| 网络超时 / 临时 5xx | `3` 次 | `2s → 6s → 15s` | 切至 `provider_priority` 下一个可用源 |
| HTTP 429 限流 | `2` 次 | `15s → 45s` | 降低并发度至 `1`；仍失败切备选源 |
| 标的代码无效 / 退市 | `0` 次 | 无 | 标 `TBL-06.data_health='ERROR'`，发 `ERR-F02-005` P4 警告 |
| 全部源均失败 | — | — | 标 `data_health='STALE'`，禁止发布 `EV-004`，发 `EV-014` |

### `F02-P06` 零未来函数尾柱严滤与时间戳闭合对齐
1. 计算每根 K 线的确定性 `bar_close_utc`（依据 `F02-P01` 美东常规盘闭合规则映射到 UTC）。
2. **硬过滤**：`df = df[df["bar_close_utc"] <= now_utc]`，彻底切除正在跳动的未闭合尾柱。
3. **OHLC 物理合法性校验**：
   - 丢弃含 `NaN/Inf` 或 `open <= 0` 或 `low > high` 或 `close < low` 或 `close > high` 的坏行并记 `ERR-F02-003`；
   - 按 `bar_open_utc` 去重（保留最后一条有效值）并严格升序排列。
4. **闭合滞后重试**：若常规收盘触发时 `df["bar_close_utc"].max() < T_exp`，等待 `2s` 重试拉取（最多 `3` 次）；3 次仍滞后记 `ERR-F02-002` 并终止该标的本轮 `EV-004` 发布。

### `F02-P07` 缺洞检测、自动回补与拆股复权跳变校准
1. **缺洞检测**：读取本地已有 `FS-01` 最后 `bar_open_utc = T_last`，生成 `(T_last, T_exp]` 区间内按美东交易日历应有的标准 `bar_open_utc` 集合 `ExpectedSet`；若 `ExpectedSet - ActualSet` 非空：
   - 仅当缺失数 `<= 30` 根时自动发起定向区间补拉；补拉后仍缺则记 `ERR-F02-004` 并拒绝下游分析。
2. **拆股/分红前复权跳变检测**：
   - 取增量窗口与本地 `FS-01` 重叠的最近 `3` 根历史 K 线，计算相对收盘价偏差 `max_diff = max(|close_new - close_old| / close_old)`；
   - 若 `max_diff > 0.005`（超过 `0.5%`，典型为刚发生拆股或大额除息导致前复权历史价整体缩放）：**自动触发 `F02-P04` 全量重拉该标的 `1W/1D/1H` 复权历史**，并记录 `INFO` 审计日志！

### `F02-P08` 财报日历同步与 `days_to_earnings` 精确计算
- 每日美东 `08:00 ET` 遍历自选股中 `is_etf == False` 的全部标的，拉取未来及最近 1 次已过财报日写入 `TBL-07`。
- **`days_to_earnings` 确定性定义（按美股交易日计算，绝不用自然日糊弄！）**：
  - 设当前美东交易日为 `D_today`，最近一次财报日为 `D_earn`：
    - 若 `D_earn > D_today`：`days_to_earnings = +trading_days_between(D_today, D_earn)`（例：明天财报 = `+1`，3 个交易日后 = `+3`）；
    - 若 `D_earn == D_today`：`days_to_earnings = 0`；
    - 若 `D_earn < D_today` 且 `trading_days_between(D_earn, D_today) <= 2`：`days_to_earnings = -trading_days_between(D_earn, D_today)`（例：昨天刚发财报 = `-1`）；
    - 若距下次财报日未知或暂无排期：`days_to_earnings = None`（日志标记 `EARNINGS_UNKNOWN` 提示人工核查）。
  - 命中窗口判定（供 `F03`/`F05` `STK-NEV-001`）：`-1 <= days_to_earnings <= 3` → **财报静音窗硬拦截**；
  - 持仓告警阈值（供 `F08` `INV-*-006`）：`0 <= days_to_earnings <= 2` → **触发财报逼近红警**。

### `F02-P09` 原子落盘与事件发布
- 合并旧 Parquet 与新数据，按 `bar_open_utc` 去重排序后先写入同目录临时文件 `{tf}.parquet.tmp.{pid}`，成功后再执行 `os.replace(tmp_path, target_path)`（防止写入中途断电损坏历史行情库）。
- 更新 `TBL-06` 对应 `last_{tf}_close_utc` 与 `data_health = 'HEALTHY'`，向 `EventBus` 发布 `EV-004`。

### `F02-P10` 双源交叉数据质量抽检（Cross-Provider Sanity Check）
- **抽检范围**：每日 `1D` 收盘对核心基准（`SPY`, `QQQ`）强制全检；盘中 `1H` 仅对命中 Stage 1 战区且准备进入 `F03` Stage 2 下钻的候选股执行 1 次轻量次源核对（兼顾免费配额与数据零脏源）；
- **判定公式**：取主源（`Alpaca`）与次源（`Polygon` 或 `yfinance`）最新同一 `bar_close_utc` 闭合柱的收盘价与高低极值：
  $$\Delta_{\text{close}} = \frac{|C_{\text{primary}} - C_{\text{secondary}}|}{C_{\text{secondary}}}, \quad \Delta_{\text{hl}} = \frac{\max(|H_1 - H_2|, |L_1 - L_2|)}{C_{\text{secondary}}}$$
- 若 `Delta_close > 0.003`（`0.3%`）或 `Delta_hl > 0.006`（`0.6%`，注意允许 Alpaca IEX 免费流与全市场 SIP 在正常流动性下存在极微小影线差，但超过 `0.6%` 说明存在数据源异常或缺失复权）：
  - 立即标 `TBL-06.data_health = 'STALE'`，拒绝发布 `EV-004`，写入 `TBL-15` P4 告警并记 `ERR-F02-007`！

---

## 5. 错误处理与错误码总表

| 错误码 | 触发场景 | 日志级别 | 自动恢复 / 降级动作 | 是否推送告警 | 数据一致性保障 |
| :--- | :--- | :---: | :--- | :---: | :--- |
| `ERR-F02-001` | 单个标的拉取异常或超时 | `WARNING` | 退避重试 3 次 → 按 `Alpaca->Polygon->yfinance` 降级 → 全败标 `STALE` | 连续 3 轮失败发 P4 | 原 Parquet 文件不受破坏 |
| `ERR-F02-002` | 收盘后重试 3 次仍未拿到预期闭合 K 线 | `WARNING` | 跳过本标的本轮触发，等待下个周期自动补洞 | 否（大盘基准 SPY/QQQ 滞后发 P4） | 不发虚假 `EV-004` |
| `ERR-F02-003` | 上游返回 OHLC 倒挂或 NaN 脏数据 | `ERROR` | 拒绝入库该坏行，尝试切备选源重拉 | 是（P4 警告） | Parquet 零脏数据污染 |
| `ERR-F02-004` | 检测到交易时段 K 线缺洞且补拉失败 | `ERROR` | 置 `data_health='STALE'`，阻断 `F03` 用断裂序列算 ATR/通道 | 是（P4 告警） | 避免错误结构误判 |
| `ERR-F02-005` | 标的代码无效或财报接口结构变更 | `ERROR` | 按 `Finnhub->Nasdaq->yfinance` 降级，全败保留缓存标 `EARNINGS_STALE` | 是（P4 告警） | 不清空历史 `TBL-07` |
| `ERR-F02-006` | Parquet 文件反序列化损坏 | `CRITICAL` | 备份损坏文件至 `.corrupt`，自动触发 `F02-P04` 全量重建 | 是（P4 告警） | 自动自愈恢复 |
| `ERR-F02-007` | 双源收盘价偏差 `>0.3%` 或极值偏差 `>0.6%` | `ERROR` | 置 `data_health='STALE'`，阻断本轮分析并切人工核查 | 是（P4 告警） | 杜绝脏行情生成假交易建议 |

---

## 6. 非功能指标与性能 SLA
- **全池增量同步耗时**：20 只美股 + 3 个大盘基准，单次 `1H`/`1D` 收盘增量同步总耗时 `<= 12 s`（并发度 4）。
- **本地切片读取耗时**：从 `FS-01` 读取单只股票 1,260 根 `1D` 或 1,750 根 `1H` 耗时 `<= 8 ms`。
- **磁盘占用预估**：单只股票 3 个周期 Parquet 总计约 `120 ~ 180 KB`，50 只股票 `< 10 MB`。

---

## 7. 单元测试与集成测试观点矩阵

| 用例ID | 分类 | 测试场景描述 | 预期结果 |
| :---: | :---: | :--- | :--- |
| `TC-F02-N01` | 正常系 | 美东夏令时 (`EDT`, UTC-4) 与冬令时 (`EST`, UTC-5) 常规收盘点换算 | `16:00 ET` 精确对应夏令 `20:00 UTC` 与冬令 `21:00 UTC` |
| `TC-F02-N02` | 正常系 | 感恩节次日半日市调度校验 | 最后一根 `1H` 闭合锚定 `13:00 ET`，`14:00~16:00 ET` 静默不拉取 |
| `TC-F02-N03` | 正常系 | 增量同步检测到重叠历史收盘价偏差 `50%`（模拟 1 拆 2 拆股） | 自动触发全量前复权历史重拉并原子替换 `FS-01` |
| `TC-F02-A01` | 异常系 | Mock 上游返回包含当前跳动中未闭合尾柱的 DataFrame | `F02-P06` 严格切除尾柱，绝不写入 Parquet 且不触发 `EV-004` |
| `TC-F02-A02` | 异常系 | Mock `yfinance` 连续返回 HTTP 429 | 触发退避并切换至备选源；全失败时置 `STALE` 发 `EV-014` |
| `TC-F02-B01` | 边界值 | 周五盘前计算下周三盘后（AMC）财报的 `days_to_earnings` | 跨越周末仅计工作日，精确返回 `+3`（落入 `STK-NEV-001` 拦截边界） |
| `TC-F02-B02` | 边界值 | 昨日财报刚公布完毕（`days_to_earnings == -1`）vs 前日公布（`-2`） | `-1` 命中财报窗拦截，`-2` 恢复放行 |
