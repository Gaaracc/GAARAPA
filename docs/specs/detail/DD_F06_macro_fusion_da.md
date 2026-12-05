# F06 功能详细设计书：节点 C 宏观共振融合、`SPY/QQQ` 顺逆风裁定与魔鬼代言人复核

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `DD-F06` |
| **功能编号 / 名称** | `F06` · `MACRO_FUSION_DA`（节点 C 宏观共振融合、`SPY/QQQ` 顺逆风裁定与魔鬼代言人复核） |
| **对应业务流程** | [01_BUSINESS_FLOW_DESIGN.md · BF-06](../01_BUSINESS_FLOW_DESIGN.md#6-功能-f06-业务流程节点-c-宏观共振融合spyqqq-顺逆风裁定与魔鬼代言人复核bf-06) |
| **上游参考文档** | [00_README_SPEC_INDEX.md](../00_README_SPEC_INDEX.md)、[04_dd_agent_loop_and_graph.md](../../design/04_dd_agent_loop_and_graph.md)、[05_us_equity_mtf_and_invalidation.md](../../../rules/05_us_equity_mtf_and_invalidation.md) |
| **目标实现源码** | `src/agents/macro_reviewer.py`、`src/agents/fusion_gate.py` |
| **依赖数据表** | 只读 `TBL-03`~`05`, `TBL-08`, `TBL-10`；写入 `TBL-08`(更新), `TBL-09`, `TBL-14` |
| **最终更新日期** | 2026-11-23 |

---

## 1. 功能边界与架构红线

### 1.1 职责范围内（In-Scope）
1. **写审分离与防篡改验签**：开启完全独立于节点 B 的全新上下文，核验 `EV-007` 携带的 `FrozenPurePASetup` SHA256 哈希，只读引用纯 PA 结论，绝不篡改已通过硬校验的任何技术参考价位。
2. **前置确定性硬风控门禁**：
   - `VAL-009` 重大宏观数据静音窗硬拦截（公布前 `30m` ~ 后 `15m` 直接零成本输出 `VETO` 影子单）；
   - `STK-NEV-003` 美股大盘 `SPY / QQQ` 对称逆风降级（大盘强单边空头时个股做多上限降级为 `0.5x/WAIT`，强单边多头时个股做空对称降级）。
3. **宏观共振融合与强制魔鬼代言人（Devil's Advocate）**：结合 `F01` 实时美股 `MacroStateBoard` 与 `SPY/QQQ/VIX`，强制输出至少 `2` 条具体、非空泛的反面风险理由，按四级裁定矩阵输出最终建议等级与仓位参考系数。
4. **信号去重防刷屏与 `VETO` 影子单追踪**：对与现有活跃持仓/未过期建议入场区高度重叠（`> 70%`）的信号抑制重复推送；将全部裁定结果（含被宏观 `VETO` 否决的纯 PA 影子单）持久化至 `TBL-09`，为 `F09` 验证电报宏观频道真实 Alpha 提供客观基线。

### 1.2 绝对禁止事项（Out-of-Scope / 红线）
1. **严禁修改冻结技术价位**：节点 C 不允许输出或覆盖 `entry_zone`、`initial_invalidation_level`、`magnet_target_1` 等纯 PA 字段；只能输出宏观裁定等级 `verdict` 与仓位建议系数。
2. **严禁跳过魔鬼代言人反证**：任何获批建议（`APPROVE_FULL` / `APPROVE_REDUCED`）若反证条数 `< 2` 条，后置代码守卫必须强制拦回或降级。
3. **严禁丢弃 `VETO` 影子单**：被宏观否决的纯 PA 机会必须落库 `TBL-09 (is_shadow=1)` 以便事后用 MFE/MAE 检验宏观否决质量。

---

## 2. 接口与数据结构契约

### 2.1 节点 C 输出结构契约（`MacroReviewOutput`）

| 字段名 | 类型 | 必填 | 取值约束 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `macro_alignment` | `Literal` | 是 | `ALIGNED \| NEUTRAL \| CONFLICT_MINOR \| CONFLICT_MAJOR` | 宏观面及大盘与该纯 PA 方向的共振度 |
| `verdict` | `Literal` | 是 | `APPROVE_FULL \| APPROVE_REDUCED \| WAIT \| VETO` | 四级宏观融合裁定结果 |
| `suggested_size_factor` | `float` | 是 | 枚举值：`1.0 \| 0.5 \| 0.0` | 供用户参考的仓位系数（`APPROVE_FULL=1.0`, `APPROVE_REDUCED=0.5`, 其余 `0.0`） |
| `macro_rationale_zh` | `str` | 是 | `10 ~ 220` 字符 | 结合 `MacroStateBoard`、`SPY/QQQ/VIX` 与行业催化的客观研判 |
| `cited_macro_event_ids` | `list[int]` | 是 | 均须存在于当前活跃 `TBL-03` 中（无则空列表） | 宏观依据溯源 |
| `devils_advocate_reasons` | `list[str]` | 是 | **长度 `>= 2` 且 `<= 4`，每条 `>= 12` 字符** | 融合纯 PA 反证与宏观/事件/大盘风险的具体挑刺理由 |
| `veto_reason_code` | `str \| None` | 条件必填 | `VETO` 时必填：`RISK_WINDOW \| MACRO_HARD_CONFLICT \| BENCHMARK_EXTREME` | 否决归因码 |

---

## 3. 数据库物理表定义与 CRUD 边界

### 3.1 `TBL-09`: `pa_recommendations`（开仓建议与 VETO 影子单台账）

| 物理列名 | 逻辑名 | SQLite 类型 | NOT NULL | 键约束 | 默认值 | 取值域/说明 |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- |
| `rec_id` | 建议单主键 | `INTEGER` | 是 | `PK AUTOINCREMENT` | — | 对外卡片编号（如 `#18`） |
| `run_id` | 关联分析 ID | `TEXT` | 是 | `UK, FK -> analysis_runs.run_id` | — | 1:1 关联全链路 Trace |
| `symbol` | 美股代码 | `TEXT` | 是 | `IDX_REC_SYM_TIME` | — | 如 `NVDA` |
| `direction` | 建议方向 | `TEXT` | 是 | — | — | `LONG \| SHORT` |
| `execution_timeframe` | 执行周期 | `TEXT` | 是 | — | — | `1D \| 1H` |
| `setup_name` | 形态名称 | `TEXT` | 是 | — | — | 来自冻结纯 PA |
| `entry_zone_low` | 入场区下沿 | `REAL` | 是 | — | — | 不可变快照 |
| `entry_zone_high` | 入场区上沿 | `REAL` | 是 | — | — | 不可变快照 |
| `entry_ref_price` | 入场参考中价 | `REAL` | 是 | — | — | `(low + high) / 2`，作为 MFE/MAE 基准价 |
| `initial_invalidation_level` | 初始结构失效位 | `REAL` | 是 | — | — | 用户自设止损参考与 `F08` 监控初始红线 |
| `magnet_target_1` | 第一磁体参考位 | `REAL` | 是 | — | — | 盈亏空间测算参考 |
| `computed_net_rr` | 实算净盈亏比 | `REAL` | 是 | — | — | Layer-3 验算值 |
| `verdict` | 最终裁定 | `TEXT` | 是 | `IDX_REC_VERDICT` | — | `APPROVE_FULL \| APPROVE_REDUCED \| WAIT \| VETO` |
| `suggested_size_factor` | 建议仓位系数 | `REAL` | 是 | — | `0.0` | `1.0 \| 0.5 \| 0.0` |
| `macro_alignment` | 宏观共振度 | `TEXT` | 是 | — | — | `ALIGNED \| NEUTRAL \| CONFLICT_MINOR \| CONFLICT_MAJOR` |
| `is_shadow` | 是否影子单 | `INTEGER` | 是 | — | `0` | `1`=被宏观 `VETO` 否决但保留 MFE/MAE 追踪 |
| `cited_cards_json` | 引用原子卡与页码 | `TEXT` | 是 | — | `'[]'` | `[{"card_id":"CARD-22-07","pages":"p.94-95"}]` |
| `da_reasons_json` | 魔鬼代言人反证 | `TEXT` | 是 | — | `'[]'` | JSON 数组（`>= 2` 条） |
| `user_feedback` | 用户反馈状态 | `TEXT` | 是 | — | `'UNRESPONDED'` | `UNRESPONDED \| ENTERED \| SKIPPED \| FALSE_SIGNAL`（严格区分未回应与明确跳过） |
| `user_feedback_note` | 用户备注 | `TEXT` | 否 | — | `NULL` | 误判原因等 |
| `inferred_fill_status` | 行情反推触区状态 | `TEXT` | 是 | — | `'PENDING'` | `PENDING \| INFERRED_FILLED \| INFERRED_MISSED_RUNAWAY \| INFERRED_FRONT_INVALIDATED \| INFERRED_EXPIRED`（`F09` 维护） |
| `inferred_fill_time_utc` | 行情反推触发时刻 | `TIMESTAMPTZ` | 否 | — | `NULL` | 首次触达入场区的 `1H` K 线闭合时刻 |
| `inferred_fill_price` | 行情反推入场基准价 | `DOUBLE PRECISION` | 否 | — | `NULL` | 供客观轨道 MFE/MAE 使用 |
| `missed_click_reminded` | 是否已发 2h 漏点提醒 | `BOOLEAN` | 是 | — | `FALSE` | 每单至多提醒 1 次防打扰 |
| `tg_message_id` | Telegram 消息 ID | `BIGINT` | 否 | — | `NULL` | 推送成功后由 `F07` 回填 |
| `created_at_utc` | 创建时间 | `TIMESTAMPTZ` | 是 | `IDX_REC_SYM_TIME` | `NOW()` | UTC 时间戳 |

**索引**：`INDEX idx_rec_sym_time ON pa_recommendations(symbol, created_at_utc DESC)`、`INDEX idx_rec_verdict ON pa_recommendations(verdict, is_shadow)`。

---

## 4. 详细处理逻辑规格（`F06-P01` ～ `F06-P09`）

### `F06-P01` 防篡改校验和验证
- 对 `EV-007` 中的不可变技术字段按与 `F05` 完全一致的 `json.dumps(..., sort_keys=True, separators=(",",":"))` 规范串重算 `SHA256`。
- 若不等于 `ev.frozen_pa_sha256`：立即抛 `ERR-F06-001 (CRITICAL)` 中止并推送 P4 告警。

### `F06-P02` 组装美股宏观融合快照
1. 读取 `TBL-04` 中 `board_scope = 'us_equity'` 最新一条快照；若 `now_utc - updated_at_utc > 6 hours`，置标志 `macro_board_stale = True`（不中止流程，但作为风险提示注入节点 C 并展示在卡片上）。
2. 读取 `TBL-03` 中 `is_expired = 0` 且满足 `("us_equity" in asset_classes OR symbol in symbols OR sector in sectors)` 的 Top 8 高权重事件。
3. 读取 `TBL-05` 中 `end_utc >= now_utc` 且 `start_utc <= now_utc + 4 hours` 的全部美股高危风险窗。
4. 读取 `SPY`、`QQQ` 当日 `1D` 周期与 `^VIX` 最新收盘价及 20 日均线状态。

### `F06-P03` `VAL-009` 重大宏观静音窗确定性硬拦截（0-Token）
- 遍历 `TBL-05` 活跃窗口：若存在任意一条满足 `start_utc <= now_utc <= end_utc` 且 `severity in ("HIGH", "EXTREME")`：
  - **直接 0-Token 截断，无需调用节点 C LLM**；
  - 构造最终裁定：`verdict = "VETO"`, `suggested_size_factor = 0.0`, `macro_alignment = "CONFLICT_MAJOR"`, `veto_reason_code = "RISK_WINDOW"`，反证自动填入静音窗事件名与起止时间；
  - 直接跳至 `F06-P09` 作为 `is_shadow = 1` 影子单落库。

### `F06-P04` `STK-NEV-003` 美股大盘 `SPY / QQQ` 对称逆风确定性判定

| 标的类别 | `SPY` 或 `QQQ` 日线周期 | 个股纯 PA 方向 | 确定性标志 `market_headwind_flag` | 允许最高 `verdict` 上限 |
| :--- | :--- | :---: | :---: | :---: |
| 个股 / 行业 ETF | `SPIKE_BEAR` 或 `TIGHT_BEAR_CHANNEL`（任一命中） | `LONG` | `COUNTER_MARKET_HARD` | **`APPROVE_REDUCED (0.5x)` 或 `WAIT`** |
| 个股 / 行业 ETF | `SPIKE_BULL` 或 `TIGHT_BULL_CHANNEL`（任一命中） | `SHORT` | `COUNTER_MARKET_HARD` | **`APPROVE_REDUCED (0.5x)` 或 `WAIT`** |
| 个股 / 行业 ETF | `BROAD_BEAR_CHANNEL` | `LONG` | `COUNTER_MARKET_SOFT` | `APPROVE_FULL`（须写入反证） |
| 个股 / 行业 ETF | `BROAD_BULL_CHANNEL` | `SHORT` | `COUNTER_MARKET_SOFT` | `APPROVE_FULL`（须写入反证） |
| `SPY` 或 `QQQ` 自身 | 任意 | 任意 | `SELF_BENCHMARK_EXEMPT` | `APPROVE_FULL` |
| 其他顺势或震荡 | 任意 | 顺势 / 震荡 | `ALIGNED_OR_NEUTRAL` | `APPROVE_FULL` |

### `F06-P05` & `F06-P06` 节点 C 独立上下文推理与四级裁定矩阵
- 开启全新空白会话上下文（与节点 B 物理隔离；使用外部 API 时推荐配不同厂商模型如 Claude Sonnet 降低同源盲区；默认使用 Antigravity 原生订阅）。
- 所有来自 `TBL-03`/`TBL-04` 的文本均包裹 `<untrusted_macro_board>...</untrusted_macro_board>` XML 沙箱。
- 四级裁定标准矩阵（写入 Prompt 并在 `F06-P07` 代码二次验算）：

| 宏观共振度 | 距未来风险窗 | `STK-NEV-003` 硬逆风 | 裁定 `verdict` | 建议仓位系数 | 下游动作 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| `ALIGNED`（顺风） | `> 60m` | 否 | `APPROVE_FULL` | `1.0` | 发 P1 图文建议卡片 |
| `NEUTRAL`（中性） | `> 60m` | 否 | `APPROVE_FULL` | `1.0` | 发 P1 图文建议卡片 |
| `CONFLICT_MINOR` 或 `COUNTER_MARKET_HARD` | `> 30m` | 是/否 | `APPROVE_REDUCED` | `0.5` | 发 P1 醒目标红逆风卡片 |
| 任意（非硬冲突） | `30m ~ 60m` 临近中/高危数据 | 任意 | `WAIT` | `0.0` | 仅发轻量观察提示，不标常规满仓建议 |
| `CONFLICT_MAJOR`（4–5 级重磅反向催化） | 任意 | 任意 | `VETO` | `0.0` | 拦截不推，落盘 `is_shadow=1` 影子单 |

### `F06-P07` 后置确定性代码守卫（防止大模型放水）
1. **魔鬼代言人条数与质量检查**：
   - 去重合并节点 C 反证与节点 B 技术反证，过滤长度 `< 12` 字符的敷衍句；
   - 若有效反证数 `< 2`：允许补齐重试 `1` 次；仍不足 `2` 条则代码硬降级 `verdict = "WAIT"` 并记 `ERR-F06-004`。
2. **大盘硬逆风覆盖（`STK-NEV-003` 代码兜底）**：
   - 若 `market_headwind_flag == "COUNTER_MARKET_HARD"` 且模型给出 `verdict == "APPROVE_FULL"`，代码强制覆写为 `verdict = "APPROVE_REDUCED"`, `suggested_size_factor = 0.5`，并在 `da_reasons` 首条自动插入大盘逆风硬警示！
3. **仓位系数一致性锁死**：强制按映射表 `{"APPROVE_FULL": 1.0, "APPROVE_REDUCED": 0.5, "WAIT": 0.0, "VETO": 0.0}` 覆写 `suggested_size_factor`。

### `F06-P08` 信号重叠度去重防刷屏算法
- 查询 `TBL-10`（同标的同方向 `status == 'ACTIVE'` 的已入场持仓）与 `TBL-09`（同标的同方向过去 `24h` 内已推送且 `verdict in (APPROVE_FULL, APPROVE_REDUCED)` 的建议）：
- 计算新旧入场区（或以 `± 0.5 * ATR_1H` 扩充后的参考带 `[L1, H1]` vs `[L2, H2]`）的一维区间交并比（IoU）：
  $$\text{Overlap} = \frac{\max(0, \min(H_1, H_2) - \max(L_1, L_2))}{\max(10^{-9}, \max(H_1, H_2) - \min(L_1, L_2))}$$
- 若 `Overlap > 0.70`：标记 `dedup_suppressed = True`，仅将记录写入 `TBL-08` 审计，**不创建重复建议单也不发布 `EV-008`**，彻底消灭重复刷屏！

### `F06-P09` 建议单与影子单原子落库及发件箱入队
- 在单个 PostgreSQL 事务内原子完成：
  1. 向 `TBL-09` 插入新记录（`UNIQUE(run_id)`；若 `verdict == "VETO"` 则 `is_shadow = 1`，否则 `0`）；
  2. 更新 `TBL-08.macro_review_json` 与 `final_decision = verdict`；
  3. 若 `verdict != "VETO"` 且非去重抑制：**在同一事务内以 `INSERT ... ON CONFLICT(dedup_key) DO NOTHING` 写入 `TBL-15 notification_outbox`（`channel_priority='P1'`, `delivery_semantics='AT_MOST_ONCE'`, `dedup_key=f"P1:{symbol}:{direction}:{exec_tf}:{bar_close_utc}"`）**，提交后发布 `EV-008` 唤醒 `F07` 消费推送。

---

## 5. 错误处理与错误码总表

| 错误码 | 触发场景 | 日志级别 | 自动恢复 / 降级动作 | 是否推送告警 | 数据一致性保障 |
| :--- | :--- | :---: | :--- | :---: | :--- |
| `ERR-F06-001` | 冻结纯 PA 产物 SHA256 验签失败（疑似篡改） | `CRITICAL` | 立即中止本单融合，拒绝推送 | 是（P4 红警） | 严守技术位不可变边界 |
| `ERR-F06-002` | 美股宏观状态板已超过 `6` 小时未刷新 | `WARNING` | 允许继续融合，但强制在卡片注入 `⚠️ 宏观板可能陈旧` 警示 | 超过 12h 发 P4 | 透明告知信息时效 |
| `ERR-F06-003` | 节点 C 推理引擎超时或返回非法 Schema | `ERROR` | 退避重试 1 次；仍失败保守降级 `verdict="WAIT"` 落库 | 连续 3 次发 P4 | 绝不放行未做反证审查的单 |
| `ERR-F06-004` | 魔鬼代言人反证重试后仍不足 2 条有效理由 | `WARNING` | 后置守卫强制降级 `verdict="WAIT"` | 否 | 强制兜底风控纪律 |

---

## 6. 非功能指标与安全要求
- **隔离审计**：节点 C 调用请求中严禁向 LLM 暴露 `update_frozen_prices` 类任何修改价位字段；最终落库 `TBL-09` 的价位直接取自 `FrozenPurePASetup` 原始对象而非节点 C 返回值。
- **端到端融合耗时**：静音窗命中 `<= 15 ms`（0-Token）；正常推理融合 `<= 10 s`。

---

## 7. 单元测试与集成测试观点矩阵

| 用例ID | 分类 | 测试场景描述 | 预期结果 |
| :---: | :---: | :--- | :--- |
| `TC-F06-N01` | 正常系 | 冻结 `NVDA LONG` + 宏观 `RISK_ON` + `SPY` 宽多头通道 + 2 条反证 | 输出 `APPROVE_FULL (1.0x)`，写入 `TBL-09 (is_shadow=0)` 并发布 `EV-008` |
| `TC-F06-N02` | 正常系 | 宏观 5 级重大利空与做多硬冲突 | 输出 `VETO (0.0x)`，写入 `TBL-09 (is_shadow=1)`，不发布 `EV-008` 但进入 `F09` 追踪 |
| `TC-F06-A01` | 异常系 | 篡改 `EV-007` 中 `initial_invalidation_level` 后传给 `F06` | `F06-P01` 立刻验签失败抛出 `ERR-F06-001` 阻断流程 |
| `TC-F06-A02` | 异常系 | `SPY` 处于 `TIGHT_BEAR_CHANNEL` 时，Mock 节点 C 强行给出 `NVDA LONG APPROVE_FULL` | `F06-P07` 后置代码守卫强制降级为 `APPROVE_REDUCED (0.5x)` 并追加大盘逆风反证 |
| `TC-F06-B01` | 边界值 | 距 US CPI 公布恰好剩 `30 分钟`（窗内）vs `31 分钟`（窗外） | `30m` 命中 `VAL-009` 0-Token 截断 `VETO`；`31m` 进入节点 C 判定 `WAIT` |
| `TC-F06-B02` | 边界值 | 同股同向新建议与现有活跃建议入场区重叠度 `0.71` vs `0.69` | `0.71` 被去重抑制不推送；`0.69` 作为新独立机会正常推送 |
