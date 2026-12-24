# PA V3.1 水平关键位状态机与对照回测规格书（Stage 2 & Stage 3 预注册规范）

> **文档状态**：`EXECUTED_AND_CLOSED`（Stage 2 已于 `ccfd6d7` 落地；Stage 3 全量 100 股 × 13 年回测已于 2026-12-24 完结，冻结验收裁决：**`FAIL`** → **Fail-Closed 永久隔离**，报告见 [`docs/stage3_key_level_backtest_report.md`](../stage3_key_level_backtest_report.md)）
> **适用分支**：`fix/pa-v31-layer1-hardening`（严禁合入 `main`）
> **AI 准入铁律（Fail-Closed）**：Stage 3 冻结验收（`2021–2025`）未通过 Gate 2A/2B，`horizontal_key_levels` **永久维持移出 `BPAStructureSnapshot.to_compact_prompt_dict()`**（仅作图表参考层），严禁在 `2021–2025` 验收集回炉调参。
> **防污染铁律**：全流程**绝不读取、加载或引用** `data/holdout_v2/set_b_sealed/` 与 `set_b_sealed_manifest.json`。

---

## 0. 背景与前置教训

旧版 `detect_horizontal_key_levels`（基于单根擦边计数 + 按触及次数排序）经 60 组纯高斯随机游走检验被证伪：
- 纯随机游走图上 `100.0%` 检出关键位、`98.3%` 标满 2 条、触及次数中位数 `8.0`（最高 `16`）、`97.5%` 标为 `SR_FLIP`；
- 按触及次数排序在数学上天然偏向价格中位数（震荡区间中轴）。

因此，关键位升级严格拆分为 **Stage 2（算法与五态状态机）** 与 **Stage 3（时间切分 + 同规则随机对照回测）**，且所有定义、触发阈值、样本量与通过线在写代码前预注册锁定。

---

## 1. Stage 2：水平关键位五态机与量化定义

### 1.1 候选锚点生成与确定性预过滤（零未来函数）

1. **候选锚点池**（严格因果，仅使用确认索引 `< n` 的数据，滑动窗口最近 `125` 根）：
   - 已确认的 `MESO / MACRO` 摆动高低点（`sw.confirm_idx < n`）；
   - 显著 3 根局部极值（`idx <= n - 4`，单侧推进幅度 `>= 0.90 * ATR[idx]`）；
   - 已冻结的前/当前核心 TR 上下沿（`prior_tr_low/high`、`core_tr_low/high`）。
2. **聚类合并**：按价格升序聚类，距簇中位数 `<= key_level_zone_atr * ATR_ref` 合并为同一水平位，代表价取簇中位数 `L`。
3. **确定性预过滤**（注：以下为算法硬过滤规则，**绝不作为 Stage 3 验收指标汇报**）：
   - **活跃 TR 中轴硬排除**：若当前存在有效冻结 TR（`core_tr_low < core_tr_high` 且处于 TR 语境），直接剔除落在 `[core_tr_low + 0.38 * H, core_tr_low + 0.62 * H]` 区间内的候选位；
   - **实体反复穿透过滤**：统计 `body_lo < L - 0.35 * zone_tol` 且 `body_hi > L + 0.35 * zone_tol` 的全实体穿线根数 `slice_throughs`，超过 `max(2, reaction_count)` 直接剔除。

### 1.2 历史有效测试（Effective Reaction）与三步真互换（Strict 3-Step Flip）

