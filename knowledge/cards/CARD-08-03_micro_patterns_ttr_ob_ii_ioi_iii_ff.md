---
card_id: CARD-08-03
chapter: "08A – 08D Candles, Setups, and Signal Bars"
title: "微结构 K 线组合（OB / IB / ii / ioi / iii）、TTR 空间陷阱与 Final Flag 预警"
source_pages: [6, 7]
role: DISCRIMINATOR
applicable_stages: [STAGE1_HTF, STAGE2_1H_DRILLDOWN, POST_ENTRY_WATCH]
trigger_cycles: [TIGHT_BULL_CHANNEL, TIGHT_BEAR_CHANNEL, BROAD_BULL_CHANNEL, BROAD_BEAR_CHANNEL, TRADING_RANGE]
trigger_patterns: [OUTSIDE_BAR, INSIDE_BAR, II_PATTERN, IOI_PATTERN, III_PATTERN, TIGHT_TRADING_RANGE, FINAL_FLAG]
trigger_flags: [MICRO_COMBO_DETECTED, TTR_DETECTED, TREND_BARS_GE_20]
pair_with_traps: [CARD-08-04]
visual_cases: [CASE-p006-fig2, CASE-p007-fig2]
code_checkable: true
---

# `CARD-08-03`：微结构 K 线组合（OB/IB/ii/ioi/iii）、TTR 陷阱与 Final Flag（原笔记 `p.6–7`）

## 1. 适用背景与触发前提
- 当当前周期 Micro 图（最近 10–32 根 K 线）出现外包线、内包线组合（`ii / ioi / iii`）、窄幅密集重叠区（`TTR`）或趋势末期紧缩盘整（`Final Flag`）时激活。[p.6–7]
- 核心作用：**区分哪些微结构是高胜率突破模式（BOM / 旗形），哪些是低空间陷阱（OB / TTR / Final Flag）**。

## 2. 无损核心细则与量化概率
- **Outside Bar（外包线 `ob`）** `[p.6–7]`：
  - **定义**：当前 K 线高点高于前高，且低点低于前低；
  - **常态定性**：**通常不作为直接买入的信号，在 TR 中经常是一个陷阱**；
  - **唯一例外用法（必须叠加趋势 + TTR 背景）**：
    - 在 **`TTR（窄震荡区间）+ 上涨趋势`** 中，最好是在**阴线 OB 的低点**买入；
    - 在 **`TTR + 下跌趋势`** 中，最好是在**阳线 OB 的高点**卖出。
- **Inside Bar（内包线 `ib`）** `[p.6]`：
  - **定义**：当前 K 线高点不超过前一根高点，低点也不低于前一根低点，完全被前一根包住；
  - **高胜率场景**：当**上涨趋势 PB 回调到 EMA20** 时，如果 `ib` 的收盘价收在高点，就是一个很好的做多信号。
- **`ii`（inside - inside）** `[p.7]`：
  - 连续两根内包线形成的盘整突破形态；
  - **方向偏好**：在上升趋势中，`ii` 模式优先考虑顺势做多，而非做空（下跌趋势对称）。
- **`ioi`（inside - outside - inside）** `[p.7]`：
  - 外包线后紧接内包线的反转/突破形态（Breakout Mode）；
  - 在趋势里可能构成一个顺势牛旗（或熊旗）。
- **`iii`（inside - inside - inside）** `[p.7]`：
  - 连续三根内包线，属于强烈突破模式（BOM）；
  - **小周期本质**：在小一级周期里，这就是一个**收敛三角形**，即将选择方向突破；
  - **趋势末期警示**：若出现在一段趋势末期，可能是即将发生反转的前兆。
- **Tight Trading Range（TTR 窄震荡区间）** `[p.7]`：
  - 面对极窄重叠震荡区间，**最好的方式是观望等待有效突破**，因为即使使用限价单去做 scalp 也很难赚到钱；
  - **绝对波动空间核验（极重要！）**：图表纵轴自动放大后会让人产生“波动很大”的视觉错觉，实则区间高低点之间绝对价差极小（例如 QQQ 仅 1 美元波动），根本无盈利空间。
