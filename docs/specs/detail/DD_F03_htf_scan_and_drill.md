# F03 功能详细设计书：两段式多周期几何扫描、`1H` 下钻与多尺度标注绘图

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `DD-F03` |
| **功能编号 / 名称** | `F03` · `HTF_SCAN_AND_DRILL`（两段式多周期几何扫描、`1H` 下钻与多尺度标注绘图） |
| **对应业务流程** | [01_BUSINESS_FLOW_DESIGN.md · BF-03](../01_BUSINESS_FLOW_DESIGN.md#3-功能-f03-业务流程两段式多周期几何扫描1h-下钻与多尺度绘图bf-03) |
| **上游参考文档** | [00_README_SPEC_INDEX.md](../00_README_SPEC_INDEX.md)、[03b_dd_al_brooks_pa_engine.md](../../design/03b_dd_al_brooks_pa_engine.md)、[code_compilation_backlog.md](../../../knowledge/code_compilation_backlog.md) |
| **目标实现源码** | `src/bpa_engine.py`（V2.2 升级）、`src/chart_renderer.py`（新增 `1H` 叠加 `1D` 锚点视图）、`src/scanner.py`（新增两段式触发控制器） |
| **配置文件** | `config/risk_guards.yaml`、`config/watchlist.yaml` |
| **最终更新日期** | 2026-11-23 |

---

## 1. 功能边界与架构红线

### 1.1 职责范围内（In-Scope）
1. **0-Token 确定性 Layer-1 几何引擎**：在本地完成全套严格因果（零未来函数）Al Brooks 数学与几何特征计算，覆盖现有 POC-1 能力及从 228 页原书编译出的核心 `CODE-*` 指标（`50%/61.8% PB`、`20+` 根 Endless PB、缺口四分类、`Micro Channel`、`MHL/MLH` 主次摆动分级、`Stairs`、`Final Flag`、`BTC/STC`、`Surprise Bar`、`2nd Leg Trap`、`K1/K7/K12/K18` 日内开盘锚定等）。
2. **两段式过滤与下钻（Stage 1 → Stage 2）**：
   - `Stage 1` 仅在 `1W + 1D` 大周期扫描全自选股池，将无机会、处于 `Barbwire`/`TTR`/TR 中轴、或命中财报窗口的标的 0-Token 短路淘汰；
   - `Stage 2` 仅对命中「大周期机会战区（Candidate Zone）」的标的自动下钻 `1H`，并将 `1D` 关键锚点价位线精准投影到 `1H` 坐标空间。
3. **四尺度高清标注图表渲染与任务打包**：使用无头 Matplotlib (`Agg`) 渲染高对比裸 K 标注图，生成 `FS-03` 待分析任务包与 `TBL-08` 初始 Trace，并发布 `EV-006`。

### 1.2 绝对禁止事项（Out-of-Scope / 红线）
1. **零未来函数**：严禁在任意时刻 `t` 访问 `t+1` 及之后的任何 OHLCV；因果 Swing 拐点仅在回撤达到阈值确认后才进入列表。
2. **禁止强行下钻找单**：当 `Stage 1` 判定大周期处于绝对禁区或未进入高价值战区时，严禁触发 `Stage 2` 与下游 LLM 推理（手动 `/analyze --force` 例外，且仍须显式携带禁区标记）。
3. **绝不直接调用大模型**：本功能 100% 为 0-Token 确定性本地计算。

---

## 2. 接口与数据结构契约

### 2.1 Stage 1 跨周期投影锚点契约（`HTFAnchors`，存入 `TBL-06.stage1_anchors_json`）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `symbol` | `str` | 是 | 美股标的代码 |
| `as_of_1d_close_utc` | `datetime` | 是 | 产出锚点的最新 `1D` 闭合时刻 |
| `htf_1w_cycle` | `MarketCycle` | 是 | 周线市场周期 |
| `htf_1d_cycle` | `MarketCycle` | 是 | 日线市场周期 |
| `always_in_1d` | `AlwaysInBias` | 是 | 日线 `ALWAYS_IN_LONG / SHORT / NEUTRAL` |
| `candidate_zone_types` | `list[str]` | 是 | 命中的大周期战区类型枚举（`CHANNEL_PB`, `PB_50_618`, `EMA20_TOUCH`, `MTR_SECOND_TEST`, `TR_EXTREME_FBO`, `BO_FOLLOW_THROUGH`） |
| `allowed_directions` | `list[Literal["LONG","SHORT"]]` | 是 | 允许下钻评估的方向集合（如强多头窄通道仅 `["LONG"]`） |
| `forbidden_directions` | `list[Literal["LONG","SHORT"]]` | 是 | 跨周期硬禁止方向集合（传递给 `F05` 校验） |
| `anchor_lines` | `list[AnchorLine]` | 是 | 需投影到 `1H` 图的精确价位线列表（见下表） |
| `benchmark_context` | `BenchmarkContext` | 是 | `SPY` 周期、`QQQ` 周期、`VIX` 收盘价及 20 日分位 |
| `days_to_earnings` | `int \| None` | 否 | 距下次财报交易日数（ETF 为 `None`） |

#### `AnchorLine` 子结构
| 字段名 | 类型 | 取值域 / 说明 |
| :--- | :--- | :--- |
| `kind` | `Literal` | `1D_CHANNEL_UPPER \| 1D_CHANNEL_LOWER \| 1D_EMA20 \| 1D_PB_50 \| 1D_PB_618 \| 1D_GAP_EDGE \| 1D_MAJOR_HL \| 1D_MAJOR_LH \| PREV_DAY_HIGH \| PREV_DAY_LOW \| PREV_DAY_OPEN \| PREV_DAY_CLOSE` |
| `price` | `float` | 精确投影价格（四舍五入保留 4 位小数） |
| `label` | `str` | 图表右轴显示标签（如 `"1D 50%PB 132.40"`） |
| `priority` | `int` | `1`（必画红/蓝粗线）\| `2`（辅助虚线），渲染上限 `8` 条防拥挤 |

### 2.2 V2.2 升级结构快照扩展字段（扩展现有 `src/schemas.py::BPAStructureSnapshot`）

在已有 25 个字段基础上新增以下确定性字段（全部向后兼容赋予默认值）：

| 新增字段名 | 类型 | 对应 `CODE-*` 来源 | 说明 |
| :--- | :--- | :--- | :--- |
| `trend_bars_count` | `int` | `CODE-11-04`, `CODE-23-01` | 当前同向趋势自起点已运行根数（用于 `>= 20` 末期高潮与 Final Flag 哨兵） |
| `pullback_bars_count` | `int` | `CODE-09-04`, `CODE-18-01` | 当前回调持续根数（`>= 20` 置 `is_endless_pullback=True`） |
| `is_endless_pullback` | `bool` | `CODE-09-04` | 连续回调 `>= 20` 根（趋势优势归 50/50） |
| `is_ttr_low_space` | `bool` | `CODE-08-04`, `CODE-17-03` | 窄震荡区间总高度 `<= 2.5 * avg_bar_range` |
| `is_micro_channel` | `bool` | `CODE-17-02` | 连续 `>= 3` 根无反向破前 K 极值（微通道） |
| `is_stairs_pattern` | `bool` | `CODE-14-04`, `CODE-43-02` | 回调穿破前突破点形成楼梯重叠 |
| `has_continuous_open_gaps` | `bool` | `CODE-11-05`, `CODE-47-02` | 存在 `>= 2` 处未回补突破/微缺口（Small Pullback Trend 硬护栏） |
| `gap_classification` | `Literal` | `CODE-11-01~06`, `CODE-29-02` | `NONE \| TRAD_GAP_UP \| TRAD_GAP_DOWN \| BREAKAWAY \| MEASURING \| EXHAUSTION_RISK \| EXHAUSTION_CONFIRMED` |
| `pb_depth_ratio` | `float` | `CODE-09-02`, `CODE-12-02` | 当前回调占前主推波段比例（`0.50` / `0.618` / `0.667` 精确判定） |
| `major_hl_price` / `major_lh_price` | `float \| None` | `CODE-14-01`, `CODE-46-01` | 经创出有效新极值确立的最近 `Major Higher Low` / `Major Lower High` |
| `active_flags` | `list[str]` | 全量 `CODE-*` | 供 `F04` 路由打分的标准化特征标志列表（例：`["NEAR_50PCT_PB", "MAG_20", "CLIMAX_EXHAUSTION_RISK", "GIVE_UP_3BAR"]`） |
| `htf_anchors` | `HTFAnchors \| None` | V2.2 跨周期 | 仅 Stage 2 `1H` 快照携带的 `1D` 锚点与大盘上下文 |
| `opening_bar_index` | `int \| None` | `CODE-48-01~03` | 美股当日 `1H` 序号 `1..7`（对应开盘时段结构特征） |

---

## 3. 数据库物理表与文件存储边界

### 3.1 `TBL-08`: `analysis_runs`（全链路分析 Trace 台账 · PostgreSQL 16+）

| 物理列名 | 逻辑名 | PostgreSQL 类型 | NOT NULL | 键约束 | 默认值 | 说明 |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- |
| `run_id` | 分析运行 ID | `TEXT` | 是 | `PK` | — | ULID 格式（时间有序唯一，如 `20261123-01JDX...`） |
| `symbol` | 标的代码 | `TEXT` | 是 | `IDX_RUN_SYM_TIME` | — | 美股代码 |
| `trigger_source` | 触发来源 | `TEXT` | 是 | — | — | `SCHEDULE_1D \| SCHEDULE_1H \| MACRO_SURGE \| MANUAL_CMD` |
| `trigger_stage` | 触发阶段 | `TEXT` | 是 | — | — | `STAGE1_ONLY \| STAGE2_1H_DRILL` |
| `bar_close_utc` | 截断 K 线闭合时刻 | `TIMESTAMPTZ` | 是 | — | — | 零未来函数时间水印 |
| `snapshot_json` | Layer-1 快照 JSONB | `JSONB` | 是 | — | — | 完整冻结的压缩结构事实 |
| `chart_paths_json` | 图表路径 JSONB | `JSONB` | 是 | — | `'{}'::jsonb` | `{"1w_macro":..., "1d_ctx":..., "1d_micro":..., "1h_drill":...}` |
| `selected_card_ids_json` | 路由卡片列表 | `JSONB` | 是 | — | `'[]'::jsonb` | `F04` 更新 |
| `pa_attempts_json` | 节点 B 历轮 Trace | `JSONB` | 是 | — | `'[]'::jsonb` | `F05` 更新 |
| `frozen_pa_json` | 冻结纯 PA JSONB | `JSONB` | 否 | — | `NULL` | `F05` 通过后写入只读 |
| `frozen_pa_sha256` | 防篡改哈希 | `TEXT` | 否 | — | `NULL` | `F05` 写入，`F06` 验签 |
| `macro_review_json` | 节点 C 融合结果 | `JSONB` | 否 | — | `NULL` | `F06` 更新 |
| `final_decision` | 最终状态 | `TEXT` | 是 | — | `'PENDING'` | `PENDING \| NO_TRADE \| CIRCUIT_BROKEN \| APPROVE_FULL \| APPROVE_REDUCED \| WAIT \| VETO` |
| `created_at_utc` | 创建时间 | `TIMESTAMPTZ` | 是 | `IDX_RUN_SYM_TIME` | `NOW()` | UTC 时间戳 |

**持久化并发防重部分唯一索引（V2.2.1 加固）**：
```sql
CREATE UNIQUE INDEX uq_analysis_runs_auto_dedup
ON analysis_runs (symbol, trigger_stage, bar_close_utc)
WHERE trigger_source <> 'MANUAL_CMD';
```
> 彻底消灭进程重启补拉或 `1H收盘` + `突发宏观` 同分钟并发撞车导致的双路重复分析与重复推送。

---

## 4. 详细处理逻辑规格（`F03-P01` ～ `F03-P10`）

### `F03-P01` 触发路由、持久化数据库幂等占位锁与冷却防抖
1. **持久化幂等占位（彻底替代内存锁）**：对所有自动触发（`trigger_source != 'MANUAL_CMD'`），扫描前直接以 `INSERT INTO analysis_runs (...) ON CONFLICT DO NOTHING RETURNING run_id` 抢占 `(symbol, trigger_stage, bar_close_utc)` 唯一锁；若 `rowcount == 0` 立即静默返回（跨重启、跨多进程 100% 物理防重）。
2. 冷却锁检查（查询 `TBL-06.last_scan_cooldown_until`）：
   - `SCHEDULE_1H`：同一标的同一战区默认冷却 `60` 分钟；
   - `MACRO_SURGE`（`EV-003`）与 `MANUAL_CMD`（`EV-013`）：**显式绕过冷却锁**。
3. 巡检范围裁剪：
   - `1D` 收盘：扫描全部 `enabled=true` 且 `data_health == 'HEALTHY'` 的自选股；
   - `1H` 收盘：仅扫描 `TBL-06.stage1_status == 'CANDIDATE_ACTIVE'` 且 `data_health == 'HEALTHY'` 的大周期候选股池（削减 `>= 75%` 无效算力）。

### `F03-P02` 美股财报静音窗 0-Token 短路拦截（`STK-NEV-001`）
- 若 `is_etf == False` 且查询 `TBL-07` 得 `days_to_earnings is not None` 且 `-1 <= days_to_earnings <= 3`：
  - 非手动模式下：更新 `TBL-06.stage1_status = 'BLOCKED_EARNINGS'`，直接 0-Token 返回 `NO_TRADE`，绝不下钻 `1H`；
  - 手动 `/analyze` 模式下：写入 `active_flags.append("EARNINGS_BLACKOUT_ACTIVE")`，放行看图但仍由 `F05` 硬校验器强制拦截新单推荐并输出警示。

### `F03-P03` & `F03-P04` 确定性 Layer-1 几何引擎核心公式与升级项
从 `FS-01` 读取 `1W`（最近 `120` 根）、`1D`（最近 `200` 根）切片，不足 `60` 根报 `ERR-F03-001`。全部计算严格因果：
1. **基础指标**：`ATR(20)` 采用 Wilder `ewm(alpha=1/20, adjust=False)`；`EMA(20)` 采用 `ewm(span=20, adjust=False)`。
2. **双档因果 ZigZag（零未来函数）**：
   - 中观档 `MESO`：`atr_mult = 1.5`；宏观档 `MACRO`：`atr_mult = 3.0`；
   - **主次摆动点分级（`MHL` / `MLH`，`CODE-14-01`, `CODE-46-01`）**：
     - 在上升波段中，摆动低点 `L_k` 仅当后续收盘有效创出高于前摆动高点 `H_{k-1}` 且涨幅 `>= 0.5 * ATR` 时，正式升级为 **`Major Higher Low (MHL)`**；
     - 下降波段对称确立 **`Major Lower High (MLH)`**。
3. **四分类通道与模糊降级铁律（`CODE-12-01`, `CODE-16-04`, `CODE-17-01`）**：
   - 在 `W ∈ {30, 60, 120}` 三滑窗上对摆动高低点做稳健线性回归，计算归一化斜率 `|norm_slope| = |slope_per_bar| / ATR`、中位宽度 `width_atr`、回调深度比 `pullback_depth_ratio`、重叠率 `avg_overlap_ratio`、同侧收盘比 `ema20_side_ratio`。
   - **二元安全默认判定**：若斜率与回调特征落入窄/宽通道灰色交界区（`0.28 <= pullback_depth_ratio <= 0.42` 且 `ema20_side_ratio >= 0.72`），置 `channel_type_uncertain=True` 并**强制默认归类为 `TIGHT_CHANNEL`**，锁死逆势方向！
4. **缺口四分类器（`CODE-11-01~06`, `CODE-29-02`）**：
   - 传统跳空：`low[t] > high[t-1]`（`TRAD_GAP_UP`）或 `high[t] < low[t-1]`（`TRAD_GAP_DOWN`）；
   - 突破/回调开放缺口：向上突破前高 `P_bo` 后，后续回调最低点 `min_low > P_bo` → `POSITIVE_GAP`（`BO_PB_GAP_OPEN`）；
   - 测量型缺口投影：`MM_gap = 2 * gap_midpoint - leg_origin`；
   - 竭尽缺口哨兵：`trend_bars_count >= 15`（尤其 `>= 20`）且出现近 `20` 根最大实体柱（`body >= 1.8 * ATR`）且伴随 `BAD_FT` 或 `3` 根内回补 → `EXHAUSTION_RISK` / `EXHAUSTION_CONFIRMED`。
5. **关键特征与形态集**：
   - `50% / 61.8% / 66.7% PB`：取最近确认主推波段 `[Origin, Extreme]`，算 `pb_depth_ratio = (Extreme - Current) / (Extreme - Origin)`（空头对称）；落在 `[0.45, 0.55]` 置 `NEAR_50PCT_PB`，`>= 0.667` 置 `PB_TWO_THIRDS_50_50`；
   - `Endless PB`：`pullback_bars_count >= 20` 置 `ENDLESS_PULLBACK`；
   - `Barbwire`：连续 `>= 3` 根相邻重叠 `> 0.65` 且含 `>= 1` 十字星（`body_ratio < 0.30`）且价格距 `EMA20 <= 0.8 * ATR`；
   - `TTR`：近 `10` 根区间总高 `<= 2.5 * avg_bar_range` 置 `TTR_NO_TRADE`；
   - `Stairs`：多头回调低点跌破前一个突破点高点（空头对称）置 `STAIRS_PATTERN`；
   - `Micro Channel`：连续 `>= 3` 根多头 `low[t] >= low[t-1]`（或空头 `high[t] <= high[t-1]`）置 `MICRO_CHANNEL`；
   - 自动数 K 线状态机：`H1/H2/H3` 与 `L1/L2/L3`（局部 DB→`H2`、DT→`L2`、三推楔形→`H3/L3`）+ `ii / ioi / iii / oo / MAG-20 / Give-up 3-Bar / Surprise Bar`。

### `F03-P05` Stage 1 机会战区与禁区判定表（Decision Table）

| 判定优先级 | 条件组合 | 输出 `stage1_status` | 是否下钻 `1H` |
| :---: | :--- | :---: | :---: |
| 1 | `is_barbwire == True` OR `is_ttr_low_space == True` | `BLOCKED_TRAP` | **否** |
| 2 | `htf_1d_cycle == TRADING_RANGE` AND `0.35 <= range_pos <= 0.65` AND 无外侧起源 MTR | `BLOCKED_TRAP` | **否** |
| 3 | 顺势通道回调战区：`1D` 为趋势/通道，现价距通道沿 / `50%–61.8% PB` / `1D EMA20` / 突破回踩点 `<= 0.8 * ATR_1D` | `CANDIDATE_ACTIVE` | **是** |
| 4 | 大结构反转战区（MTR）：`has_trendline_break == True` AND 破线 `>= 10` 根或出现 `MAG-20` AND 检出 `DB/DT/H&S/Wedge` 二次测试 | `CANDIDATE_ACTIVE` | **是** |
| 5 | 大区间极值战区：`TRADING_RANGE` 下 `1/3` (`< 0.35`) 或上 `1/3` (`> 0.65`) 出现假破或反转信号 | `CANDIDATE_ACTIVE` | **是** |
| 6 | 强势突破跟随战区：`1D` 近 `3` 根走出 `BREAKOUT_BULL/BEAR` 且 `BO_PB_GAP_OPEN` 未补 | `CANDIDATE_ACTIVE` | **是** |
| 7 | 其他情况（无聊中继或远离一切结构锚点） | `IDLE` | **否** |

### `F03-P06` 提取 `1D` 投影锚点与锁定方向约束
- 收集优先级最高的不超过 `8` 条 `AnchorLine`（必含：`1D EMA20`、当前拟合 `1D` 通道上/下沿终点价、最近主波段 `50% PB`、最近未补缺口边沿、昨日 `PDH/PDL`、`Major HL/LH`）。
- 方向硬约束锁定：
  - 若 `htf_1d_cycle in (SPIKE_BULL, TIGHT_BULL_CHANNEL)` 且 `has_trendline_break == False` → `allowed_directions=["LONG"]`, `forbidden_directions=["SHORT"]`；
  - 若 `htf_1d_cycle in (SPIKE_BEAR, TIGHT_BEAR_CHANNEL)` 且 `has_trendline_break == False` → `allowed_directions=["SHORT"]`, `forbidden_directions=["LONG"]`；
  - 其余宽通道/区间按战区边界设置双向或单向允许集。

### `F03-P07` & `F03-P08` Stage 2 `1H` 精细下钻与跨周期共振检测
1. 读取 `1H` 最近 `160` 根闭合 K 线（Context 取 `140` 根，Micro 取最近 `32` 根），运行 `F03-P04` Layer-1 引擎。
2. 逐条计算 `1H` 现价到每条 `1D AnchorLine` 的 `dist_1h_atr = (anchor.price - current_price) / atr_20_1h`。
3. 触发下钻放行条件（满足其一且不违背 `forbidden_directions` 且 `1H` 非 `Barbwire`）：
   - 价格触及或进入任一高优 `1D` 锚点 `± 1.0 * ATR_1H` 缓冲区，且 `1H` 近 `3` 根内出现 `H1/H2/H3` 或 `L1/L2/L3` 或 `DOUBLE_BOTTOM/TOP` / `WEDGE` / `STRONG_SIG`；
   - 或 `1H` 在开盘后回测昨日支撑/阻力或 `1H EMA20` 形成清晰反转信号柱；
   - 或 `trigger_source in (MACRO_SURGE, MANUAL_CMD)` 强制产出分析视图。
4. 未满足时保持 `TBL-06.stage1_status = 'CANDIDATE_ACTIVE'`，静默等待下一根 `1H` 闭合。

### `F03-P09` & `F03-P10` 四尺度高清 PNG 渲染规范与任务包落盘

#### 渲染图表规格表（`UI-IMG-01` ～ `UI-IMG-04`，150 DPI，无头 `Agg`）
| 图表ID | 输出文件名 | 画布像素 (W×H) | K 线根数 | 核心叠加图层与规范 |
| :---: | :--- | :---: | :---: | :--- |
| `UI-IMG-01` | `01_1w_macro.png` | `1400 × 620` | `1W` 近 100~120 根 | 裸 K + `EMA20` (`#2563EB`) + 现价灰点线 + 右轴标周线周期与 `SPY/QQQ` 摘要 |
| `UI-IMG-02` | `02_1d_context.png` | `1500 × 700` | `1D` 近 130~150 根 | 裸 K + `EMA20` + 拟合通道线 (`#6366F1`) + `MHL/MLH` 标签 + 候选形态颈线 (`#D97706`) + `50% PB` & `MM` 虚线 |
| `UI-IMG-03` | `03_1d_micro.png` | `1400 × 640` | `1D` 近 32 根 | 宽体裸 K + 顶部逐根坐标 `B-15..B0` + `H1-H3/L1-L3` 与 `ii/ioi/MAG` 标记 + 右上角财报倒计时徽章 |
| `UI-IMG-04` | `04_1h_drilldown.png` | `1600 × 760` | `1H` 近 80 根（或左右 120+32 双联） | `1H` 裸 K + `1H EMA20` + **粗虚线叠加 `1D` 投影锚点（紫色 `#7C3AED` 标 `1D 通道/50%PB/1D EMA20`、琥珀色 `#D97706` 标 `PDH/PDL/缺口`）** + `B-15..B0` 与 `H/L` 计数 |

**统一色板（与现有 `src/chart_renderer.py` 完全对齐）**：
- 背景 `#FFFFFF`、网格 `#E5E7EB`、阳线填充 `#10B981` / 边框 `#047857`、阴线填充 `#EF4444` / 边框 `#B91C1C`、EMA20 `#2563EB`、通道 `#6366F1`、颈线 `#D97706`、跨周期 `1D` 锚点 `#7C3AED`。
- 落盘后校验 4 张图均存在且文件字节数 `> 10,240 B`，写入 `FS-03` (`data/pending_jobs/{job_id}.json`) 与 `TBL-08`，发布 `EV-006`。

---

## 5. 错误处理与错误码总表

| 错误码 | 触发场景 | 日志级别 | 自动恢复 / 降级动作 | 是否推送告警 | 数据一致性保障 |
| :--- | :--- | :---: | :--- | :---: | :--- |
| `ERR-F03-001` | 标的 `1W`/`1D`/`1H` 历史根数 `< 60`（如刚上市新股） | `WARNING` | 跳过该标的，标 `TBL-06.stage1_status='IDLE'` | 否 | 不产生残缺快照 |
| `ERR-F03-002` | 计算得 `ATR <= 0` 或含 `NaN/Inf`（停牌一字板） | `ERROR` | 中止该标的本轮扫描 | 是（P4 警告） | 防止除零崩溃 |
| `ERR-F03-003` | 通道稳健回归求解未收敛 | `WARNING` | 降级使用首尾分位数包络线并置 `channel_type_uncertain=True` | 否 | 安全保守不漏报 |
| `ERR-F03-004` | Stage 2 `1H` 数据最新时间落后于 `1D` 闭合日 | `WARNING` | 暂停本次下钻，请求 `F02` 补拉 `1H` 后重试 1 次 | 否 | 杜绝跨周期错位看图 |
| `ERR-F03-005` | Matplotlib 渲染异常或磁盘写入失败 | `ERROR` | 清理本次半成品 PNG 目录，不写入 `TBL-08` 与 `EV-006` | 是（P4 告警） | 零孤儿文件残留 |

---

## 6. 非功能指标与性能 SLA
- **单股 Stage 1 扫描耗时**：`<= 80 ms`（纯 NumPy/Pandas 本地计算），25 只股票全池扫描 `< 2 s`。
- **单股 Stage 2 + 四尺度渲染耗时**：`<= 1.8 s`（必须在渲染完成后显式 `plt.close(fig)` 防止长期常驻进程内存泄漏）。

---

## 7. 单元测试与集成测试观点矩阵

| 用例ID | 分类 | 测试场景描述 | 预期结果 |
| :---: | :---: | :--- | :--- |
| `TC-F03-N01` | 正常系 | 构造经典 `1D` 宽多头通道回撤至 `50% PB + 1D EMA20` 且 `1H` 走出 `H2` 双底 | Stage 1 标 `CANDIDATE_ACTIVE`，Stage 2 成功投影 `1D` 锚点并生成 4 张 PNG 与 `EV-006` |
| `TC-F03-N02` | 正常系 | 构造连续 22 根回调序列与楼梯重叠穿破前高点序列 | 精确置位 `is_endless_pullback=True`、`is_stairs_pattern=True` 及对应 `active_flags` |
| `TC-F03-N03` | 正常系 | 零未来函数因果测试：逐步截断历史序列 `t=60..150` 运行 `detect_causal_swings` | 任意已确认拐点 `(bar_idx, price)` 在未来新增 K 线后绝不漂移或回溯修改 |
| `TC-F03-A01` | 异常系 | `days_to_earnings == 2` 的非 ETF 正股触发 `1D` 收盘扫描 | 在 `F03-P02` 0-Token 短路拦截为 `BLOCKED_EARNINGS`，绝不下钻 `1H` |
| `TC-F03-A02` | 异常系 | `1D` 为 `TIGHT_BEAR_CHANNEL`（无 TLB）时，`1H` 出现反弹双底 | Stage 2 检查 `forbidden_directions=["LONG"]` 拦截做多下钻 |
| `TC-F03-B01` | 边界值 | `TR` 区间位置恰好 `0.35`（禁区边界）vs `0.349`（下 1/3 极值） | `0.35` 短路拦截，`0.349` 放行进入大区间极值战区 |
| `TC-F03-B02` | 边界值 | 宽/窄通道灰色模糊区间（`pullback_depth_ratio=0.36`, `ema20_side=0.75`） | 触发 `CODE-12-01` 二元安全默认铁律，强制归类 `TIGHT_CHANNEL` |