1. **历史有效测试定义（严格因果，仅用于验证历史关键位成立，不用于延迟 `B0` 入场）**：
   - 历史某根 `k`（`k <= n - 2`）满足触及：
     - **阻力测试（`RES_TEST`）**：`L - 0.35 * zone_tol <= high[k] <= L + 0.85 * zone_tol` 且 `close[k] <= L + 0.25 * zone_tol`；
     - **支撑测试（`SUP_TEST`）**：`L - 0.85 * zone_tol <= low[k] <= L + 0.35 * zone_tol` 且 `close[k] >= L - 0.25 * zone_tol`。
   - **有效反应确认**：在之后的已闭合窗口 `m ∈ [k + 1 .. min(k + W, n - 1)]`（`W = key_level_reaction_window_bars = 5`）内：
     - `RES_TEST`：在出现任何一根 `close > L + B_break * ATR` 之前，存在 `min(low[k+1..m]) <= L - R_min * ATR[k]`；
     - `SUP_TEST`：在出现任何一根 `close < L - B_break * ATR` 之前，存在 `max(high[k+1..m]) >= L + R_min * ATR[k]`；
     - 仅在 `m` 闭合后才确认该次有效测试成立（确认索引 `confirm_idx = m < n`，严格无未来函数）。
   - **独立性间隔**：两次相邻有效测试须间隔 `>= key_level_min_gap_bars`（默认 `5` 根）。
   - **历史成位门槛**：至少拥有 `>= 2` 次历史有效测试，或完成下方三步真互换。

2. **三步真互换（`flip_verified = True`）严格顺序**：
   - **Step 1（原侧有效防守）**：在 `t1` 确认至少 1 次原侧（如阻力 `RES_TEST`）有效反应；
   - **Step 2（收盘有效突破）**：在 `t2 > t1` 出现有效突破至对侧——满足以下任一条件：
     - 连续 2 根收盘突破 `L ± B_break * ATR[t-1]`（`B_break = key_level_break_close_atr = 0.25`）；或
     - 单根强势实体突破收盘超出 `L ± 0.50 * ATR[t-1]` 且 `body_ratio >= 0.50`；
   - **Step 3（对侧回踩反应）**：在 `t3 > t2` 从对侧回踩该位（如原阻力转支撑 `SUP_TEST`），且形成有效反应（历史上走出 `>= R_min * ATR`，或在当前 `B0` 满足下方 1.3 量化信号 K 收盘条件）。

### 1.3 当前入场触发量化定义（`B0` 信号 K 收盘，避免等 1 ATR 追晚）

历史测试用 `R_min * ATR` 验真关键位；但**当前实时 `B0` 触发 `REACTED` 不等走出 1 ATR**，改为严格量化的 Al Brooks 信号 K 收盘条件（零主观模糊）：

- **多头拒绝反应（`BULL_REACTION`，用于支撑位 / 向上突破回踩互换位）**：
  1. **近期触及**：`B0` 或 `B-1`（允许经典 2-bar reversal）触及关键位下沿且未失守：`min(low[B-1], low[B0]) <= L + zone_tol` 且 `min(low[B-1], low[B0]) >= L - 0.90 * zone_tol`；
  2. **收盘站稳关键位上方**：`close[B0] >= L + 0.10 * ATR[B-1]`；
  3. **信号 K 质量（非微弱十字星）**：`bar_range[B0] >= 0.45 * ATR[B-1]` 且 `close_pos[B0] = (close - low) / (high - low) >= 0.65`，且满足以下二选一：
     - 阳线实体：`close[B0] > open[B0]` 且 `body_ratio[B0] >= 0.35`；或
     - 强下影拒绝锤子线：`(min(open, close) - low) / bar_range >= 0.45` 且 `close[B0] >= open[B0] - 0.15 * bar_range`。

- **空头拒绝反应（`BEAR_REACTION`，用于阻力位 / 向下跌破反抽互换位）**：完全对称：
  1. `max(high[B-1], high[B0]) >= L - zone_tol` 且 `max(high[B-1], high[B0]) <= L + 0.90 * zone_tol`；
  2. `close[B0] <= L - 0.10 * ATR[B-1]`；
  3. `bar_range[B0] >= 0.45 * ATR[B-1]` 且 `close_pos[B0] <= 0.35`，且满足（阴线 `body_ratio >= 0.35` 或上影线占比 `>= 0.45` 且 `close <= open + 0.15 * bar_range`）。

