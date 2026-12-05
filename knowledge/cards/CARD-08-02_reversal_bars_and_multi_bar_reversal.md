---
card_id: CARD-08-02
chapter: "08A – 08D Candles, Setups, and Signal Bars"
title: "买入/卖出反转 K 最低标准与多 K 反转（Multi-Bar Reversal）"
source_pages: [5, 6, 7]
role: ENTRY_PLAYBOOK
applicable_stages: [STAGE1_HTF, STAGE2_1H_DRILLDOWN]
trigger_cycles: [TIGHT_BULL_CHANNEL, TIGHT_BEAR_CHANNEL, BROAD_BULL_CHANNEL, BROAD_BEAR_CHANNEL, TRADING_RANGE]
trigger_patterns: [DOUBLE_BOTTOM, DOUBLE_TOP, TRADING_RANGE_FAILED_BO_BEAR, TRADING_RANGE_FAILED_BO_BULL, BULL_FLAG, BEAR_FLAG]
trigger_flags: [EVAL_SIGNAL_BAR, PULLBACK_IN_TREND, NEAR_TR_EXTREME]
pair_with_traps: [CARD-08-04, CARD-08-03]
visual_cases: [CASE-p005-fig1, CASE-p005-fig2, CASE-p006-fig1, CASE-p007-fig1]
code_checkable: true
---

# `CARD-08-02`：买入/卖出反转 K 最低标准与多 K 反转（原笔记 `p.5–7`）

## 1. 适用背景与触发前提
- 适用于以下两类高频场景：
  1. **趋势回调买入（PB in Bull Trend）**：评估回调末端是否出现合格 `Buy Reversal Bar`（含阴线收中点上的特例）[p.5]；
  2. **震荡区间顶部反转测试 / 底部双底反转**：评估 `Bear Reversal Bar` 及两根及以上组成的 `Multi-Bar Reversal (2B Reversal)`。[p.6–7]

## 2. 无损核心细则与量化概率
- **好的买入反转 K 线最低标准（Buy Reversal Bar: Minimum Needed）** `[p.5]`：
  - 用于上涨趋势回调（PB）买入的信号 K，**收盘价必须高于整根 K 线的中点位置**（`Close above its midpoint`）；
  - **关键区分（防止机械误杀）**：**可以是阴线（bear body）**！只要满足收盘价高于中点，就是合格的 `Buy Reversal Bar`；当然阳线实体（`Bull Reversal Bar`）是最强的买入信号 K，盈利概率更高；
  - **入场执行**：在信号 K 上方挂 `Stop Order`，价格向上突破即成交买入，期待上涨延续；
  - 上涨趋势 PB 中只要出现收盘高于实体/中点的 K 线，上方突破皆可作为顺势入场扳机。
- **急跌小十字星风险提示** `[p.5]`：
  - 急速下跌之后出现的小十字星，即使下影线正好位于关键支撑阻力位，后续也往往会出现几段反复行情（未必立刻单边反转）。
- **好的卖出反转 K 线（Sell / Bear Reversal Bar）** `[p.6]`：
  - **常见位置**：通常出现在震荡区间的顶部（对顶部的测试）；尤其当市场在 TR 中走出**两段式上涨**之后，交易者寻找反转（即经典的 **`2nd leg trap`**）；
  - **关键特征**：① 开盘价接近或高于前一根 K 线的收盘价，收盘价却明显低于前一根收盘价；② **上影线长度约为实体部分的 `1/3` 或 `1/2`**；③ 下影线很短或没有；
  - **最强形态 `Bear Reversal Bar`**：同时满足阴线（收盘 < 开盘）+ 收盘低于整根 K 线中点。
- **多 K 反转（Multi Bar Reversal / 2B Reversal）** `[p.6–7]`：
  - 在更高时间周期图表上，当前周期的连续多根 K 线会合并成一根标准反转 K，因此更高周期常更直观看到单根反转 K（如 5min 图可对应看 10min / 15min）；
  - **实战纪律（切勿因切周期踏空）**：所有优质反转在小周期本质都是多 K 反转，**不要盲目在不同时间周期之间切来切去找“完美单 K”**，专注当前主图，**像对待普通单根信号 K 一样对待多 K 反转**即可！

