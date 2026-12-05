---
name: pa-knowledge-router
description: >-
  Deterministic 0-token retrieval and context-packing protocol for selecting lossless atomic knowledge cards from knowledge/cards/ and reference charts from knowledge/cases/ prior to analyzing a stock chart or monitoring an open position.
  Use before any chart analysis or position invalidation check to assemble a focused, unbiased knowledge bundle without context bloat.
---

# 看图知识按需路由与正反配对装包规程（`pa-knowledge-router`）

本 Skill 专职规定**在看图推理之前，如何从 `knowledge/` 本地知识库中精准召回对应原子卡片与原书对照图，并强制组装防偏见上下文包**。  
**铁律：严禁全量加载全部知识卡片；严禁只召回单边顺势卡片而不配对反向陷阱卡。**

---

## 一、输入与输出契约

### 输入：场景指纹（Context Fingerprint）
由确定性几何层（Layer-1）或持仓监控器提供，必须包含：
- `operating_mode`：`STAGE1_HTF`（`1W/1D` 大周期扫描） | `STAGE2_1H_DRILLDOWN`（`1H` 精细入场下钻） | `POST_ENTRY_WATCH`（已入场结构失效监控）；
- `market_cycle`：当前周期分类标签；
- `candidate_patterns`：检出的候选几何形态列表；
- `active_flags`：激活的量化特征标志（如趋势根数阈值、回调深度、缺口状态、均线状态、开盘时段、距财报天数、大盘基准状态等）；
- `position_context`（仅 `POST_ENTRY_WATCH` 模式必填）：持仓方向、原入场 `card_id`、当前结构失效参考位。

### 输出：本次看图专属知识包（Knowledge Bundle）
- 1 份极简常驻宪法（`knowledge/core_constitution.md`）；
- 精选的 **Top 4–6 张**原子卡片完整全文（来自 `knowledge/cards/`）；
- **1–2 组**最匹配的视觉对照图及标注（来自 `knowledge/cases/`）；
- 路由溯源清单（记录每张卡片的命中原因与匹配分，供最终报告溯源）。

---

## 二、三模式定向路由规则

1. **模式 A · `STAGE1_HTF`（大周期扫描模式）**：
   - 仅检索 `applicable_stages` 包含 `STAGE1_HTF` 的卡片；
   - 优先匹配 `market_cycle`、`candidate_patterns` 以及趋势成熟度/大缺口/大周期影线相关 `active_flags`；
   - 屏蔽纯短线盘中微观噪音卡片。
2. **模式 B · `STAGE2_1H_DRILLDOWN`（`1H` 精细入场下钻模式）**：
   - 检索 `applicable_stages` 包含 `STAGE2_1H_DRILLDOWN` 的卡片；
   - 强制同时命中两类卡片：① 大周期锚点衔接类（通道边界 / 深度回调位 / 开盘时段与多周期对齐）；② 微观扳机评估类（信号 K 质量、跟随柱、回调计数）；
   - 继承 Stage 1 的大周期约束标志，避免小周期脱离大背景。
3. **模式 C · `POST_ENTRY_WATCH`（已入场结构失效监控模式）**：
   - **仅检索** `role == INVALIDATION` 或 `applicable_stages` 包含 `POST_ENTRY_WATCH` 的卡片；
   - 优先按 `position_context` 的持仓方向与原开仓 `card_id` 定向精准召回对应的失效细则与洗盘甄别卡，不加载无关开仓教学卡。

---

## 三、打分、预算上限与强制正反配对红线

### Step 1 · 读取索引打分（0-Token 确定性检索）
只扫描 `knowledge/manifest.yaml` 中的元数据标签，按以下权重计算候选卡片相关度：
- `candidate_patterns` 精确命中：`+3` 分/项；
- `active_flags` 精确命中：`+2` 分/项；
- `trigger_cycles` 精确命中：`+2` 分/项；
- 与当前 `operating_mode` 匹配：必须满足（不匹配直接过滤）。

### Step 2 · 强制「正反配对」（Anti-Confirmation Bias · 硬红线）
1. 遍历召回列表中的每一张 `role == ENTRY_PLAYBOOK`（机会类）卡片；
2. 读取其元数据中的 `pair_with_traps` 字段，**强制至少保留 1–2 张 `role == TRAP_WARNING` 或 `DISCRIMINATOR` 反向陷阱/甄别卡片进入最终包**；
3. 若未能在 `pair_with_traps` 中找到匹配项，必须按当前 `market_cycle` 兜底补充 1 张对应周期的最高优陷阱警示卡；**绝对不允许输出“全机会卡、零陷阱卡”的偏见知识包**。

### Step 3 · 视觉案例对照绑定（Visual Few-Shot）
1. 汇总已入选卡片的 `visual_cases` 字段；
2. 优先挑选**正反对比类案例**（同形态成功 vs 失败），上限 **1–2 组原图 PNG + 同名 `.md` 标注**；
3. 严禁一次塞入超过 3 张原书对照图，防止挤占实时多尺度行情图的视觉注意力。

### Step 4 · 上下文总预算门禁
- 最终组装的知识包必须满足：**常驻宪法（1 份）+ 原子卡片（4–6 张，严格上限 7 张）+ 视觉对照图（≤ 2 组）**；
- 若命中卡片超过上限，按相关度降序截断，但**截断时严禁删掉强制配对的反向陷阱卡**；
- 输出完整的 `selected_card_ids` 与对应 `source_pages` 列表，移交看图分析规程执行。
