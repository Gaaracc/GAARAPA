---
card_id: CARD-XX-01
chapter: "<原笔记章节编号与标题>"
title: "<单一细分专题名称>"
source_pages: [0, 0]
role: ENTRY_PLAYBOOK          # 枚举: ENTRY_PLAYBOOK | TRAP_WARNING | DISCRIMINATOR | INVALIDATION | PSYCHOLOGY
applicable_stages: [STAGE1_HTF, STAGE2_1H_DRILLDOWN]  # 枚举: STAGE1_HTF | STAGE2_1H_DRILLDOWN | POST_ENTRY_WATCH
trigger_cycles: []            # 例: SPIKE_BULL, TIGHT_BULL_CHANNEL, BROAD_BULL_CHANNEL, TRADING_RANGE, ...
trigger_patterns: []          # 例: DOUBLE_BOTTOM, WEDGE_TOP, DESCENDING_TRIANGLE, MAG_20, ...
trigger_flags: []             # 例: TREND_BARS_GE_20, PULLBACK_GE_20, NEAR_EMA20, OPEN_GAP, ...
pair_with_traps: []           # 若本卡为机会类，必填至少 1 张反向陷阱卡 ID
visual_cases: []              # 关联 knowledge/cases/ 下的原图案例 ID
code_checkable: false         # 是否包含可编译为 Layer-1/Layer-3 Python 代码的量化细则
---

# `<card_id>`：`<专题标题>`（原笔记 `p.XX–p.XX`）

## 1. 适用背景与触发前提
- （明确写出该细则生效所需的大/小周期背景，禁止脱离背景单独套用）[p.XX]

## 2. 无损核心细则与量化概率
- （逐条完整保留原笔记全部细则、判定标准、具体数值与概率，不压缩、不合并）[p.XX]

## 3. 多空对手盘心理与订单流逻辑
- （明确写清：此时强/弱多头在想什么、强/弱空头在想什么、谁被套、谁的止损在哪、谁在获利了结）[p.XX]

## 4. 例外情形、边界条件与失效红线
- （完整保留所有“但是/除非/如果出现 X 则失效”的边界条件与反例）[p.XX]

## 5. 原笔记实盘案例逐 K 拆解
- **案例 `<标的> <日期> <周期>`** `[p.XX]`：
  - 左侧背景：
  - 关键 K 线演变（保留原图 K 编号与画线逻辑）：
  - 结论与作者复盘教训：

## 6. 实盘看图逐条核对清单（Checklist）
- [ ] 检查项 1：
- [ ] 检查项 2：
- [ ] 否决项（满足即直接放弃）：