- **Final Flag（最终旗形）** `[p.7]`：
  - 当在**一段趋势的后期**看到比较窄、紧密的 TR 时，必须警惕趋势可能已经接近结束或即将反转；
  - 趋势彻底结束前常伴随一次 `buy climax` 或 `sell climax` 最后一冲。

## 3. 多空对手盘心理与订单流逻辑
- **Outside Bar 为何常成陷阱**：单根 K 线内先把一侧止损扫掉又暴力拉破另一侧高点，说明多空在同一根 K 线上双双激烈争夺、缺乏共识，后续往往演变为多根重叠盘整把追突破者两面打脸。[p.6]
- **为什么 `ii / ioi / iii` 是突破蓄力**：波动率被逐根压缩（小周期即收敛三角形），多空达成短期极度均衡，一旦一方打破边界便会触发对侧止损推动单边。[p.7]
- **为什么 TTR 连限价单都难赚**：因为高低点间绝对空间太窄，扣掉点差、滑点与反向扫单风险后，盈亏比和数学期望均极差。[p.7]

## 4. 例外情形、边界条件与失效红线
- **严禁把 TTR 视觉放大图当成宽震荡区间做 BLSHS**：必须核查绝对价格波动宽度与平均 K 线高度（ATR）比例，空间不够一律观望等突破。[p.7]
- **严禁忽视趋势位置去交易 `ii / iii`**：趋势中段 `ii / iii` 优先顺势突破；趋势后期紧密 `TTR / ii / iii` 必须高度防备 **Final Flag** 假突破反转！[p.7]
- **严禁直接追突破 TR 中的 Outside Bar**：除非满足 `TTR + 明确大趋势` 且按反向极值（阴 OB 低点买 / 阳 OB 高点卖）操作。[p.6–7]

## 5. 原笔记实盘案例逐 K 拆解
- **案例 1：`10/10 QQQ 日内 5min`（Outside Bar 陷阱，`CASE-p006-fig2`）** `[p.6]`：
  - **左侧背景**：强阴线连续下跌后企稳。
  - **关键 K 线演变**：蓝色方框内走出一根阳线 `Outside Bar`（高点突破前高、低点跌破前低），表面看似强反转启动，但紧接其后全是一排小实体重叠阴线与十字星横盘磨人，直接追多根本走不出顺畅利润，印证“OB 通常是一个陷阱”。
- **案例 2：`10/14 QQQ 日内 5min`（Tight Trading Range 放大空间幻觉，`CASE-p007-fig2`）** `[p.7]`：
  - **关键 K 线演变**：一长排近 20 根大小不一但中心高度重叠、影线上下乱扎的横向窄震荡区间。
  - **作者复盘点睛**：图是放大的，实际高低点之间只有 **1 块钱的波动**，即使拿限价单高抛低吸 scalp 也很难盈利——唯一正确策略是空仓等待真正突破。

## 6. 实盘看图逐条核对清单（Checklist）
- [ ] 若出现 `Outside Bar`，是否检查了其处于 TR 陷阱中（禁追突破），还是满足 `TTR + 强趋势` 的低买阴 OB / 高卖阳 OB 例外？
- [ ] 若上涨趋势 PB 至 EMA20 出现 `ib`，其收盘是否接近高点？
- [ ] 若出现 `ii / ioi / iii`，是否结合趋势早/中/末期区分了「顺势牛/熊旗」vs「末期 Final Flag」？
- [ ] 面对横向重叠盘整，是否核查了真实绝对价格空间与 ATR，排除了“纵轴放大造成的 TTR 盈利幻觉”？
- [ ] **否决项**：确认属于空间不足的 TTR 或 TR 内的孤立 Outside Bar 追单，一律输出 `NO_TRADE`。
