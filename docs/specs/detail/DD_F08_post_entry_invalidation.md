# F08 功能详细设计书：已入场持仓 0-Token 结构失效持续监控与三级预警

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `DD-F08` |
| **功能编号 / 名称** | `F08` · `POST_ENTRY_INVALIDATION`（已入场持仓 0-Token 结构失效持续监控与三级预警） |
| **对应业务流程** | [01_BUSINESS_FLOW_DESIGN.md · BF-08](../01_BUSINESS_FLOW_DESIGN.md#8-功能-f08-业务流程已入场持仓-0-token-结构失效持续监控与三级预警bf-08) |
| **上游参考文档** | [00_README_SPEC_INDEX.md](../00_README_SPEC_INDEX.md)、[05_us_equity_mtf_and_invalidation.md](../../../rules/05_us_equity_mtf_and_invalidation.md)、[pa-invalidation-monitor-workflow SKILL](../../../.agents/skills/pa-invalidation-monitor-workflow/SKILL.md) |
| **目标实现源码** | `src/position_store.py`、`src/invalidation_monitor.py`、`src/chart_renderer.py`（`UI-IMG-05` 失效标注图） |
| **依赖数据表** | 读写 `TBL-10`, `TBL-11`；只读 `TBL-03`, `TBL-07`, `TBL-09`, `FS-01`, `FS-04` |
| **最终更新日期** | 2026-11-23 |

---

## 1. 功能边界与架构红线

### 1.1 职责范围内（In-Scope）
1. **明确可控的持仓监控生命周期**：以用户点击 `[✅ 我已入场]` 为唯一启动信号，以用户点击 `[🏁 我已平仓]`（或红警后确认归档）为终止信号，全周期维护持仓结构档案。
2. **动态阶梯结构防线跟踪（`MHL / MLH`）**：随着趋势顺势推进并创出有效新极值，按 Al Brooks 原则（`CODE-13-02`, `CODE-46-01`）自动抬高多头 `Major Higher Low` 或压低空头 `Major Lower High` 作为最新结构监控基线（始终与入场成本解耦）。
3. **双通道 0-Token 持续监控与 12 条 Al Brooks 失效判据**：
   - 周期通道：每根 `1H`（盘中）与 `1D`（盘后）闭合后 0-Token 逐条评估 `INV-LONG-001~006` / `INV-SHORT-001~006`；
   - 事件通道：遇 `EV-003`（4–5 级反向重磅宏观冲击）或 `EV-005`（距财报日 `<= 2` 交易日）即时穿透触发红警。
4. **黄 / 橙 / 红三级防抖预警与溯源交付**：首次回测正常洗盘不制造恐慌；确认触发后附带最新 `1D`/`1H` 失效标注图、`inv_rule_id`、原卡片 `card_id` 与笔记页码 `[p.XX]` 立即推送。

### 1.2 绝对禁止事项（Out-of-Scope / 红线）
1. **绝不越权管理止损与止盈**：严禁自动下发券商平仓单、严禁自动代发“浮盈 1R 必须移保本”或“超过 N 根时间止损”的机械规则；系统只忠实报告“开仓所依据的 Al Brooks 结构是否已破坏”。
2. **正常顺势不打扰**：结构健康推进时保持完全静默，仅在 `/positions` 查询时可见最新动态防线。

---

## 2. 数据库物理表定义与状态迁移矩阵

### 2.1 `TBL-10`: `tracked_positions`（已入场持仓结构监控台账）

| 物理列名 | 逻辑名 | SQLite 类型 | NOT NULL | 键约束 | 默认值 | 取值域/说明 |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- |
| `position_id` | 持仓主键 | `INTEGER` | 是 | `PK AUTOINCREMENT` | — | 监控持仓 ID（如 `#88`） |
| `rec_id` | 来源建议单 ID | `INTEGER` | 是 | `UK, FK -> pa_recommendations.rec_id` | — | **物理唯一约束防止重复绑定** |
| `symbol` | 美股代码 | `TEXT` | 是 | `IDX_POS_STATUS_SYM` | — | 如 `NVDA` |
| `direction` | 持仓方向 | `TEXT` | 是 | — | — | `LONG \| SHORT` |
| `monitor_timeframe` | 监控主周期 | `TEXT` | 是 | — | — | `1H \| 1D`（同时盯 `1D` 大结构） |
| `entry_ref_price` | 建议参考入场价 | `REAL` | 是 | — | — | 来自 `TBL-09.entry_ref_price` |
| `actual_entry_price` | 用户自定义成交价 | `REAL` | 否 | — | `NULL` | 用户回复填写，不影响结构失效位 |
| `initial_invalidation_level` | 初始结构失效位 | `REAL` | 是 | — | — | 开仓时锚定的不可变初始防线 |
| `current_major_swing_level` | 当前动态阶梯防线 | `REAL` | 是 | — | — | 初始等于 `initial_invalidation_level`，随新 MHL/MLH 单向推进 |
| `signal_bar_extreme` | 信号 K 极值 | `REAL` | 是 | — | — | 多头取信号 K 低点、空头取高点（供 `INV-*-002` 检测） |
| `origin_setup_type` | 原形态类别 | `TEXT` | 是 | — | — | 如 `H2_DB`, `LH_MTR`, `HST` |
| `origin_card_ids_json` | 原开仓卡片列表 | `TEXT` | 是 | — | `'[]'` | 供 `F04 POST_ENTRY_WATCH` 精准召回对应失效卡 |
| `stop_zone_touch_count` | 止损区触及次数 | `INTEGER` | 是 | — | `0` | 供 `INV-SHORT-005`（及多头对称）检测二次触损 |
| `bars_since_entry` | 入场后经过 K 线数 | `INTEGER` | 是 | — | `0` | 用于区分入场即反转失败 vs 末期高潮 |
| `status` | 监控生命周期状态 | `TEXT` | 是 | `IDX_POS_STATUS_SYM` | `'ACTIVE'` | `ACTIVE \| CLOSED \| ARCHIVED` |
| `entered_at_utc` | 确认入场时刻 | `TEXT` | 是 | — | — | ISO-8601 UTC |
| `closed_at_utc` | 平仓/归档时刻 | `TEXT` | 否 | — | `NULL` | ISO-8601 UTC |
| `last_checked_bar_utc` | 最近巡检闭合柱 | `TEXT` | 否 | — | `NULL` | 防止同根 K 线重复评估 |

### 2.2 `TBL-11`: `invalidation_alerts`（结构失效预警推送记录表 · PostgreSQL 16+）

| 物理列名 | 逻辑名 | PostgreSQL 类型 | NOT NULL | 键约束 | 默认值 | 取值域/说明 |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- |
| `alert_id` | 预警主键 | `BIGSERIAL` | 是 | `PK` | — | 预警唯一编号 |
| `position_id` | 所属持仓 ID | `BIGINT` | 是 | `FK -> tracked_positions.position_id` | — | 关联持仓 |
| `inv_rule_id` | 命中的失效规则 ID | `TEXT` | 是 | — | — | `INV-LONG-001~006` / `INV-SHORT-001~006` |
| `severity` | 预警级别 | `TEXT` | 是 | — | — | `YELLOW \| ORANGE \| RED` |
| `trigger_timeframe` | 触发周期/事件源 | `TEXT` | 是 | — | — | `1H \| 1D \| MACRO \| EARNINGS` |
| `trigger_bar_close_utc` | 触发 K 线/事件时刻 | `TIMESTAMPTZ` | 是 | — | — | UTC 时间戳 |
| `trigger_price` | 触发时最新价 | `DOUBLE PRECISION` | 是 | — | — | 供 `F09` 量化避险价值 `alert_saved_r` |
| `evidence_zh` | 客观图表/事件证据 | `TEXT` | 是 | — | — | 精确到 K 线收盘价与价位对比 |
| `cited_cards_json` | 溯源卡片与页码 | `JSONB` | 是 | — | `'[]'::jsonb` | 例：`[{"card_id":"CARD-14-01","pages":"p.31-32"}]` |
| `chart_path` | 预警标注图路径 | `TEXT` | 否 | — | `NULL` | `FS-02` 路径 |
| `user_ack` | 用户响应状态 | `TEXT` | 是 | — | `'NONE'` | `NONE \| CLOSED \| HOLD_WATCH \| FALSE_ALERT` |
| `tg_message_id` | Telegram 消息 ID | `BIGINT` | 否 | — | `NULL` | `F07` 回填 |
| `created_at_utc` | 创建时间 | `TIMESTAMPTZ` | 是 | — | `NOW()` | UTC 时间戳 |

**物理防重索引**：
- `UNIQUE(position_id, inv_rule_id, severity, trigger_bar_close_utc)`（防止跨重启或并发巡检写入重复预警）；
- `INDEX idx_inv_pos_rule_time ON invalidation_alerts(position_id, inv_rule_id, created_at_utc DESC)`。

### 2.3 持仓状态迁移矩阵（State Transition Matrix）

| 当前状态 | 事件 | 条件 | 动作 | 目标状态 |
| :--- | :--- | :--- | :--- | :--- |
| `(不存在)` | `EV-009 (ENTERED)` | `rec_id` 未绑定 | 从 `TBL-09` 复制字段新建 `TBL-10` 记录，发 `EV-011` | `ACTIVE` |
| `ACTIVE` | 用户回复成交价 | 价格在 `entry_ref ± 10%` | 更新 `actual_entry_price`（保持结构失效位不变） | `ACTIVE` |
| `ACTIVE` | `EV-004` / `EV-003` / `EV-005` | 未命中失效规则 | 仅按需阶梯更新 `current_major_swing_level` 与 `bars_since_entry` | `ACTIVE` |
| `ACTIVE` | `EV-004` / `EV-003` / `EV-005` | 命中规则且过防抖 | 渲染图 + 写 `TBL-11` + 发 `EV-010` 预警 | `ACTIVE` |
| `ACTIVE` | `EV-009 (CLOSED)` | 任意 | 记录 `closed_at_utc`，移出监控集，发 `EV-011` | `CLOSED` |
| `ACTIVE` | 连续 `3` 次红警且超 5 交易日无操作 | 经确认提醒 | 推送归档确认，用户同意或超期 10 交易日转归档 | `ARCHIVED` |
| `CLOSED` / `ARCHIVED` | 任意监控事件 | — | 静默忽略（终态不可逆） | 保持原状 |

---

## 3. 详细处理逻辑规格（`F08-P01` ～ `F08-P09`）

### `F08-P01` / `F08-P02` / `F08-P03` 持仓建档、自定义入场价与关闭
- **`F08-P01`（持仓结构建档）**：检查 `UNIQUE(rec_id)`，冲突则记 `ERR-F08-001` 幂等返回；初始化 `current_major_swing_level = initial_invalidation_level`、`stop_zone_touch_count = 0`，写入 `TBL-10 (ACTIVE)` 并发布 `EV-011`；
- **`F08-P02`（用户自定义实际成交价更新）**：收到回复价 `p` 时校验 `0.90 * entry_ref_price <= p <= 1.10 * entry_ref_price`，更新 `actual_entry_price` 且**严禁改写 `initial_invalidation_level`**；非法值报 `ERR-F08-002`；
- **`F08-P03`（用户确认平仓终止监控）**：消费 `EV-009 (CLOSED)` 将 `TBL-10.status` 置为 `CLOSED`，记录 `closed_at_utc`，移出活跃巡检池并发布 `EV-011`。

### `F08-P04` & `F08-P05` 双通道筛选与动态 `MHL / MLH` 阶梯基线算法
1. 仅加载 `status == 'ACTIVE'` 且关联本次事件标的（或大盘 `SPY/QQQ` 宏观事件影响全持仓）的持仓。
2. 对每个持仓，读取对应 `monitor_timeframe`（及 `1D`）最新闭合 Parquet 切片，运行 0-Token 结构特征：
   - **多头 `Major Higher Low` 单向阶梯上移（`CODE-13-02`, `CODE-14-01`）**：
     - 仅当入场后出现新的因果确认摆动低点 `L_new > current_major_swing_level`，且随后收盘价有效创出超过前波段高点 `>= 0.5 * ATR` 的新突破平台时，执行 `current_major_swing_level = max(current_major_swing_level, L_new)`；
   - **空头 `Major Lower High` 单向阶梯下移（`CODE-38-03`, `CODE-46-01`）**：
     - 完全镜像：仅当出现新摆动高点 `H_new < current_major_swing_level`，且随后收盘有效跌破前新低 `>= 0.5 * ATR` 时，执行 `current_major_swing_level = min(current_major_swing_level, H_new)`。
   - **止损区触及计数更新（`CODE-38-02`）**：若某根 K 线极值逼近或刺探 `initial_invalidation_level ± 0.15 * ATR` 后回抽未收盘破位（首次测试），记录 `stop_zone_touch_count += 1`（连续相邻 K 线计为同一次测试，需间隔 `>= 3` 根分离反弹后再回测才计第 2 次）。

### `F08-P06` 12 条 Al Brooks 结构失效判据精确算法规范

#### A. 多头持仓失效判据（`INV-LONG-001` ～ `006`）

| 规则ID | 级别 | 精确 Python 确定性判定公式（均基于闭合 K 线） | 溯源卡片与页码 |
| :---: | :---: | :--- | :--- |
| `INV-LONG-001` | **红警** | `close[B0] < min(initial_invalidation_level, current_major_swing_level)` OR（`current_major_swing_level > initial_invalidation_level` 且 `close[B0] < current_major_swing_level` 且为实体阴线跌破 MHL） | `CARD-14-01` `[p.31-32]`, `CARD-25-02` `[p.116]`, `CARD-43-06` `[p.169]` |
| `INV-LONG-002` | **红警** | `bars_since_entry <= 8` 且连续 2 根实体阴线（`not is_bull`, `body_ratio >= 0.50`, `close_pos <= 0.30`）且 `close[B0] < signal_bar_extreme`（反转失败 / 假突破 / 跌破头肩底右肩） | `CARD-13-03` `[p.28]`, `CARD-22-10` `[p.103]`, `CARD-38-02` `[p.144]` |
| `INV-LONG-003` | **橙警** | 有效跌破上涨趋势线（`has_trendline_break == True`）且连续 `>= 10` 根闭合柱压制在趋势线/EMA20 下方，或形成 `LH MTR` / 实体跌破颈线 | `CARD-21-01` `[p.67]`, `CARD-22-05` `[p.91]`, `CARD-43-04` `[p.161]` |
| `INV-LONG-004` | **橙警** | `trend_bars_count >= 20` 后出现近 20 根最大阳线（`EXHAUSTION_GAP_ALERT`）且紧跟 `BAD_FT` 或缺口 `3` 根内回补；或出现 `Final Flag` / 宽通道外沿微型双顶长上影（`CODE-18-02`） / 连续 `3` 根增强低收空头 K（`CODE-43-03` 升级红警） | `CARD-11-03` `[p.15,17]`, `CARD-29-02` `[p.132]`, `CARD-43-07` `[p.170-173]` |
| `INV-LONG-005` | **黄警** | `pullback_bars_count >= 20`（`Endless PB`）OR `is_stairs_pattern == True`（多次回调穿破前突破高点）OR 连续 `>= 6` 根无多头 K 缩体横盘失望态（`CODE-43-02`） | `CARD-09-03` `[p.11]`, `CARD-21-02` `[p.69]`, `CARD-43-03` `[p.160]`, `CARD-47-02` `[p.202]` |
| `INV-LONG-006` | **红警** | 收到 `EV-003`（`impact_score in (4,5)` 且对 `symbol`/`sector`/`us_equity` 方向为 `BEARISH`）OR 非 ETF 持仓 `0 <= days_to_earnings <= 2` | V2.2 美股正股风控 |

#### B. 空头持仓失效判据（`INV-SHORT-001` ～ `006`，对称且含二次触损红警）

| 规则ID | 级别 | 精确 Python 确定性判定公式（均基于闭合 K 线） | 溯源卡片与页码 |
| :---: | :---: | :--- | :--- |
| `INV-SHORT-001` | **红警** | `close[B0] > max(initial_invalidation_level, current_major_swing_level)` OR（实体阳线有效向上收破当前 `MLH` 或头肩顶/双顶右肩高点） | `CARD-22-10` `[p.102]`, `CARD-27-03` `[p.127]`, `CARD-46-08` `[p.197]` |
| `INV-SHORT-002` | **红警** | 跌破入场后连续 `2~3` 根高收大实体阳线（`is_bull`, `body_ratio >= 0.55`, `close_pos >= 0.70`，空头放弃 K），或机构“阴线 FT 立刻变大阳反包”（`CODE-22-02`），或形成 `mDB / HL MTR` 突破关键阳线高点 | `CARD-15-02` `[p.41]`, `CARD-21-02` `[p.70]`, `CARD-27-02` `[p.126]`, `CARD-38-02` `[p.144]` |
| `INV-SHORT-003` | **橙警** | 有效突破下跌趋势线且连续 `>= 10` 根闭合柱站稳趋势线/EMA20 上方，或出现多头 `MAG-20 (EMA Gap Up)` 后形成 `HL / HH` | `CARD-21-01` `[p.66]`, `CARD-22-08` `[p.98]`, `CARD-46-08` `[p.198]` |
| `INV-SHORT-004` | **橙警** | 下跌 `trend_bars_count >= 20` 后出现抛售高潮/竭尽缺口并迅速被阳线回补，或下跌通道第 3 推形成清晰楔形底 + 强阳反转 | `CARD-11-03` `[p.18,20]`, `CARD-29-02` `[p.134]`, `CARD-29-05` `[p.139]` |
| `INV-SHORT-005` | **红警** | `stop_zone_touch_count >= 2`（首次逼近止损位回落后，间隔 `>= 3` 根**第二次再次向上触碰同一结构止损区**，胜率骤降高概率向上突破；多头持仓二次下探止损区对称触发同级警示） | `CARD-38-03` `[p.147]` |
| `INV-SHORT-006` | **红警** | 收到 `EV-003`（`impact_score in (4,5)` 且对 `symbol`/`sector`/`us_equity` 方向为 `BULLISH`）OR 非 ETF 持仓 `0 <= days_to_earnings <= 2` | V2.2 美股正股风控 |

### `F08-P07` 首次洗盘回测甄别（降误报）
- 若仅是价格首次回测入场价附近（`stop_zone_touch_count == 1` 且未收盘破位、无连阴/连阳放弃 K），标为正常洗盘回测（`CODE-38-02`），**不发恐慌预警**；
- 当配置启用视觉复核且命中复杂橙警（如 `INV-*-003`/`004`）时，可调用 `F04 (POST_ENTRY_WATCH)` 仅加载相关失效与洗盘甄别卡做 1 次快速确认，默认纯 0-Token 确定性规则即可独立闭环。

### `F08-P08` 三级预警防抖去重与升级穿透矩阵
设预警级别数值权重：`YELLOW=1`, `ORANGE=2`, `RED=3`。查询 `TBL-11` 中该持仓最近 `4` 小时内的预警记录：

| 场景 | 同 `(position_id, inv_rule_id)` 4h 内已发过 | 级别对比（新 vs 旧） | 用户曾点 `[👀 继续持有]` | 决策 |
| :---: | :---: | :---: | :---: | :--- |
| D1 | 否 | — | 任意 | **立即放行发送** |
| D2 | 是 | 新级别 `>` 旧级别（如黄→橙、橙→红） | 任意 | **强制穿透发送（升级警报）** |
| D3 | 是 | 新级别 `<=` 旧级别 | 否 | **4 小时内静默抑制防刷屏** |
| D4 | 是 | 新级别 `== RED` 且距离上次 `>= 1` 根新闭合 K 线破位加深 | 是 | **新 K 线破位加深仍穿透提醒一次** |

### `F08-P09` `UI-IMG-05` 失效标注图渲染与预警发布
- 渲染 `1400 × 680 px` 高对比标注图（近 `60` 根监控周期 K 线）：
  - 蓝线：`EMA20`；
  - 暗红实线：`initial_invalidation_level`（标签 `"初始失效位"`）；
  - 亮橙虚线：`current_major_swing_level`（标签 `"当前 MHL/MLH"`）；
  - 醒目红色/橙色三角箭头高亮触发破坏的 `B0`（或连续破坏 K 线组）；
- 在同一个 PostgreSQL 事务内原子写入 `TBL-11`（`ON CONFLICT DO NOTHING`）与 **`TBL-15 notification_outbox`（`channel_priority='P2'`, `delivery_semantics='AT_LEAST_ONCE'`, `dedup_key=f"P2:{position_id}:{inv_rule_id}:{severity}:{trigger_bar_close_utc}"`）**，并发布 `EV-010` 唤醒 `F07` 即刻消费（遇响应超时自动带 `（重发 #n）` 标记重试，宁重勿漏）。

---

## 4. 错误处理与错误码总表

| 错误码 | 触发场景 | 日志级别 | 自动恢复 / 降级动作 | 是否推送告警 | 数据一致性保障 |
| :--- | :--- | :---: | :--- | :---: | :--- |
| `ERR-F08-001` | 同一 `rec_id` 重复触发入场绑定 | `INFO` | `UNIQUE(rec_id)` 捕获幂等返回原 `position_id` | 否 | 绝无重复持仓记录 |
| `ERR-F08-002` | 用户回复自定义入场价超出 `entry_ref ± 10%` 或非数字 | `WARNING` | 拒绝覆写，经 `F07` 提示用户核对后重输 | 否 | 防止手误少打一位数 |
| `ERR-F08-003` | 单条 `INV-*` 规则计算抛出未预期异常 | `ERROR` | 捕获隔离该条，确保其余 11 条规则继续评估 | 是（P4 警告） | 单点故障不致全局失明 |
| `ERR-F08-004` | 失效标注图渲染失败 | `WARNING` | **立即降级发送纯文本红/橙/黄预警**，绝不因画图失败延误风控通知 | 否（记日志） | 保时效第一优先 |

---

## 5. 非功能指标与性能 SLA
- **全持仓 0-Token 巡检耗时**：同时监控 `20` 个活跃持仓，单次 `1H`/`1D` 收盘全量评估 12 条判据总耗时 `<= 150 ms`。
- **突发事件响应延迟**：收到 `EV-003` 反向 4–5 级重磅宏观后至发出 `EV-010 (RED)` `<= 500 ms`。

---

## 6. 单元测试与集成测试观点矩阵

| 用例ID | 分类 | 测试场景描述 | 预期结果 |
| :---: | :---: | :--- | :--- |
| `TC-F08-N01` | 正常系 | 多头持仓顺势上涨创出新高后确立更高低点 `L_new` | `current_major_swing_level` 自动阶梯上移至 `L_new`；保持静默不发骚扰消息 |
| `TC-F08-N02` | 正常系 | 多头持仓最新 `1H` 柱实体收盘跌破 `current_major_swing_level` | 精准触发 `INV-LONG-001 (RED)`，附带 `CARD-14-01 [p.31-32]` 与 `UI-IMG-05` 发布 `EV-010` |
| `TC-F08-N03` | 正常系 | 空头持仓第 1 次逼近止损位回落，间隔 5 根后第 2 次再次上触止损区 | 第 1 次不发恐慌红警（`touch_count=1`）；第 2 次立刻触发 `INV-SHORT-005 (RED)` `[p.147]` |
| `TC-F08-N04` | 正常系 | 持有 `AAPL LONG` 期间收到 5 级利空 `EV-003` 或距财报剩 2 交易日 | 秒级触发 `INV-LONG-006 (RED)` |
| `TC-F08-A01` | 异常系 | 用户点击 `[🏁 我已平仓]` 后再出现暴跌破位 | 持仓处于 `CLOSED` 终态，零预警产生 |
| `TC-F08-B01` | 边界值 | 1 小时前已发 `INV-LONG-005 (YELLOW)`，此刻升级触发 `INV-LONG-003 (ORANGE)` 与 `INV-LONG-001 (RED)` | 同条黄警 4h 内抑制，但橙警与红警全部穿透防抖立即推送 |
| `TC-F08-B02` | 边界值 | 多头持仓盘中长下影瞬时刺破 MHL 但收盘强劲收回 MHL 上方 | 严格以闭合收盘价判定不误触 `INV-LONG-001`，仅计 `stop_zone_touch_count += 1` |