## 3. 多空对手盘心理与订单流逻辑
- **为什么阴线也能当 `Buy Reversal Bar`**：在上涨趋势回调里，价格一度砸出长下影线但收盘被买盘强行拉回到整根 K 线中点之上，虽然收盘略低于开盘（呈阴线），但长下影线已经暴露了下方强承接买盘，顺大势挂上方 Stop Order 仍具正期望。[p.5]
- **区间顶部 `2nd leg trap` 心理**：在 TR 内经历第一段上涨→回调→第二段强势冲顶后，追高新手以为要向上突破，结果在区间上沿撞上空头卖压砸出长上影 Bear Reversal Bar，套牢追多盘并引发快速回落。[p.6]
- **多 K 反转的实质**：大阴线测试前低触发止损后，紧接下一根强阳线把下跌全部吞没，等价于大周期一根完美长下影阳线，瞬间把破位追空的空头套在地板上。[p.7]

## 4. 例外情形、边界条件与失效红线
- **阴线 `Buy Reversal Bar` 仅适用于顺趋势回调（PB）等好背景**：其胜率弱于阳线 `Bull Reversal Bar`，在逆势或恶劣背景下不可降低信号 K 质量要求。[p.5, p.8]
- **急速下跌后单根小十字星**：哪怕影线精准踩在支撑位，也要警惕走出多段震荡/二次探底，不可盲目当 V 反抄底。[p.5]
- **严禁为了找“好看的单根反转 K”不断切换多个时间周期**：会导致犹豫并错过主周期最佳入场点。[p.6]

## 5. 原笔记实盘案例逐 K 拆解
- **案例 1：`Buy Reversal Bar`（阴线收中点上，`CASE-p005-fig1` & `CASE-p005-fig2`）** `[p.5]`：
  - **图 1**：清晰上涨趋势回调中，蓝色高亮 K 线为阴线实体但带明显下影且收盘高于整柱中点（标注 `Buy reversal bar, not bull reversal bar, since bear body`），突破其上方后连续拉出两根大阳线；
  - **图 2**：绿色高亮两处均为带长下影收在中点上的阴线反转柱，后续均触发显著上涨，但文字明确强调 `Bull reversal bar`（阳线）仍是最强、胜率最高的买入信号 K。
- **案例 2：`10/13 QQQ 日内 5min`（TR 顶部 2nd leg trap 卖出反转 K，`CASE-p006-fig1`）** `[p.6]`：
  - **左侧背景**：震荡区间内先有一波上涨遇阻大跌，随后经历两段式上涨回测前高（橙色微倾阻力线）。
  - **关键 K 线演变**：红色向下箭头指向一根长上影实体阴线（上影触及橙线测试前高失败，收盘远低于前一根收盘且几乎无下影），构成标准 `Bear Reversal Bar` + `2nd leg trap`，紧接连续实体阴线一路砸向区间底部（绿色箭头处出现反转阳线）。
- **案例 3：`10/13 NQ 日内 5min`（DB + 2B Reversal 多 K 反转，`CASE-p007-fig1`）** `[p.7]`：
  - **左侧背景**：背景趋势极其重要；价格经历一段急速下跌测试前期低点（橙色微倾上升支撑线），构成双底（DB）。
  - **关键 K 线演变**：蓝色方框内是一根测试前低的实体阴线紧接一根强阳线（绿色向上箭头），两根合并即高时间周期的一根完美反转 K（`2B Reversal`），随后一路大涨突破前高。

## 6. 实盘看图逐条核对清单（Checklist）
- [ ] 在上涨趋势回调买入时，信号 K 收盘是否严格高于整柱中点（若为阳线则加分；若为长下影阴线仅在强顺势 PB 背景下接受）？
- [ ] 在区间顶部做空时，是否出现两段式上涨测试上沿 + 开盘近/高前收、收盘远低前收、上影占 `1/3–1/2` 且无长下影的 `Bear Reversal Bar`？
- [ ] 遇到“一阴紧接一强阳（或一阳紧接一强阴）”测试关键位时，是否按 `Multi-Bar Reversal (2B)` 识别，未因强求完美单 K 而漏掉信号？
- [ ] **否决项**：若急跌后仅现小十字星且无双底/二次确认，或回调信号 K 收盘低于自身中点（做空则高于中点），直接否决 Stop Order 入场。