### 1.4 五态完整状态机（互斥且完备，按优先级判定）

对每个通过 1.1/1.2 成位门槛的水平关键位，在 `B0` 闭合时刻按以下严格顺序分配唯一状态（覆盖价格空间 100% 全部情形）：

| 优先级 | 状态 (`state`) | 精确判定条件（基于 `<= B0` 已闭合 K 线） | 图表展示 | AI 输入资格（需 Stage 3 通过后） |
| :---: | :--- | :--- | :--- | :---: |
| 1 | **`BROKEN`** | 最近一次事件为有效收盘击穿（连续 2 根超 `B_break * ATR` 或单根强势超 `0.50 * ATR`），且尚未出现对侧回踩测试 | 淡化/截断于突破点，不争视觉 | **禁止** |
| 2 | **`REACTED`** | 非 `BROKEN`；满足 1.3 节 `B0` 量化信号 K 反应（`BULL_REACTION` / `BEAR_REACTION`） | 亮靛蓝实/点划线 + 标注 `已反应·顺势/逆势` | **仅限 `1D 美股正股/ETF` 且 `with_trend=True`（须过 Stage 3）** |
| 3 | **`TOUCHING`** | 非 `BROKEN / REACTED`；`B0` 或 `B-1` 价格区间与 `[L - zone_tol, L + zone_tol]` 相交，且未有效击穿 | 靛蓝虚点线 + 标注 `触及中` | **禁止（未在 Stage 3 单独回测前不放行）** |
| 4 | **`APPROACHING`** | 非前三态；未破位且 `|close[B0] - L| <= key_level_approach_atr * ATR`（默认 `0.75 ATR`） | 浅灰蓝细虚线 + 标注 `接近` | **禁止** |
| 5 | **`IDLE`** | 未破位且 `|close[B0] - L| > key_level_approach_atr * ATR`（离现价远且未破） | 默认不画（保持图面干净，仅保留在调试对象中或过滤） | **禁止** |

### 1.5 顺势标记、排序与参数收口

1. **顺势客观标记（`with_trend: bool`）**：
   - 有效大周期（`effective_market_cycle`）为多头（`SPIKE_BULL / TIGHT_BULL_CHANNEL / BROAD_BULL_CHANNEL`）：仅 `BULL_REACTION` 为 `with_trend = True`；
   - 有效大周期为空头（`SPIKE_BEAR / TIGHT_BEAR_CHANNEL / BROAD_BEAR_CHANNEL`）：仅 `BEAR_REACTION` 为 `with_trend = True`；
   - `TRADING_RANGE`：下沿 35% 以内 `BULL_REACTION` 或上沿 65% 以上 `BEAR_REACTION` 为 `with_trend = True`（高抛低吸顺区间结构）；
   - `UNCERTAIN`：`with_trend = False`（保守不标顺势）。
   - **职责边界**：Layer-1 仅提供客观状态与 `with_trend`，不生成主观下单建议；逆势反应（`with_trend = False`）不进 AI 放行白名单，仅作图表提示。
2. **排序规则（彻底废除按总触及次数排序）**：
   - 仅保留非 `IDLE` 的活跃位参与展示与截断（最多 2 条，相互间距 `>= 1.35 * ATR`）；
   - 排序键由高到低：`(state_priority [REACTED=3 > TOUCHING=2 > APPROACHING=1 > BROKEN=0], flip_verified, with_trend, recent_reaction_crispness, -distance_atr, -bars_since_last_reaction)`。
