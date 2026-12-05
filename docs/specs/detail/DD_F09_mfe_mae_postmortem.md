# F09 功能详细设计书：轻量化 MFE/MAE 事后追踪、周度归因与知识库演进闭环

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `DD-F09` |
| **功能编号 / 名称** | `F09` · `MFE_MAE_POSTMORTEM`（轻量化 MFE/MAE 事后追踪、周度归因与知识库演进闭环） |
| **对应业务流程** | [01_BUSINESS_FLOW_DESIGN.md · BF-09](../01_BUSINESS_FLOW_DESIGN.md#9-功能-f09-业务流程轻量化-mfemae-事后追踪周度归因与知识库迭代闭环bf-09) |
| **上游参考文档** | [00_README_SPEC_INDEX.md](../00_README_SPEC_INDEX.md)、[05_dd_delivery_and_paper_ledger.md](../../design/05_dd_delivery_and_paper_ledger.md)（按 V2.2 裁剪为轻量化 MFE/MAE） |
| **目标实现源码** | `src/review/mfe_mae_tracker.py`、`src/review/postmortem.py`、`tools/replay_run.py` |
| **依赖数据表** | 读写 `TBL-12`, `TBL-13`；只读 `TBL-03`, `TBL-08`, `TBL-09`, `TBL-10`, `TBL-11`, `FS-01` |
| **最终更新日期** | 2026-11-23 |

---

## 1. 功能边界与架构红线

### 1.1 职责范围内（In-Scope）
1. **双轨独立 MFE / MAE 评估（V2.2.1 加固 · 彻底解决漏点按钮导致归因失真）**：
   - **轨道 A · 策略客观行情反推口径（100% 脱离人工按钮）**：每根 `1H` 收盘后自动用行情检验每条建议（含 `VETO` 影子单）是否在有效期内真实触及入场参考区且未先行破位，精准标记四态：`INFERRED_FILLED`（行情确认触发）、`INFERRED_MISSED_RUNAWAY`（未触区直接跑飞踏空）、`INFERRED_FRONT_INVALIDATED`（未触区先破失效位）、`INFERRED_EXPIRED`（超时过期）。策略核心 MFE/MAE 严格基于 `INFERRED_FILLED` 计算，并单独统计踏空率——**哪怕用户漏点按钮，策略归因也 100% 真实不失真**；
   - **轨道 B · 人工实盘行为口径（带漏点容错与补录）**：严格分离 `UNRESPONDED`（未回应）与 `SKIPPED`（明确跳过）绝不混算；当一条 `P1` 建议被轨道 A 反推为 `INFERRED_FILLED` 且 `2 小时` 后用户仍为 `UNRESPONDED` 时，发送 1 条单行静默提醒（`[✅ 补记已入场]` `[⏭️ 确认未跟]`），并支持 `/log <rec_id> entered <price>` 随时补录。
2. **结构失效预警避险价值量化**：关联 `TBL-11` 中的首次红/橙警时刻，精确测算“若用户在预警时刻离场，相比死扛到后续最大不利极值避免了多少 R 的额外回撤（`alert_saved_r`）”。
3. **宏观 `VETO` 影子单对比验证**：单独对比 `is_shadow=1`（被宏观否决的纯 PA 机会）与获批建议的客观反推 MFE/MAE，用客观数据证明电报宏观状态板是正 Alpha 还是噪音反指。
4. **“每次失败升级系统”四层归因与离线重放回归**：每周日自动生成结构化归因提案草案写入 `TBL-13`；提供强制只读数据库角色隔离的 `tools/replay_run.py` 离线对比调试器。

### 1.2 绝对禁止事项（Out-of-Scope / 红线）
1. **严禁自动修改代码与知识库**：`postmortem.py` 只生成待审批提案（`status='PENDING_REVIEW'`），绝不自动改写 `knowledge/cards/`、`manifest.yaml`、`src/validator.py` 或频道权重配置。
2. **离线重放严禁污染生产库与发送推送**：`tools/replay_run.py` 必须使用 PostgreSQL 只读角色/事务（`SET default_transaction_read_only = on`）且强制注入 `NullTelegramBot`。

---

## 2. 数据库物理表定义与 CRUD 边界（PostgreSQL 16+）

### 2.1 `TBL-12`: `mfe_mae_records`（建议后 5/10/20 交易日双轨 MFE/MAE 统计表）

| 物理列名 | 逻辑名 | PostgreSQL 类型 | NOT NULL | 键约束 | 默认值 | 取值域/说明 |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- |
| `rec_id` | 关联建议单 ID | `BIGINT` | 是 | `PK(rec_id, horizon_days), FK -> pa_recommendations.rec_id` | — | 对应 `TBL-09`（含 `VETO` 影子单） |
| `horizon_days` | 回溯交易日窗口 | `INTEGER` | 是 | `PK` 组成 | — | 枚举：`5 \| 10 \| 20` |
| `inferred_fill_status` | 轨道 A 反推入场状态快照 | `TEXT` | 是 | — | — | `INFERRED_FILLED \| INFERRED_MISSED_RUNAWAY \| INFERRED_FRONT_INVALIDATED \| INFERRED_EXPIRED` |
| `user_feedback_snapshot` | 轨道 B 人工反馈快照 | `TEXT` | 是 | — | — | `UNRESPONDED \| ENTERED \| SKIPPED \| FALSE_SIGNAL`（不混算） |
| `start_trade_date_et` | 统计起始交易日 | `DATE` | 是 | — | — | 触发日（或发单日）后第 1 个交易日 |
| `end_trade_date_et` | 统计截止交易日 | `DATE` | 是 | — | — | 第 `H` 个完整交易日 |
| `entry_ref_price` | 基准入场参考价 | `DOUBLE PRECISION` | 是 | — | — | 轨道 A 反推触发价（复权口径） |
| `risk_unit_price` | 初始结构风险单位 | `DOUBLE PRECISION` | 是 | — | — | `|entry_ref_price - initial_invalidation_level|` |
| `mfe_price` | 窗内最有利极值价 | `DOUBLE PRECISION` | 是 | — | — | 多头取 `max(high)`；空头取 `min(low)` |
| `mae_price` | 窗内最不利极值价 | `DOUBLE PRECISION` | 是 | — | — | 多头取 `min(low)`；空头取 `max(high)` |
| `mfe_pct` | 最大有利涨幅 (%) | `DOUBLE PRECISION` | 是 | — | — | `>= 0.0` |
| `mae_pct` | 最大不利回撤 (%) | `DOUBLE PRECISION` | 是 | — | — | `>= 0.0`（正数表示不利幅度） |
| `mfe_r` | 最大有利 R 倍数 | `DOUBLE PRECISION` | 是 | — | — | `favorable_move / risk_unit_price` |
| `mae_r` | 最大不利 R 倍数 | `DOUBLE PRECISION` | 是 | — | — | `adverse_move / risk_unit_price` |
| `reached_2r_before_1r_loss` | 是否先达 2R 再破失效位 | `BOOLEAN` | 是 | — | `FALSE` | 触及 `initial_invalidation_level` 前是否先达 `+2.0R` |
| `first_alert_id` | 关联首次高优预警 ID | `BIGINT` | 否 | `FK -> invalidation_alerts.alert_id` | `NULL` | 窗内首次橙/红警 |
| `alert_saved_r` | 预警提前避险 R 值 | `DOUBLE PRECISION` | 否 | — | `NULL` | 触发预警后避免的额外不利幅度（R 倍数） |
| `computed_at_utc` | 结算时刻 | `TIMESTAMPTZ` | 是 | — | `NOW()` | UTC 时间戳 |

### 2.2 `TBL-13`: `postmortem_lessons`（复盘归因与系统升级提案台账）

| 物理列名 | 逻辑名 | SQLite 类型 | NOT NULL | 键约束 | 默认值 | 取值域/说明 |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- |
| `lesson_id` | 提案主键 | `INTEGER` | 是 | `PK AUTOINCREMENT` | — | 复盘提案编号 |
| `period_label` | 归属周期 | `TEXT` | 是 | — | — | 如 `2026-W47` |
| `source_type` | 异常样本来源 | `TEXT` | 是 | — | — | `USER_FALSE_SIGNAL \| USER_FALSE_ALERT \| HIGH_MAE_MISS \| NEGATIVE_RULE_DRIFT` |
| `related_rec_ids_json` | 关联建议单列表 | `TEXT` | 是 | — | `'[]'` | JSON 数组 |
| `attribution_layer` | 四层归因目标层 | `TEXT` | 是 | — | — | `LAYER1_GEOMETRY \| KNOWLEDGE_ROUTER \| ATOMIC_CARD \| LAYER3_VALIDATOR \| MACRO_CHANNEL` |
| `target_artifact` | 建议修订文件/对象 | `TEXT` | 是 | — | — | 如 `knowledge/cards/CARD-22-07.md` 或 `src/validator.py` |
| `diagnosis_zh` | 客观故障诊断 | `TEXT` | 是 | — | — | `<= 300` 字符 |
| `proposed_action_zh` | 建议升级动作 | `TEXT` | 是 | — | — | 可直接执行的工程/卡片修订建议 |
| `status` | 审批状态 | `TEXT` | 是 | — | `'PENDING_REVIEW'` | `PENDING_REVIEW \| APPROVED \| REJECTED \| IMPLEMENTED` |
| `created_at_utc` | 创建时间 | `TEXT` | 是 | — | — | ISO-8601 UTC |
| `reviewed_at_utc` | 人工审批时间 | `TEXT` | 否 | — | `NULL` | ISO-8601 UTC |

---

## 3. 详细处理逻辑规格（`F09-P01` ～ `F09-P08`）

### `F09-P01` 轨道 A：1H 行情自动反推入场触发四态机（彻底不依赖手动按钮）
每根 `1H` 收盘后，扫描 `TBL-09` 中 `inferred_fill_status == 'PENDING'` 的全部建议（含 `VETO` 影子单），按顺序扫描发单后的闭合 `1H` K 线（有效判定窗：`execution_timeframe == '1H'` 取发单后 `12` 根 `1H` 柱；`'1D'` 取发单后 `3` 个交易日）：
1. **先行失效优先（Conservative Front-Run Check）**：在尚未触及 `[entry_zone_low, entry_zone_high]` 前，若某根 K 线已击穿 `initial_invalidation_level` → 立刻定态 **`INFERRED_FRONT_INVALIDATED`**；
2. **踏空跑飞检查**：在尚未触及入场区前，价格直接单边触及 `magnet_target_1` → 立刻定态 **`INFERRED_MISSED_RUNAWAY`**；
3. **触发入场判定**：
   - `MARKET`：以发单后首根 `1H` 开盘价直接定态 **`INFERRED_FILLED`**；
   - `STOP` / `LIMIT`：某根 `1H` 柱的 `[low, high]` 与 `[entry_zone_low, entry_zone_high]` 产生交集（若同根柱同时破 `initial_invalidation_level`，按保守优先判 `INFERRED_FRONT_INVALIDATED`）→ 定态 **`INFERRED_FILLED`**，记录 `inferred_fill_time_utc` 与 `inferred_fill_price = clamp(bar.open, entry_zone_low, entry_zone_high)`；
4. **超时过期**：超过有效判定窗仍未触发 → 定态 **`INFERRED_EXPIRED`**。

### `F09-P02` 轨道 B 漏点容错提醒与 5/10/20 日 MFE / MAE 精确计算
1. **2 小时漏点容错提醒**：每根 `1H` 收盘扫描 `verdict IN ('APPROVE_FULL', 'APPROVE_REDUCED')` 且 `inferred_fill_status == 'INFERRED_FILLED'` 且 `user_feedback == 'UNRESPONDED'` 且 `missed_click_reminded == FALSE` 且 `NOW() - inferred_fill_time_utc >= 2 hours` 的建议：
   - 经 `TBL-15` 发送 1 条单行静默提醒（带 `[✅ 补记已入场]` `[⏭️ 确认未跟]` 按钮），置 `missed_click_reminded = TRUE`（每单至多提醒 1 次）。
2. **每日 `1D` 收盘结算 MFE / MAE**：
   - 仅对 `inferred_fill_status == 'INFERRED_FILLED'`（以及用户手工补录 `user_feedback == 'ENTERED'`）且距触发日已满 `H ∈ {5, 10, 20}` 交易日的建议单执行结算（`MISSED_RUNAWAY`/`FRONT_INVALIDATED`/`EXPIRED` 单独入踏空/失效漏斗统计，不混入策略 MFE/MAE 分母！）；
   - 设基准入场价 $E = \text{inferred\_fill\_price}$（实盘轨道对比时可选取 `actual_entry_price`），风险单位 $R_{\text{unit}} = \max(|E - \text{initial\_invalidation\_level}|, 10^{-6})$：
   - **做多（`LONG`）**：
     - $P_{\text{MFE}} = \max_{t \in 1..H}(\text{high}_t)$，$\text{MFE\_pct} = \max(0, \frac{P_{\text{MFE}} - E}{E} \times 100)$，$\text{MFE\_R} = \max(0, \frac{P_{\text{MFE}} - E}{R_{\text{unit}}})$；
     - $P_{\text{MAE}} = \min_{t \in 1..H}(\text{low}_t)$，$\text{MAE\_pct} = \max(0, \frac{E - P_{\text{MAE}}}{E} \times 100)$，$\text{MAE\_R} = \max(0, \frac{E - P_{\text{MAE}}}{R_{\text{unit}}})$；
   - **做空（`SHORT`）**：
     - $P_{\text{MFE}} = \min_{t \in 1..H}(\text{low}_t)$，$\text{MFE\_pct} = \max(0, \frac{E - P_{\text{MFE}}}{E} \times 100)$，$\text{MFE\_R} = \max(0, \frac{E - P_{\text{MFE}}}{R_{\text{unit}}})$；
     - $P_{\text{MAE}} = \max_{t \in 1..H}(\text{high}_t)$，$\text{MAE\_pct} = \max(0, \frac{P_{\text{MAE}} - E}{E} \times 100)$，$\text{MAE\_R} = \max(0, \frac{P_{\text{MAE}} - E}{R_{\text{unit}}})$；
   - **`reached_2r_before_1r_loss` 顺序判定（保守优先）**：逐日扫描 $t = 1..H$，若同日同时触及失效位与 `+2.0R` 一律判 `FALSE`；仅当严格更早交易日先触及 `+2.0R` 时置 `TRUE`。

### `F09-P03` 结构失效预警避险价值计算（`alert_saved_r`）
- 若该 `rec_id` 对应已入场持仓且在 $D_{1..H}$ 窗口内触发过 `TBL-11` 橙/红警，取首次橙/红警触发价 $P_{\text{alert}}$ 与触发后剩余窗口 $[t_{\text{alert}}, H]$ 内的最不利极值 $P_{\text{post\_mae}}$：
  - 做多：$\text{alert\_saved\_r} = \max(0, \frac{P_{\text{alert}} - P_{\text{post\_mae}}}{R_{\text{unit}}})$；
  - 做空：$\text{alert\_saved\_r} = \max(0, \frac{P_{\text{post\_mae}} - P_{\text{alert}}}{R_{\text{unit}}})$；
- 若预警后价格直接反转大涨（未创新不利极值），`alert_saved_r = 0.0`（客观记账不虚夸）。

### `F09-P04` 周度多维度统计聚合
每周日 `UTC 22:00` 或管理员 `/review [7d|30d|all]` 触发，0-Token 输出四大维度报表：
1. **按原子卡片 `card_id` 与 Rule ID**：展示触发数、10 日 `median(MFE_R)`、`median(MAE_R)`、`reached_2r` 占比；对近 `>= 5` 单呈现 `avg(MFE_R) < avg(MAE_R)` 的卡片标黄预警。
2. **按宏观共振与 `VETO` 影子单对比**：并列对比 `ALIGNED` / `NEUTRAL` / `CONFLICT_MINOR` / **`VETO (Shadow)`** 四组的 10 日 MFE/MAE，量化宏观否决帮躲了多少坑或误杀了多少牛股。
3. **按电报频道维度**：追踪曾作为高权驱动事件参与融合的频道对应方向准确率，为下调噪音频道权重提供铁证。
4. **按失效预警质量**：统计总预警数、用户标误报率、以及平均 `alert_saved_r`。

### `F09-P05` & `F09-P06` 异常样本抽取与四层归因路由规则

| 异常样本类型 | 自动筛选条件 | 归因排查优先级 |
| :--- | :--- | :--- |
| `USER_FALSE_SIGNAL` | `TBL-09.user_feedback == 'FALSE_SIGNAL'` | 检查 `TBL-08` Trace → 归类为 `LAYER1_GEOMETRY` / `KNOWLEDGE_ROUTER` / `ATOMIC_CARD` / `LAYER3_VALIDATOR` |
| `USER_FALSE_ALERT` | `TBL-11.user_ack == 'FALSE_ALERT'` | 复核失效规则参数是否过敏 → 建议调整 `INV-*` 阈值或补充洗盘甄别卡 |
| `HIGH_MAE_MISS` | 已入场单 10 日 `MAE_R >= 1.5` 但 `TBL-11` 零橙/红警 | 排查 `F08` 失效判据漏检 → 建议升级 `invalidation_monitor.py` |
| `NEGATIVE_RULE_DRIFT` | 某 `card_id` 连续 `>= 5` 单负期望 | 建议补充前置过滤条件或纳入黄金反例题库 |

### `F09-P07` 归因提案持久化与 P3 简报发布
- 在单事务内将周度归因草案逐条写入 `TBL-13 (status='PENDING_REVIEW')`，汇总成简明 Markdown 报告后发布 `EV-012 (review.report_ready)`，经 `F07` 静默推送 `P3` 简报给交易员审阅。

### `F09-P08` 离线重放调试器（`tools/replay_run.py`）与回归门禁
命令行协议：`uv run python tools/replay_run.py --run-id <RUN_ID> [--mode offline|llm] [--out diff.json]`
1. **强制只读隔离**：连接生产库采用 `sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)`；全程禁用 Telegram Bot 与生产写操作。
2. 加载当时冻结的 `snapshot_json`、`chart_paths` 与当前最新 `knowledge/` + `validator.py`，重新运行 `F04 -> F05 -> F06`，输出结构化前后对比（原决策 vs 新决策、新增拦截规则 ID、变化卡片列表）。
3. 人工批准修订后，必须执行 `uv run pytest -v` + `uv run python scripts/audit_knowledge_base.py` 全部通过方可合并上线。

---

## 4. 错误处理与错误码总表

| 错误码 | 触发场景 | 日志级别 | 自动恢复 / 降级动作 | 是否推送告警 | 数据一致性保障 |
| :--- | :--- | :---: | :--- | :---: | :--- |
| `ERR-F09-001` | MFE/MAE 回溯窗口内 `FS-01` 行情数据不完整 | `WARNING` | 延迟至下次 `F02` 补洞完成后重新结算，不写残缺记录 | 否 | `TBL-12` 保持精确 |
| `ERR-F09-002` | `risk_unit_price <= 0`（异常零风险距） | `ERROR` | 跳过 R 倍数计算仅记百分比并报数据异常 | 是（P4 警告） | 防除零异常 |
| `ERR-F09-003` | 历史 Trace 附件 PNG 已被 90 天清理 | `INFO` | 离线重放自动降级为仅纯数值/Layer-3 校验重放并提示用户 | 否 | 不崩溃 |
| `ERR-F09-004` | 离线重放脚本检测到企图打开可写生产 DB 连接 | `CRITICAL` | 立即终止进程返回非零退出码 | 否（CLI 报错） | 零污染生产账本 |

---

## 5. 非功能指标与测试观点矩阵

- **性能 SLA**：每日结算 50 条待追踪建议单的 5/10/20 日 MFE/MAE 总耗时 `<= 500 ms`（纯本地 Parquet 向量化切片）。

| 用例ID | 分类 | 测试场景描述 | 预期结果 |
| :---: | :---: | :--- | :--- |
| `TC-F09-N01` | 正常系 | 做多建议 `E=100, inv=95 (R=5)`，发单后 5 交易日最高 `112`、最低 `98` | 精确算出 `mfe_pct=12.0`, `mfe_r=2.40`, `mae_pct=2.0`, `mae_r=0.40`, `reached_2r_before_1r_loss=1` |
| `TC-F09-N02` | 正常系 | 同一单空头建议触发 `INV-SHORT-001` 红警价 `103`，随后 3 日涨至 `110` | 精准量化避险价值 `alert_saved_r = (110 - 103) / R_unit` |
| `TC-F09-N03` | 正常系 | `VETO` 影子单（`is_shadow=1`）满 10 交易日后触发日终回溯 | 照常写入 `TBL-12` 并在 `/review` 报告中单独列出与获批单对比 |
| `TC-F09-A01` | 异常系 | `replay_run.py` 尝试向只读生产库写入记录 | SQLite 只读模式物理拦截并抛出 `ERR-F09-004` |
| `TC-F09-B01` | 边界值 | 同一根日 K 线同时向上触及 `+2.0R` 且向下击穿 `initial_invalidation_level` | 保守原则生效，`reached_2r_before_1r_loss` 强制计 `FALSE` |
| `TC-F09-B02` | 边界值 | `LIMIT` 做多建议未回调到入场区便直接冲破 `magnet_target_1`，且用户未点任何按钮 | 轨道 A 标 `INFERRED_MISSED_RUNAWAY`（不污染 MFE/MAE 分母），轨道 B 保持 `UNRESPONDED` 不混入 `SKIPPED` |
| `TC-F09-B03` | 边界值 | `STOP` 建议被行情反推 `INFERRED_FILLED` 且 2 小时后仍 `UNRESPONDED` | 仅触发 1 次静默补录提醒，用户点 `[✅ 补记已入场]` 后立即补绑 `F08` 持仓监控 |
