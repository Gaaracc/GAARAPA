# F04 功能详细设计书：Al Brooks 无损知识库路由与防偏见正反配对装包

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `DD-F04` |
| **功能编号 / 名称** | `F04` · `PA_KNOWLEDGE_ROUTER`（Al Brooks 无损知识库路由与防偏见正反配对装包） |
| **对应业务流程** | [01_BUSINESS_FLOW_DESIGN.md · BF-04](../01_BUSINESS_FLOW_DESIGN.md#4-功能-f04-业务流程al-brooks-无损知识库路由与防偏见正反配对装包bf-04) |
| **上游参考文档** | [00_README_SPEC_INDEX.md](../00_README_SPEC_INDEX.md)、[pa-knowledge-router SKILL](../../../.agents/skills/pa-knowledge-router/SKILL.md)、[manifest.yaml](../../../knowledge/manifest.yaml) |
| **目标实现源码** | `src/knowledge/models.py`、`src/knowledge/router.py` |
| **数据源资产** | `FS-04`：`knowledge/manifest.yaml`、`knowledge/cards/CARD-*.md`（112 张）、`knowledge/cases/CASE-*.{png,md}`（210 组）、`rules/al_brooks_core.md` |
| **最终更新日期** | 2026-11-23 |

---

## 1. 功能边界与架构红线

### 1.1 职责范围内（In-Scope）
1. 0-Token 纯确定性解析 `knowledge/manifest.yaml` 元数据索引，根据上游传入的场景指纹 `ContextFingerprint`，在毫秒级内从 112 张原子知识卡与 210 组原书高清图例中召回最相关的知识子集。
2. 完整支持三种作业模式的严格隔离路由：`STAGE1_HTF`（大周期扫描）、`STAGE2_1H_DRILLDOWN`（`1H` 精细入场下钻）、`POST_ENTRY_WATCH`（已入场结构失效监控）。
3. **强制执行防确认偏见红线（Anti-Confirmation Bias）**：凡知识包内包含任意机会类卡片（`ENTRY_PLAYBOOK`），必须自动强制配对至少 `1 ~ 2` 张反向陷阱或甄别卡片（`TRAP_WARNING` / `DISCRIMINATOR`），并在预算裁切时保护配对陷阱卡绝不被删。
4. 挑选至多 `1 ~ 2` 组最匹配的原书正反视觉对照图，输出结构化 `KnowledgeBundle` 与完整 `card_id / source_pages` 溯源清单。

### 1.2 绝对禁止事项（Out-of-Scope / 红线）
1. **严禁全量塞入 112 张卡片**：必须严守「1 份常驻宪法 + 4~6 张卡片（硬上限 7 张）+ ≤2 组对照图（硬上限 3 张 PNG）」预算红线，防止上下文注意力稀释。
2. **严禁输出零陷阱卡的偏见包**：当包含 `ENTRY_PLAYBOOK` 时，任何情况下都不允许 `trap_count == 0`。
3. **零随机性与零 Token 消耗**：相同输入指纹必须产出 100% 确定一致的卡片排序与包内容，严禁调用任何 LLM 做检索。

---

## 2. 接口与数据结构契约

### 2.1 输入契约：`ContextFingerprint`

| 字段名 | 类型 | 必填 | 取值约束 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `operating_mode` | `Literal` | 是 | `STAGE1_HTF \| STAGE2_1H_DRILLDOWN \| POST_ENTRY_WATCH` | 决定可检索卡片范围与双类必选约束 |
| `market_cycle` | `MarketCycle` | 是 | 7 类标准周期枚举 | 当前主分析周期分类 |
| `htf_market_cycle` | `MarketCycle \| None` | 否 | `STAGE2` 时必填 | 继承的 `1D` 大周期分类 |
| `candidate_patterns` | `list[str]` | 是 | Layer-1 检出形态枚举列表 | 例：`["DOUBLE_BOTTOM", "WEDGE_BOTTOM"]` |
| `active_flags` | `list[str]` | 是 | Layer-1 特征标志列表 | 例：`["NEAR_50PCT_PB", "MAG_20", "CLIMAX_EXHAUSTION_RISK"]` |
| `position_context` | `PositionRouteContext \| None` | 条件必填 | `POST_ENTRY_WATCH` 模式必填 | 含 `direction(LONG\|SHORT)`, `origin_card_ids`, `triggered_inv_rules` |

### 2.2 输出契约：`KnowledgeBundle`

| 字段名 | 类型 | 必填 | 取值约束 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `bundle_id` | `str` | 是 | 基于选中 `card_ids + case_ids` 的短 SHA256 | 用于重放对比与缓存键 |
| `operating_mode` | `Literal` | 是 | 同输入 | 路由模式 |
| `constitution_text` | `str` | 是 | 读取 `rules/al_brooks_core.md`（或 `knowledge/core_constitution.md`） | 常驻总纲全文 |
| `selected_cards` | `list[LoadedCard]` | 是 | 长度 `1 ~ 7`（常规 `4 ~ 6`） | 含 `card_id, role, title, source_pages, match_score, match_reasons, is_protected_trap, full_markdown` |
| `visual_cases` | `list[LoadedVisualCase]` | 是 | 长度 `0 ~ 2` 组（PNG 总数 `<= 3`） | 含 `case_id, png_path, caption_markdown, polarity(POSITIVE\|NEGATIVE\|CONTRAST)` |
| `source_pages_index` | `dict[str, str]` | 是 | `{card_id: "p.94-95"}` | 供 `F05`/`F07`/`F08` 页码溯源校验 |
| `routing_audit` | `dict` | 是 | 含候选总数、得分分布、截断日志、陷阱配对来源 | 写入 `TBL-08` Trace |

---

## 3. 知识库索引字段契约（`FS-04`: `knowledge/manifest.yaml`）

路由器读取每张卡片在 `manifest.yaml` 中已通过 `audit_knowledge_base.py` 审计的元数据字段：

| 元数据键 | 类型 | 路由用途 |
| :--- | :--- | :--- |
| `card_id` | `str` | 唯一主键（如 `CARD-22-07`） |
| `role` | `Literal` | `ENTRY_PLAYBOOK` / `DISCRIMINATOR` / `TRAP_WARNING`（注：涉及持仓失效细则通过 `applicable_stages` 含 `POST_ENTRY_WATCH` 或标签 `INVALIDATION` 标识） |
| `applicable_stages` | `list[str]` | 适用模式：`STAGE1_HTF`、`STAGE2_1H_DRILLDOWN`、`POST_ENTRY_WATCH` |
| `trigger_cycles` | `list[str]` | 匹配的 Al Brooks 市场周期列表 |
| `trigger_patterns` | `list[str]` | 匹配的几何候选形态与关键词标签 |
| `trigger_flags` | `list[str]` | 匹配的量化特征标志（如 `ENDLESS_PULLBACK`, `MAG_20`, `NEAR_50PCT_PB`） |
| `pair_with_traps` | `list[str]` | 强制配对的反证/陷阱/甄别卡片 ID 列表 |
| `visual_cases` | `list[str]` | 关联的原书视觉案例 ID 列表（如 `["CASE-22-09", "CASE-22-10"]`） |
| `source_pages` | `str` | 原《Price Action 笔记.pdf》精确页码区间 |
| `file` | `str` | 相对路径 `knowledge/cards/CARD-xx-yy.md` |

---

## 4. 详细处理逻辑规格（`F04-P01` ～ `F04-P07`）

### `F04-P01` 输入验证与索引热加载
1. 校验 `ContextFingerprint` 合法性；若 `operating_mode == "POST_ENTRY_WATCH"` 且 `position_context is None`，立即抛出 `ERR-F04-001`。
2. 缓存 `manifest.yaml` 解析对象（仅用标准库/安全解析器，兼容无 PyYAML 环境或项目标准加载器），每次调用仅比对文件 `mtime_ns`，仅在文件更新时重载并验证 112 张卡片路径完整。

### `F04-P02` 三模式硬过滤矩阵

| `operating_mode` | 准入过滤规则 | 额外强制配比约束 |
| :--- | :--- | :--- |
| **`STAGE1_HTF`** | 仅保留 `applicable_stages` 含 `STAGE1_HTF` 的卡片；屏蔽纯盘中开盘微观短线卡 | 优先大周期结构、缺口、通道成熟度与大反转卡 |
| **`STAGE2_1H_DRILLDOWN`** | 保留 `applicable_stages` 含 `STAGE2_1H_DRILLDOWN` 的卡片 | 必须同时至少入选 `1` 张大周期锚点衔接类卡（通道沿/50%PB/开盘对齐）+ `1` 张微观扳机类卡（信号 K / FT / `H2/L2` 计数） |
| **`POST_ENTRY_WATCH`** | **仅保留** `applicable_stages` 含 `POST_ENTRY_WATCH` 或含 `INVALIDATION` 标签的卡片，彻底屏蔽无关纯开仓教学卡 | 按 `position_context.direction` 过滤同向持仓失效规则与洗盘甄别卡 |

### `F04-P03` 0-Token 确定性加权打分算法
对通过 `F04-P02` 的每张候选卡 $c$，按精确公式计算相关分 $S(c)$：

$$S(c) = 3 \times |P_{\text{in}} \cap P_c| + 2 \times |F_{\text{in}} \cap F_c| + 2 \times \mathbb{I}(M_{\text{in}} \in C_c) + 1 \times \mathbb{I}(M_{\text{htf}} \in C_c) + 5 \times B_{\text{watch}}(c)$$

其中：
- $P_{\text{in}}, P_c$ 为输入与卡片的形态集合；
- $F_{\text{in}}, F_c$ 为输入与卡片的特征标志集合；
- $M_{\text{in}}, M_{\text{htf}}$ 为当前与高周期市场周期；
- $B_{\text{watch}}(c)$ 仅在 `POST_ENTRY_WATCH` 模式下生效：若卡片直接被 `origin_card_ids` 关联或精准匹配已触发的 `INV-*` 规则则为 `1`，否则为 `0`。

**稳定排序键**（彻底消除同分随机性）：
`sort_key(c) = (-S(c), role_order[c.role], c.card_id)`，其中非监控模式下 `ENTRY_PLAYBOOK=0, DISCRIMINATOR=1, TRAP_WARNING=2`；监控模式下 `TRAP_WARNING=0, DISCRIMINATOR=1, ENTRY_PLAYBOOK=2`。

**全员 0 分兜底**：若候选池最高分为 `0`，自动按 `market_cycle` 查静态周期默认映射表（如 `TRADING_RANGE` 默认加载 `CARD-19-02` + `CARD-47-01` + `CARD-47-03` 陷阱卡）装包，并记 `routing_audit["fallback_used"] = True`。

### `F04-P04` 强制正反配对算法（防确认偏见硬红线）
1. 统计当前初选 Top 6 列表中 `entry_cards = [c for c in top if c.role == "ENTRY_PLAYBOOK"]` 与 `anti_cards = [c for c in top if c.role in ("TRAP_WARNING", "DISCRIMINATOR")]`。
2. 仅当 `len(entry_cards) >= 1` 时执行配对校验：
   - **目标配对数**：`required_anti = 1 if len(entry_cards) <= 2 else 2`；
   - 若 `len(anti_cards) < required_anti`：
     - **第一优先级**：按得分降序遍历 `entry_cards`，提取其 `pair_with_traps` 列表，优先补入尚未入选且得分最高的关联陷阱/甄别卡；
     - **第二优先级（兜底）**：若 `pair_with_traps` 仍不足，按 `market_cycle` 从静态兜底反证表补齐（例：`TIGHT_BULL_CHANNEL` → 窄通道禁逆势陷阱卡；`TRADING_RANGE` → 区间突破 80% 失败 & 2nd Leg Trap 卡；`SPIKE_*` → 末期高潮与竭尽缺口陷阱卡）；
   - 将前 `required_anti` 张反证卡显式标记 **`is_protected_trap = True`**。
3. **最终断言**：`assert (len(entry_cards) == 0) or (len(anti_cards) >= 1)`；断言失败抛出 `ERR-F04-004` 拒绝交付！

### `F04-P05` 视觉对照图挑选规则（Visual Few-Shot）
1. 从已入选卡片汇总去重后的 `visual_cases` 列表。
2. 对每个候选视觉案例读取同名 `.md` 头部元信息并按优先级排序：
   - **优先级 1**：同形态正反对比案例（`polarity == CONTRAST`，单张或成对展示成功 vs 失败差异）；
   - **优先级 2**：至少包含 `1` 张来自受保护陷阱卡的反例图 + `1` 张来自最高分机会卡的正例图；
   - **优先级 3**：其余按所属卡片得分降序。
3. 硬数量裁剪：最终选取 `<= 2` 组案例，且对应 PNG 文件总数严格 `<= 3` 张（每张验证物理存在且未损坏）。

### `F04-P06` 上下文预算硬裁切门禁
1. 定义硬上限：`MAX_CARDS = 6`（仅当 `STAGE2` 双类补齐 + 双受保护陷阱卡导致溢出时可弹性放宽至 `HARD_CAP = 7`），`MAX_VISUAL_PNGS = 3`。
2. 若当前卡片数超过上限：
   - 将卡片分为 `protected`（含 `is_protected_trap == True` 及 `STAGE2` 唯二双类必选卡）与 `trimmable`；
   - **严禁删除 `protected` 集合中的任何卡片**；仅从 `trimmable` 末尾（最低分）依次截断直至总数 `<= MAX_CARDS`（或 `HARD_CAP`）。
3. 估算总文本字符数（不含图片）：若超出 `48,000 chars`（约 `12k tokens`），记录 `WARN` 日志并优先压缩非保护卡片的扩展附录段（保留全部 6 个核心规范段）。

### `F04-P07` 知识包组装与 Trace 溯源落盘
- 逐张读取入选卡片完整 Markdown 原文与视觉案例 `.md` 图注；
- 生成 `source_pages_index = {c.card_id: c.source_pages for c in selected_cards}`；
- 若关联 `run_id`，更新 `TBL-08.selected_card_ids_json` 与 `FS-03` 中的知识包摘要路径，返回 `KnowledgeBundle`。

---

## 5. 错误处理与错误码总表

| 错误码 | 触发场景 | 日志级别 | 自动恢复 / 降级动作 | 是否推送告警 | 数据一致性保障 |
| :--- | :--- | :---: | :--- | :---: | :--- |
| `ERR-F04-001` | 输入指纹缺失必填字段（如监控模式缺 `position_context`） | `ERROR` | 拒绝路由，向调用方抛 `ValueError` | 否 | 零副作用 |
| `ERR-F04-002` | `knowledge/manifest.yaml` 语法损坏或无法读取 | `CRITICAL` | 若内存已有上一次合法缓存则降级继续服务并告警；冷启动失败直接阻断 | 是（P4 红警） | 防止无规则盲跑 |
| `ERR-F04-003` | 某张已入选卡片 `.md` 文件在磁盘丢失 | `ERROR` | 剔除丢失卡并重新执行配平与正反断言；若导致无卡可用中止本次推理 | 是（P4 告警） | 保持索引与实体同步 |
| `ERR-F04-004` | 存在机会卡但经 `pair_with_traps` 与周期兜底均找不到可用陷阱卡 | `CRITICAL` | **严格拒绝输出偏见知识包**，阻断进入 `F05` | 是（P4 红警） | 死守防确认偏见红线 |
| `ERR-F04-005` | 关联的视觉对照图 PNG 或 `.md` 图注缺失 | `WARNING` | 自动跳过该缺失案例顺延下一个候选，不影响文本卡片装包 | 否（写入审计） | 下游不触发 FileNotFound |

---

## 6. 非功能指标与性能 SLA
- **路由延迟 SLA**：从接收指纹到返回完整 `KnowledgeBundle`（含文件读取）总耗时 `<= 25 ms`（0-Token、零网络 IO）。
- **确定性保障**：任意连续执行 1,000 次相同指纹路由，产出 `bundle_id` 100% 字节级一致。

---

## 7. 单元测试与集成测试观点矩阵

| 用例ID | 分类 | 测试场景描述 | 预期结果 |
| :---: | :---: | :--- | :--- |
| `TC-F04-N01` | 正常系 | 输入 `STAGE1_HTF` + `BROAD_BEAR_CHANNEL` + `["DOUBLE_TOP"]` + `["NEAR_50PCT_PB"]` | 召回 4–6 张相关卡片，必含至少 1 张 `TRAP_WARNING`/`DISCRIMINATOR`，对照图 `<= 2` 组 |
| `TC-F04-N02` | 正常系 | 输入 `POST_ENTRY_WATCH` + 多头持仓 + 触发 `INV-LONG-002` | 仅召回失效与洗盘甄别卡，0 张无关纯开仓卡混入 |
| `TC-F04-N03` | 正常系 | 同一指纹连跑 10 次并比对 `bundle_id` 与卡片顺序 | 10 次结果完全一致 |
| `TC-F04-A01` | 异常系 | 构造某机会卡 `pair_with_traps=[]` 且初选 Top 6 全为 `ENTRY_PLAYBOOK` | 触发 `F04-P04` 周期兜底自动强制补入陷阱卡，并标 `is_protected_trap=True` |
| `TC-F04-A02` | 异常系 | `POST_ENTRY_WATCH` 模式下传入 `position_context=None` | 立即抛出 `ERR-F04-001` |
| `TC-F04-B01` | 边界值 | 12 张高分机会卡 + 2 张受保护陷阱卡进入预算裁切 | 裁切后卡片数 `<= 7`，且 2 张受保护陷阱卡 100% 完整保留，仅截断末尾低分机会卡 |
| `TC-F04-B02` | 边界值 | 候选卡片关联 8 张原书 PNG 图例 | 视觉裁剪严格控制在 `<= 2` 组且 PNG 总数 `<= 3` 张，优先保留正反对比图 |