3. **新增 `EngineThresholds` 参数（全部显式配置，零埋藏魔法数）**：
   - `key_level_zone_atr: float = 0.45`
   - `key_level_reaction_min_atr: float = 1.0`（Dev 时段从 `{0.8, 1.0, 1.25}` 选定后冻结）
   - `key_level_reaction_window_bars: int = 5`
   - `key_level_break_close_atr: float = 0.25`
   - `key_level_approach_atr: float = 0.75`
   - `key_level_min_gap_bars: int = 5`
   - `key_level_signal_min_range_atr: float = 0.45`
   - `key_level_signal_close_pos: float = 0.65`（空头对称 `<= 0.35`）

---

## 2. Stage 3：严格分时段双基线回测与硬通过线（预注册）

### 2.1 数据池与严格分时段（调参与验收物理隔离）

1. **固定标的池（执行前锁定，严禁事后挑股）**：
   - 采用固定 **100 只高流动性美股大盘股与核心 ETF**（标普 100 成分股 + `SPY/QQQ/IWM/SMH/XLK/XLF/XLE/XLV/XLI/DIA`，`1D` 复权一致 OHLCV，缓存至本地 `.gitignore` 目录 `data/kl_backtest_cache/`）。
   - **样本量预估与预注册扩容规则**：若 100 只标的在冻结验收时段（5 年约 `125,000` 个交易日样本）上，主实验组触发次数 `< 1,500` 笔，则按**事前冻结规则**顺序增补标普 500 流动性排名第 101–160 名的标的直至达到 `N >= 1,500`（绝不按收益筛选）。
2. **严格三段零重叠时区切分**：
   - **Dev 调参时段**：**`2014-01-01` ～ `2020-12-31`**（7 年，约 `176,000` 股·日）。
     - **唯一允许调参的时段**：在此区间比较 `key_level_reaction_min_atr ∈ {0.8, 1.0, 1.25}`（最多 3 组预设候选，不做暴力网格搜索），选定 **1 组**参数后即刻冻结写入代码。
   - **Acceptance 冻结验收时段（单次终验，严禁回头调参）**：**`2021-01-01` ～ `2025-12-31`**（5 年，约 `125,000` 股·日）。
     - 使用 Dev 锁定的唯一参数**一次性运行**并按 2.4 节硬门禁直接裁决 `PASS / FAIL`。
   - **纯 2026 辅助观察窗（与 Acceptance 零重叠）**：单独列报 **`2026-01-01` ～ `2026-12-23`** 的纯 2026 年子窗指标作辅助观察（完全独立于 `2021–2025` 验收集，不替代主门禁）。
   - **防污染**：全过程绝不读取 `data/holdout_v2/set_b_sealed/`。

### 2.2 实验组与同规则随机对照组（严格数量与规则双对齐）

在每一个交易日 `t`（严格仅喂入 `df[:t+1]` 因果切片）：

- **实验组（Treatment）**：
  - **主实验组 `T_MAIN`**：关键位 `state == "REACTED"` 且 `with_trend == True`（已内含 1.3 节量化信号 K 收盘、1.1 节中轴过滤与切穿过滤，每图最多 `2` 条活跃位，当日实际活跃条数记为 `K_t ∈ {0, 1, 2}`）；
  - **细分观察组 `T_FLIP`**：`T_MAIN` 中额外满足 `flip_verified == True` 的三步真互换子集；
  - **全部反应组 `T_ALL`**：不限 `with_trend` 的全部 `REACTED`（仅作诊断对比，验证顺势过滤增益）。

