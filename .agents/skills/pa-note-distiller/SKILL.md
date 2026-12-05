---
name: pa-note-distiller
description: >-
  Strict operational SOP for reading, distilling, and archiving the user's Price Action source materials (PDF notes, chart screenshots, Pine scripts, review logs) into lossless atomic knowledge cards under knowledge/cards/, extracted visual case studies under knowledge/cases/, and routing metadata in knowledge/manifest.yaml.
  Use whenever ingesting, re-reading, auditing, or updating any Price Action study notes so that zero granularity is lost.
---

# 笔记无损研读与原子建卡规程（`pa-note-distiller`）

本 Skill 仅规定**读取与沉淀交易笔记时必须严格遵守的操作规则、颗粒度红线、存储格式与验收标准**。  
**铁律：本 Skill 不存放任何交易知识点；所有沉淀出的交易知识必须写入项目根目录的 `knowledge/` 数据仓。**

---

## 一、五条不可违背的研读红线

1. **严禁降颗粒度（No Summarization Loss）**：
   - 绝对禁止把原文多页内容压缩成一段概括或泛泛而谈的“读后感”；
   - 原文中的**每一条细分条件、量化概率、触发前提、例外条款、多空对手盘心理、实盘案例（含标的/日期/具体 K 线编号）以及作者错单复盘**，必须 100% 无损保留到对应原子卡片中。
2. **强制逐章推进与人工抽检（One-Chapter Batch Gate）**：
   - 严禁一次性吞完多章或跨章合并；
   - **单批严格只研读 1 个章节（One Chapter Only）**；每完成 1 个章节，立即列出本章产出的所有原子卡片清单、视觉案例清单与覆盖页码范围，提交用户抽检颗粒度；未获用户认可，严禁进入下一个章节。
3. **图文并读，拒绝只看 OCR 文字**：
   - 阅读带配图的笔记时，必须逐张核对原图中的画线、箭头、高亮区域与 K 线编号，确保卡片正文忠实还原图中标注逻辑；
   - 若发现原文偶发笔误（如方向词/缩写笔误），允许在卡片中温和纠偏，但必须附 `[原文勘误说明]` 标注原页码，绝不擅自静默篡改原意。
4. **理解度诚实标尺（Anti-Inflation Rule）**：
   - 每次分批研读后更新 `docs/study_journal/README.md` 中的理解度百分比；
   - 必须明确拆分「已完成精研页数占比」「实盘参数校准预留」「全新无标注盲图考核预留」；**未经用户出题的全新实盘盲图考核通过，理解度严禁自评超过 90%**。
5. **可编译项单独登记（Guide + Check 分流）**：
   - 研读时凡遇到**可精确量化为 Python 数学公式或硬风控拦截红线**的细则，除写入文字卡片外，必须同步追加到 `knowledge/code_compilation_backlog.md`，明确标注目标归属层（`Layer-1 几何特征` / `Layer-3 硬校验` / `持仓失效监测`）。

---

## 二、标准执行步骤（SOP）

### Step 1 · 锁定本章页码并拆分原子专题
1. 严格锁定**单个章节**的完整图文内容（绝不跨章合并）。
2. 按**「单一细分情景 / 单一决策问题」**切分为若干张独立原子卡片（通常每 1–3 页拆出 1 张卡片，复杂实盘全景复盘单独成卡）。
3. 为每张卡片分配唯一编号：`CARD-<原笔记章号>-<两位序号>`，文件存放在 `knowledge/cards/CARD-<章号>-<序号>_<英文短名>.md`。

### Step 2 · 按强制模板写入原子卡片
严格参照模板 [resources/card_template.md](./resources/card_template.md) 撰写每张卡片，**缺任一模块视为不合格**：
- **YAML Frontmatter（供路由器 0-Token 检索）**：必须完整填写 `card_id`、`chapter`、`title`、`source_pages`、`role`、`trigger_cycles`、`trigger_patterns`、`trigger_flags`、`pair_with_traps`、`visual_cases`、`code_checkable`。
- **正文 6 大必备区块**：
  1. 适用背景与触发前提；
  2. 无损核心细则与量化概率（逐条保留原笔记页码 `[p.XX]`）；
  3. 多空对手盘心理与订单流逻辑；
  4. 例外情形、边界条件与失效红线；
  5. 原笔记实盘案例逐 K 拆解（含标的、日期、K 线编号、作者复盘反思）；
  6. 实盘看图逐条核对清单（可执行 Checklist，供看图阶段打勾）。

### Step 3 · 沉淀视觉对照案例（Visual Casebook）
1. 从本批页面中筛选具有高辨识价值的实盘图例（特别是**「同形态成功 vs 失败」正反对照图**、经典全天演变图、作者止损复盘图）。
2. 将筛选出的原图以脚本无损提取保存至 `knowledge/cases/CASE-p<页码>-<短名>.png`，并配一张同名 `.md` 标注文件（记录图像中的画线含义、关键 K 线编号与判别要点）。
3. 在对应原子卡片的 `visual_cases` 字段中双向绑定该案例 ID。

### Step 4 · 同步更新路由总索引（`knowledge/manifest.yaml`）
每写入或修改一批卡片后，立即将每张卡片的 YAML 元数据同步注册到 `knowledge/manifest.yaml`，确保路由索引与文件 100% 一致，无孤儿文件。

---

## 三、本批交付前强制自检清单（Validation Gate）

在向用户汇报本批完成前，必须逐项核对以下 6 项，全部通过才可交付：
- [ ] 本批目标页码区间内的**每一页**是否均已映射到至少一张卡片的 `source_pages`（零漏页）？
- [ ] 是否存在把 3 页以上不同场景塞进同一段泛泛概括的“降颗粒度”行为？（如有，立即拆分重写）
- [ ] 每张卡片的 `role` 枚举值是否规范（仅限 `ENTRY_PLAYBOOK` / `TRAP_WARNING` / `DISCRIMINATOR` / `INVALIDATION` / `PSYCHOLOGY`）？
- [ ] 每张 `ENTRY_PLAYBOOK` 卡片的 `pair_with_traps` 字段是否至少预埋或关联了 1 张反向陷阱卡 ID？
- [ ] 原笔记中带日期/标的/K 线编号的实盘图例与作者复盘是否均已保留？
- [ ] `knowledge/manifest.yaml` 与 `knowledge/code_compilation_backlog.md` 是否已同步更新？