- **同规则随机价位对照组（Control `C_RAND` — 每天抽取同等数量 `K_t` 条 + 100% 相同规则！）**：
  - 对每个 `(symbol, bar_t)`，**读取实验组当日通过成位门槛的候选水平位数量 `K_t`（`0 / 1 / 2` 条）**，用确定性种子 `seed = sha256(symbol, date_t)` 在当前 100 根可见价格区间 `[vis_lo, vis_hi]` 内**抽取完全相同数量 `K_t` 条随机水平价位**（同样满足相互间距 `>= 1.35 * ATR`），确保实验组与对照组每天的触发机会与价位分布 100% 对等；
  - **强制经过与实验组 100% 相同的全部过滤与触发条件**：
    1. 同样的活跃 TR `38%–62%` 中轴硬排除；
    2. 同样的实体反复切穿过滤；
    3. 同样的 1.3 节 `B0` 触及 + 量化信号 K 收盘条件（`BULL_REACTION / BEAR_REACTION`）；
    4. 同样的 `with_trend == True` 大周期同向过滤；
    5. 同样的入场、止损、目标、超时、手续费、同棒保守判亏与去重独立性规则。
  - 另输出**同日期分层配对对照**（确保实验组与对照组在牛市/熊市/震荡月份的时间分布完全一致，消除大盘 Beta 漂移干扰）。

### 2.3 交易结算规则（实验组与对照组完全一致）

1. **主口径入场方式（信号 K 收盘价入场 — `PRIMARY_CLOSE`）**：
   - 实验组与对照组统一按信号 K `t`（`B0`）的**收盘价 `entry = close[t]`** 入场；
   - **初始止损与 `1R` 定义**：多单 `SL = low[t] - 0.05 * ATR[t]`，空单 `SL = high[t] + 0.05 * ATR[t]`；
   - `risk = |close[t] - SL|`，维持原有风险过滤 **`0.50 * ATR[t] <= risk <= 2.50 * ATR[t]`**（过滤极窄噪点与巨型高潮棒，两组 100% 一致）。
2. **附报两个对照入场口径（与主口径并列汇报，验证结论稳健性）**：
   - **对照口径 A — 次日开盘成交（`NEXT_OPEN`）**：按 `entry = open[t + 1]` 成交，止损仍固定在信号 K 极值 `SL = low[t] - 0.05 * ATR[t]`（空单对称 `high[t] + 0.05 * ATR[t]`）；**若 `open[t + 1]` 已直接越过止损位（多单 `open[t + 1] <= SL` 或空单 `open[t + 1] >= SL`），则该笔不成交，并单独统计 `gap_past_sl_skipped` 笔数**；成交笔按 `risk = |entry - SL|` 同样适用 `[0.50 * ATR[t], 2.50 * ATR[t]]` 过滤。
   - **对照口径 B — 下一根突破成交（`NEXT_STOP_BO`）**：在 `t + 1` 挂止损突破单（多单 `trigger = high[t] + tick`，空单 `trigger = low[t] - tick`）；**若 `open[t + 1]` 已越过止损位同样不成交并单列统计**；若 `open[t + 1]` 顺向跳空越过触发价则按更不利的 `open[t + 1]` 成交；若 `t + 1` 未触及触发价记为 `UNFILLED` 并如实汇报 `fill_rate`。
3. **交易成本**：单边 `4 bps`（双边 `8 bps`，对齐 `BPAStructureSnapshot.commission_bps`），折算进净盈亏 `R`。
4. **止损、止盈判定与保守同棒规则**：
   - **严格从 `t + 1` 开始判定**止损与止盈（主口径 `close[t]` 入场不在 `t` 棒自身结算）；
   - 分别独立结算 **`1R` 达标**（TP = `entry ± 1.0 * risk`）与 **`2R` 达标**（TP = `entry ± 2.0 * risk`）；
   - **同棒双触保守判亏**：若任意一根 K 线 `t + k`（`k >= 1`）同时触及 `SL` 与 `TP`（如多单 `low <= SL` 且 `high >= TP`），**一律判亏（`-1R`，`hit = False`）**！
5. **超时规则**：最大持仓窗口 **`T_max = 20` 根日线**（即 `t + 1 .. t + 20`）。第 `t + 20` 根收盘仍未触及 `SL` 或 `TP` 时：
   - 对 `1R / 2R` 达标率统计：记为**未达标（`hit = False`）**；
   - 对净期望 `E[R]` 统计：按 `close[t + 20]` 扣双边 `8 bps` 成本平仓结算。
6. **样本独立性（去簇锁）**：同一 `(symbol, direction)` 上，一笔触发成交后，在其结算退出（触及 `SL / TP` 或满 20 根超时）之前，忽略后续重复触发，确保每笔成交对应独立行情事件。

### 2.4 硬通过线与准入裁决（全部在运行前锁死）

| 门禁 | 类型 | 精确硬标准（仅在冻结验收时段 `2021–2025` 裁决） |
| :--- | :---: | :--- |
| **Gate 1：统计检验力** | 必过 | 主实验组 `T_MAIN` 与对照组 `C_RAND` 的独立成交笔数均 **`N >= 1,500`**（确保对 `50% vs 55%` 的 5pp 差异具备 `>= 80%` 检验力） |
| **Gate 2A：相对随机正边缘** | **必过（AI 准入硬门槛）** | 计算差值 $\Delta p_{1R} = p_{\text{KL},1R} - p_{\text{ctrl},1R}$ 与 $\Delta p_{2R} = p_{\text{KL},2R} - p_{\text{ctrl},2R}$，同时采用 **Newcombe-Wilson 95% CI** 与 **按自然月分块 Bootstrap 95% CI（2,000 次，消除同日跨股相关性）**：<br>满足以下二选一：<br>① $\Delta p_{1R}$ 的**两种 95% CI 下限均 `> 0`** 且净期望差 $\Delta E[R]_{1R}$ 块 Bootstrap 95% CI 下限 `> 0`；<br>② $\Delta p_{1R} \ge 0$ 且 $\Delta p_{2R}$ 与净期望差 $\Delta E[R]_{2R}$ 的**两种 95% CI 下限均 `> 0`**。 |
| **Gate 2B：绝对正期望门槛** | **必过（防止“两组都亏只是少亏一点”）** | 主实验组 `T_MAIN` 扣除双边 `8 bps` 成本后的绝对净期望 **`E[R]_{KL} > 0`**（对应通过的 `1R` 或 `2R` 结算口径，且其按自然月分块 Bootstrap 95% CI 下限 **`> 0`**）。 |
| **Gate 3：随机游走诊断（Baseline A）** | 仅作诊断参考 | 在 100 组匹配波动率的高斯随机游走 vs 100 组真实美股上对照汇报 `active_level_rate`、`flip_verified_rate` 与 `reaction_count` 分布。**明确声明：随机游走 5 根内也常走出 1 ATR，Baseline A 仅检验结构密度差异，不能证明盈利能力，最终准入完全取决于 Gate 1 + Gate 2A + Gate 2B。** |

### 2.5 失败即关闭（Fail-Closed）与“只解锁测过范围”原则

- **若 Gate 1 + Gate 2A + Gate 2B 在 `2021–2025` 验收时段全部通过**：
  - **严格只解锁实际回测验真过的唯一子集**进入 `to_compact_prompt_dict()`：
    - 仅限 **`ltf_timeframe == "1D"`** + **美股正股 / 核心 ETF**（不含期货 `ES=F / NQ=F`）+ **`state == "REACTED"`** + **`with_trend == True`**；
    - 导出字段为 `{price, state, reaction_direction, with_trend, flip_verified, distance_atr, reaction_count, origin_bar_idx}`。
  - **以下未单独回测验真的范围全部继续拦截、不得随之放行进 AI**：
    - `TOUCHING` 状态；
    - 逆势反应（`with_trend == False`）；
    - 日内周期（`1H / 15m`）；
    - 指数期货（`ES=F / NQ=F`）。
    （未来若需开放其中任意一项，必须单独补充对应品种/周期/状态的预注册回测并通过同等门禁。）
- **若任意一项门禁未通过**：如实归档完整回测报告，**严禁在 `2021–2025` 上反复调参凑数**，保持 `horizontal_key_levels` 永久移出 AI 输入（仅作图表辅助显示）。
