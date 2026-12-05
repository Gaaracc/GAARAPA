# 系统设计书体系总目录（V2.2.1 生产加固版）

| 文档管理项 | 内容 |
| :--- | :--- |
| **系统名称** | 美股 Al Brooks Price Action + Telegram 实时宏观交易分析机器人 |
| **目标版本** | **V2.2.1 生产加固版**（纯美股正股 + 核心 ETF / `1W·1D→1H` 两段式下钻 / 官方行情主源 Alpaca+Finnhub / 公开频道免账号采集优先 / PostgreSQL 16+ 并发防锁 / 事务发件箱与 P2 带重发标记重试 / 双轨反推 MFE-MAE / \$0 额外 API 费优先） |
| **文档分类** | 设计书体系总索引、编号规范、功能总清单与全局 CRUD 矩阵 |
| **文档编号** | `SPEC-000` |
| **上游依据文档** | [MASTER_FUNCTIONAL_DESIGN.md](../MASTER_FUNCTIONAL_DESIGN.md)（V2.2 蓝图）、[al_brooks_core.md](../../rules/al_brooks_core.md)、[05_us_equity_mtf_and_invalidation.md](../../rules/05_us_equity_mtf_and_invalidation.md) |
| **架构设计参考** | [docs/design/00..06](../design/00_technical_architecture.md)（按 V2.2.1 裁剪并加固底座） |
| **最终更新日期** | 2026-11-23 |

---

## 1. 设计书体系结构（共 13 册）

本套规格书采用企业级高严谨度工程文档标准，划分为 **「总索引（1 册）」＋「业务流程设计书（1 册 · 全 11 张泳道图）」＋「具体实施作业计划书（1 册 · Phase 0–5 WBS）」＋「功能详细设计书（10 册 · 直连编码级颗粒度）」**。任一业务泳道节点均可端到端追踪至具体物理表字段、处理逻辑编号、判定表、状态迁移表、错误码与单元测试用例。

| 文档编号 | 文档名称 | 存放路径 | 核心内容摘要 |
| :---: | :--- | :--- | :--- |
| `SPEC-000` | **设计书体系总目录** | [00_README_SPEC_INDEX.md](./00_README_SPEC_INDEX.md) | 统一编号规范、全系统功能清单 (`F01`–`F10`)、事件契约字典 (`EV-001`–`EV-015`)、PostgreSQL 物理表清单 (`TBL-01`–`TBL-15`, `FS-01`–`FS-05`)、全局 CRUD 矩阵、错误码号段表 |
| `SPEC-001` | **业务流程设计书（泳道图全集）** | [01_BUSINESS_FLOW_DESIGN.md](./01_BUSINESS_FLOW_DESIGN.md) | 全局端到端总控泳道图 (`BF-00`) + `F01`–`F10` 独立功能泳道图 (`BF-01`–`BF-10`) + 逐步骤职责/输入输出/异常明细表 + 跨功能交接契约 |
| `SPEC-002` | **具体实施作业计划书（WBS）** | [02_EXECUTION_WORK_PLAN.md](./02_EXECUTION_WORK_PLAN.md) | Phase 0–5 递进路线、人工 15 分钟免费准备清单、单任务 6 步 SOP、`W0-01`–`W5-04` 详细 WBS 与出口门禁、94 条 `CODE-*` 三批编译策略与混沌演练 |
| `DD-F01` | **F01 功能详细设计书** | [DD_F01_macro_ingest_board.md](./detail/DD_F01_macro_ingest_board.md) | 公开频道 Web/RSS 零风控采集优先 + 私有频道 Telethon 严格只读、0-Token 三级去重、XML 沙箱抽取、美股状态板与静音窗 |
| `DD-F02` | **F02 功能详细设计书** | [DD_F02_us_equity_data_sync.md](./detail/DD_F02_us_equity_data_sync.md) | 官方免费主源 `Alpaca` / `Polygon` + `Finnhub` 财报（`yfinance` 仅兜底）、双源 `>0.3%` 交叉质量校验、`1W/1D/1H` Parquet 原子同步与美东日历 |
| `DD-F03` | **F03 功能详细设计书** | [DD_F03_htf_scan_and_drill.md](./detail/DD_F03_htf_scan_and_drill.md) | Layer-1 零未来函数 Al Brooks 几何引擎（集成 94 条 `CODE-*`）、DB 唯一约束防重、Stage 1 扫描、Stage 2 `1H` 下钻与 `1D→1H` 四视图渲染 |
| `DD-F04` | **F04 功能详细设计书** | [DD_F04_pa_knowledge_router.md](./detail/DD_F04_pa_knowledge_router.md) | 0-Token 扫描 `knowledge/manifest.yaml`、三模式路由打分、强制正反配对（防确认偏见）、视觉对照图筛选与预算截断 |
| `DD-F05` | **F05 功能详细设计书** | [DD_F05_pure_pa_verify_loop.md](./detail/DD_F05_pure_pa_verify_loop.md) | 节点 B 洁净室上下文隔离、先证伪再立论多模态分析、Layer-3 硬校验 (`VAL`/`BPA-NEV`/`STK-NEV`)、2 轮修正循环与同错熔断冻结 |
| `DD-F06` | **F06 功能详细设计书** | [DD_F06_macro_fusion_da.md](./detail/DD_F06_macro_fusion_da.md) | 节点 C 只读宏观融合、重大数据静音窗复核、`SPY/QQQ` 对称逆风降级、强制 ≥2 条魔鬼代言人反证、四级裁定矩阵与 `VETO` 影子单 |
| `DD-F07` | **F07 功能详细设计书** | [DD_F07_tg_delivery_cmd.md](./detail/DD_F07_tg_delivery_cmd.md) | 官方 Bot 写端隔离、`TBL-15` 事务发件箱与差异化超时策略（`P1/P3` 防重发，`P2/P4` 自动带 `（重发 #n）` 标记重试）、按钮幂等与 8 项管理员指令（含 `/log` 补录） |
| `DD-F08` | **F08 功能详细设计书** | [DD_F08_post_entry_invalidation.md](./detail/DD_F08_post_entry_invalidation.md) | `[✅ 我已入场]` 持仓结构档案绑定、MHL/MLH 阶梯跟踪、`1H/1D` 收盘 + 突发宏观双通道触发、`INV-LONG/SHORT-001~006` 原子写入发件箱与三级防抖预警 |
| `DD-F09` | **F09 功能详细设计书** | [DD_F09_mfe_mae_postmortem.md](./detail/DD_F09_mfe_mae_postmortem.md) | **双轨 MFE/MAE**（轨道 A：`1H` 行情自动反推入场四态零依赖按钮；轨道 B：区分未回应/跳过 + 2h 漏点提醒与补录）、预警避险价值、周度四层归因与只读离线重放 |
| `DD-F10` | **F10 功能详细设计书** | [DD_F10_platform_foundation.md](./detail/DD_F10_platform_foundation.md) | **PostgreSQL 16+（`SQLAlchemy 2.0 Async + asyncpg`）多进程零锁底座**、`TBL-15` 租约超时回收、`EventBus`、`Clock`、预算硬熔断、进程监管与 6 大接缝 |

---

## 2. 全系统统一标识符与命名规范（ID 体系）

全系统设计文档、代码日志、数据库 Trace、配置文件与单元测试必须严格遵循以下编号规范，确保 100% 双向可追溯：

| 对象类型 | 编号格式 | 示例 | 说明 |
| :--- | :--- | :--- | :--- |
| **功能编号** | `F{nn}` | `F01` .. `F10` | 顶层独立业务功能（MECE 互斥穷尽划分，共 10 项） |
| **业务流程编号** | `BF-{nn}` / `BF{nn}-{ss}` | `BF-00`, `BF-01`, `BF01-03` | 泳道图编号与泳道内单步活动节点编号 |
| **处理步骤编号** | `F{nn}-P{ss}` | `F03-P04` | 详细设计书中的原子处理单元编号（直接对应函数或方法） |
| **内部事件编号** | `EV-{nnn}` | `EV-001` .. `EV-015` | `EventBus` 强类型 Pydantic 异步事件契约 |
| **外部接口编号** | `IF-EXT-{nn}` | `IF-EXT-01` .. `IF-EXT-04` | 外部网络接口、SDK 或高阶推理端点 |
| **物理数据表编号** | `TBL-{nn}` | `TBL-01` .. `TBL-15` | PostgreSQL 16+ 持久化物理表（单测支持轻量内存/测试库切换） |
| **文件存储编号** | `FS-{nn}` | `FS-01` .. `FS-05` | 本地 Parquet、PNG 图表、JSON 任务包、知识库、配置文件 |
| **输出卡片/指令/图表** | `UI-CARD-*` / `UI-CMD-*` / `UI-IMG-*` | `UI-CARD-P1`, `UI-CMD-02`, `UI-IMG-04` | Telegram 推送模板、Bot 指令、渲染图表规格 |
| **业务规则编号** | `BPA-*` / `STK-*` / `INV-*` / `VAL-*` / `CODE-*` | `BPA-NEV-006`, `STK-NEV-001`, `INV-LONG-001`, `CODE-22-04` | Al Brooks 规则、美股红线、失效判据、通用校验、待编译细则 |
| **错误码编号** | `ERR-F{nn}-{nnn}` | `ERR-F01-001`, `ERR-F05-003` | 按功能号段隔离的确定性异常码（写入日志与 Trace） |
| **测试观点编号** | `TC-F{nn}-{N\|A\|B}{ss}` | `TC-F05-N01`, `TC-F05-A02`, `TC-F05-B01` | `N`=正常场景、`A`=异常场景、`B`=边界值场景 |

---

## 3. 全系统功能总清单（V2.2 定稿）

| 功能ID | 功能英文代号 | 功能中文名称 | 运行层与成本属性 | 主要触发方式 | 核心产出物 | 目标代码路径 |
| :---: | :--- | :--- | :--- | :--- | :--- | :--- |
| **F01** | `MACRO_INGEST_BOARD` | Telegram 财经实时采集、三级去重与美股宏观状态板管理 | 本地常驻 + 轻量抽取（\$0 / 极低 Token） | Telethon 新消息 / 启动补洞 / 10 分钟定时衰减 | `MacroStateBoard`、`UpcomingRiskWindow`、`EV-002`/`EV-003` | `src/macro/{tg_listener,prefilter,extractor,state_board}.py` |
| **F02** | `US_EQUITY_DATA_SYNC` | 美股正股多周期行情同步、大盘基准与财报日历治理 | 本地 Python（\$0） | 冷启动 / 美股 `1H`·`1D` 收盘 +3s / 每日盘前财报同步 | 本地 Parquet (`1W/1D/1H`)、`earnings_calendar`、`EV-004`/`EV-005` | `src/market/{equity_provider,calendar,parquet_store,router}.py` |
| **F03** | `HTF_SCAN_AND_DRILL` | 两段式多周期几何扫描、`1H` 下钻与多尺度标注绘图 | 本地 Python（\$0） | `1D` 收盘全池扫 / `1H` 候选池巡检 / 突发宏观 / `/analyze` | `BPAStructureSnapshot`、四尺度高清 PNG、候选任务包 `EV-006` | `src/bpa_engine.py`, `src/chart_renderer.py`, `src/scanner.py` |
| **F04** | `PA_KNOWLEDGE_ROUTER` | Al Brooks 无损知识库路由与防偏见正反配对装包 | 本地 Python（\$0） | F03 产出场景指纹 / F08 触发失效复核 | `KnowledgeBundle`（常驻宪法 + 4–6 卡片 + ≤2 组对照图 + 溯源表） | `src/knowledge/router.py`（读取 `knowledge/manifest.yaml`） |
| **F05** | `PURE_PA_VERIFY_LOOP` | 节点 B 纯 PA 洁净室视觉分析与 Layer-3 硬校验熔断循环 | Antigravity 原生（\$0）或外部视觉 API + 本地硬校验 | `EV-006` 候选分析任务 | `FrozenPurePASetup`（冻结只读）或 `NO_TRADE`（含熔断 Trace）`EV-007` | `src/llm_vision.py`, `src/validator.py`, `src/pipeline.py` |
| **F06** | `MACRO_FUSION_DA` | 节点 C 宏观共振融合、`SPY/QQQ` 顺逆风裁定与魔鬼代言人复核 | Antigravity 原生（\$0）或外部推理 API | `EV-007`（仅节点 B 冻结通过后） | 四级裁定 `FinalRecommendation`（含 ≥2 反证 + 影子单）`EV-008` | `src/agents/macro_reviewer.py`, `src/agents/fusion_gate.py` |
| **F07** | `TG_DELIVERY_CMD` | Telegram Bot 开仓建议图文推送、用户交互反馈与运维指令 | 本地 Python Bot（\$0） | `EV-008`/`EV-010`/`EV-012`/`EV-014` / 用户按钮与指令 | `P1`–`P4` Telegram 消息、`EV-009`（已入场/跳过/误判/平仓）、`EV-013` | `src/delivery/{tg_bot,formatter,callbacks,commands}.py` |
| **F08** | `POST_ENTRY_INVALIDATION` | 已入场持仓 0-Token 结构失效持续监控与三级预警 | 本地 Python（\$0，异动时可选复核） | 用户点击 `[✅ 我已入场]` + `1H/1D` 收盘 + 4–5 级突发宏观 + 财报逼近 | 持仓 MHL/MLH 阶梯更新、黄/橙/红结构失效预警 `EV-010` + 标注图 | `src/invalidation_monitor.py`, `src/position_store.py` |
| **F09** | `MFE_MAE_POSTMORTEM` | 轻量化 MFE/MAE 事后追踪、周度归因与知识库演进闭环 | 本地 Python（\$0）+ 周度归因辅助 | 每日收盘 MFE/MAE 结算 / 每周日 UTC 22:00 / `/review` / 离线重放 | `mfe_mae_records`、周度归因报告与待审升级提案 `EV-012` | `src/review/{mfe_mae_tracker,postmortem,replay}.py` |
| **F10** | `PLATFORM_FOUNDATION` | 共通基础设施：EventBus、抽象时钟、SQLite WAL、预算熔断与进程监管 | 本地 Python（\$0） | 系统启停、全模块共通调用、定时健康巡检/90 天清理 | 统一运行时、DB 事务、结构化日志、预算守卫 `EV-014`/`EV-015` | `src/core/{clock,event_bus,config,supervisor}.py`, `src/storage/*`, `src/execution/base.py` |

---

## 4. 外部接口总清单

| 接口ID | 对接外部系统 | 通信协议 / SDK | 方向与权限边界 | 调用功能 | 关键安全与风控约束 |
| :---: | :--- | :--- | :--- | :---: | :--- |
| `IF-EXT-01` | 第三方 Telegram 财经频道 | 公开频道 `HTTPS Web/RSSHub`（主）+ 私有频道 `MTProto (Telethon)`（备） | **严格只读（Read-Only）** | `F01` | 公开频道 0 账号 0 封号风险优先；私有频道仅限独立养号小号、AST 禁写、服从 `FloodWait` |
| `IF-EXT-02` | 官方 Telegram Bot API | HTTPS Long-Polling (`python-telegram-bot >= 21`) | 通知推送 + 管理员指令接收 | `F07` | 仅响应白名单 `TG_ADMIN_CHAT_ID`；Caption `<= 950 字符`；`callback_data <= 64 字节`；经 `TBL-15` 事务发件箱投递 |
| `IF-EXT-03` | 美股行情与财报数据源 | K 线：`Alpaca`（官方免费主）→ `Polygon/TwelveData` → `yfinance`（兜底）；财报：`Finnhub/Nasdaq`（主）→ `yfinance`（兜底） | 只读拉取（Pull） | `F02` | 美东时区换算 UTC；严禁返回未闭合尾柱；双源 `>0.3%` 收盘/极值交叉质量校验 |
| `IF-EXT-04` | 高阶多模态与逻辑推理引擎 | Antigravity 原生订阅（默认 \$0） / `google-genai`·`anthropic`·`openai` 可选插槽 | 结构化推理（Structured Output） | `F01`, `F05`, `F06`, `F08`(可选), `F09` | 强制 Pydantic Schema 约束；XML 防注入沙箱；外部 API 启用每日预算硬熔断 |

---

## 5. 内部事件契约总字典（EventBus）

所有跨功能异步通信必须经由 `F10` 提供的强类型 `EventBus` 完成，所有时间戳强制采用 UTC ISO-8601 格式。

| 事件ID | 物理事件名 `event_type` | 发布方 | 订阅方 | 核心载荷字段 | 幂等去重键 |
| :---: | :--- | :---: | :---: | :--- | :--- |
| `EV-001` | `tg.raw_message` | `F01` (Listener) | `F01` (Prefilter) | `channel_id, message_id, text, published_at_utc, channel_weight` | `(channel_id, message_id)` |
| `EV-002` | `macro.state_updated` | `F01` (StateBoard) | `F06`, `F07` | `board_scope, net_bias, dominant_narrative, updated_at_utc` | `(board_scope, snapshot_version)` |
| `EV-003` | `macro.high_impact` | `F01` (StateBoard) | `F03`, `F08`, `F07` | `macro_event_id, impact_score(4\|5), affected_symbols, direction_by_asset, summary_zh` | `macro_event_id` |
| `EV-004` | `market.candle_closed` | `F02` (Router) | `F03`, `F08`, `F09` | `symbol, timeframe(1H\|1D\|1W), bar_close_utc, close_price, is_rth_close` | `(symbol, timeframe, bar_close_utc)` |
| `EV-005` | `market.earnings_synced` | `F02` (Calendar) | `F03`, `F08` | `symbol, next_earnings_date_et, timing(BMO\|AMC), days_to_earnings` | `(symbol, next_earnings_date_et)` |
| `EV-006` | `scan.candidate_ready` | `F03` (Scanner) | `F04`, `F05` | `job_id, symbol, trigger_stage(STAGE1\|STAGE2), drill_tf, snapshot_path, chart_paths` | `(symbol, drill_tf, bar_close_utc)` |
| `EV-007` | `pa.setup_frozen` | `F05` (Pipeline) | `F06` | `run_id, symbol, frozen_setup_json, validation_summary, card_citations, chart_paths` | `run_id` |
| `EV-008` | `rec.finalized` | `F06` (Fusion) | `F07`, `F09` | `rec_id, run_id, symbol, verdict, suggested_size, da_reasons, chart_paths` | `rec_id` |
| `EV-009` | `user.action_feedback` | `F07` (Callbacks) | `F08`, `F09` | `rec_id, position_id, action(ENTERED\|SKIPPED\|FALSE_SIGNAL\|CLOSED\|HOLD_WATCH\|FALSE_ALERT), custom_price, note` | `callback_query_id` |
| `EV-010` | `position.invalidation_alert` | `F08` (Monitor) | `F07`, `F09` | `alert_id, position_id, symbol, severity(YELLOW\|ORANGE\|RED), inv_rule_id, evidence_zh, card_citations, chart_path` | `(position_id, inv_rule_id, bar_close_utc)` |
| `EV-011` | `position.state_changed` | `F08` (Monitor) | `F07`, `F09` | `position_id, old_status, new_status, current_major_swing, updated_at_utc` | `(position_id, state_seq)` |
| `EV-012` | `review.report_ready` | `F09` (Postmortem) | `F07` | `report_id, period(7D\|30D), summary_md, lesson_count, proposal_ids` | `report_id` |
| `EV-013` | `user.manual_analyze` | `F07` (Commands) | `F02`, `F03` | `request_id, symbol, force_stage2(bool), requested_by_chat_id` | `request_id` |
| `EV-014` | `system.health_alert` | `F10`, `F01`, `F02` | `F07` | `alert_code, service_name, severity(WARN\|CRIT), detail_zh, occurred_at_utc` | `(alert_code, hour_bucket)` |
| `EV-015` | `system.shutdown_requested` | `F10` (Supervisor) | 全部后台服务 | `reason, grace_timeout_sec(15)` | `shutdown_id` |

---

## 6. 数据存储总清单（PostgreSQL 16+ 物理表与文件存储）

### 6.1 PostgreSQL 16+ 物理表清单（`trading_pa` 库 · `SQLAlchemy 2.0 Async + asyncpg`）

| 表ID | 物理表名 | 中文名称 | 主键 (PK) | 生命周期与保留策略 | 归属功能 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| `TBL-01` | `schema_migrations` | 数据库结构版本台账 | `version` | 永久保留 | `F10` |
| `TBL-02` | `tg_raw_messages` | 电报原始消息流水表 | `id` (`BIGSERIAL`) | 保留 90 天滚动清理 | `F01` |
| `TBL-03` | `macro_events` | 结构化宏观事件台账 | `id` (`BIGSERIAL`) | TTL 过期后保留 365 天供复盘 | `F01` |
| `TBL-04` | `macro_state_snapshots` | 美股宏观状态板快照表 | `id` (`BIGSERIAL`) | 最新值 + 历史保留 90 天 | `F01` |
| `TBL-05` | `upcoming_risk_windows` | 重大宏观风险静音窗表 | `id` (`BIGSERIAL`) | 过期后保留 30 天 | `F01` |
| `TBL-06` | `instruments_state` | 标的同步与扫描状态表 | `symbol` | 永久保留 | `F02`, `F03` |
| `TBL-07` | `earnings_calendar` | 美股个股财报日历表 | `(symbol, earnings_date_et)` | 保留近 2 年及未来排期 | `F02` |
| `TBL-08` | `analysis_runs` | 全链路分析 Trace 台账 | `run_id` (`TEXT` ULID) | 永久保留（大附件 90 天清理） | `F03`–`F06` |
| `TBL-09` | `pa_recommendations` | 开仓建议与 VETO 影子单台账 | `rec_id` (`BIGSERIAL`) | 永久保留 | `F06`, `F07`, `F09` |
| `TBL-10` | `tracked_positions` | 已入场持仓结构监控台账 | `position_id` (`BIGSERIAL`) | 永久保留（`ACTIVE`/`CLOSED`/`ARCHIVED`） | `F08` |
| `TBL-11` | `invalidation_alerts` | 结构失效预警推送记录表 | `alert_id` (`BIGSERIAL`) | 永久保留 | `F08`, `F09` |
| `TBL-12` | `mfe_mae_records` | 建议后 5/10/20 交易日双轨 MFE/MAE 统计表 | `(rec_id, horizon_days)` | 永久保留 | `F09` |
| `TBL-13` | `postmortem_lessons` | 复盘归因与规则迭代提案表 | `lesson_id` (`BIGSERIAL`) | 永久保留 | `F09` |
| `TBL-14` | `llm_usage_ledger` | LLM 调用 Token 与费用审计台账 | `id` (`BIGSERIAL`) | 永久保留 | `F10` |
| `TBL-15` | `notification_outbox` | 事务性推送发件箱与持久化幂等防重表 | `outbox_id` (`BIGSERIAL`) | 已发送记录保留 90 天清理 | `F06`–`F10` |

### 6.2 本地文件存储清单

| 存储ID | 路径规范 | 文件格式 | 用途 | 清理与版本策略 |
| :---: | :--- | :--- | :--- | :--- |
| `FS-01` | `data/candles/{symbol}/{tf}.parquet` | Apache Parquet (Snappy) | `1W`(5年) / `1D`(5年) / `1H`(1年) 严格已闭合 OHLCV | 永久滚动追加与去重 |
| `FS-02` | `data/charts/{YYYY-MM-DD}/{run_id}/*.png` | PNG (150 DPI, 无头 Agg) | Macro / Context / Micro / `1H` 下钻 / 失效预警标注图 | 保留 90 天自动清理 |
| `FS-03` | `data/pending_jobs/{job_id}.json` | UTF-8 JSON | 本地 Python 到高阶推理层（Antigravity/LLM）的任务交接包 | 完成后保留 30 天 |
| `FS-04` | `knowledge/{manifest.yaml,cards/*,cases/*}` | YAML / Markdown / PNG | 全书 26 章 112 张原子卡片与 210 张原书图例（只读知识资产） | Git 版本库受控管理 |
| `FS-05` | `config/{watchlist,telegram_channels,risk_guards}.yaml` + `.env` | YAML / Dotenv | 自选股池、电报白名单、风控参数与机密密钥（`.env` 严禁入库） | YAML 入 Git，`.env` 本地隔离 |

---

## 7. 全系统 CRUD 矩阵（功能 × 数据存储）

符号说明：`C`=新增（Create）/ `R`=查询（Read）/ `U`=更新（Update）/ `D`=删除或归档清理（Delete）

| 数据存储 | F01 | F02 | F03 | F04 | F05 | F06 | F07 | F08 | F09 | F10 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `TBL-01` `schema_migrations` | - | - | - | - | - | - | - | - | - | **CRUD** |
| `TBL-02` `tg_raw_messages` | **CRU** | - | - | - | - | - | - | - | R | **D**(90d) |
| `TBL-03` `macro_events` | **CRU** | - | - | - | - | **R** | R | **R** | R | **D**(365d) |
| `TBL-04` `macro_state_snapshots` | **CRU** | - | - | - | - | **R** | R | **R** | R | **D**(90d) |
| `TBL-05` `upcoming_risk_windows` | **CRU** | - | R | - | - | **R** | R | R | - | **D**(30d) |
| `TBL-06` `instruments_state` | - | **CRU** | **RU** | - | - | - | R | R | - | - |
| `TBL-07` `earnings_calendar` | - | **CRU** | **R** | - | **R** | R | R | **R** | - | - |
| `TBL-08` `analysis_runs` | - | - | **C** | **U** | **RU** | **U** | R | R | **R** | - |
| `TBL-09` `pa_recommendations` | - | - | - | - | - | **CR** | **RU** | R | **R** | - |
| `TBL-10` `tracked_positions` | - | - | - | - | - | - | **R** | **CRU** | **R** | - |
| `TBL-11` `invalidation_alerts` | - | - | - | - | - | - | **RU** | **CR** | **R** | - |
| `TBL-12` `mfe_mae_records` | - | - | - | - | - | - | R | - | **CRU** | - |
| `TBL-13` `postmortem_lessons` | - | - | - | - | - | - | **CR** | - | **CRU** | - |
| `TBL-14` `llm_usage_ledger` | C | - | - | - | C | C | R | C(可选) | C(可选) | **CR** |
| `TBL-15` `notification_outbox` | C(P4) | C(P4) | - | - | - | **C(P1)** | **CRU** | **C(P2)** | **C(P3/提醒)** | **CRUD**(租约回收/清理) |
| `FS-01` Parquet OHLCV | - | **CRU** | **R** | - | - | - | - | **R** | **R** | - |
| `FS-02` Charts PNG | - | - | **C** | - | **R** | - | **R** | **C** | R | **D**(90d) |
| `FS-03` Pending Jobs JSON | - | - | **C** | **U** | **RU** | **U** | - | - | - | **D**(30d) |
| `FS-04` Knowledge Base | - | - | - | **R** | **R** | - | R | **R** | R | - |
| `FS-05` Config / `.env` | R | R | R | R | R | R | R | R | R | **R**(启动校验) |

> [!IMPORTANT]
> **上下文隔离的 CRUD 铁证（架构铁律 2）**：上表中，`F05`（节点 B 纯 PA 洁净室）对 `TBL-02`、`TBL-03`、`TBL-04`、`TBL-05`（所有电报与宏观表）的权限全部为 **`-`（物理零访问）**；同时 `F06`（节点 C）无权改写 `TBL-08` 中已冻结的纯 PA 技术价位字段，从而在数据访问层彻底锁死认知隔离边界。

---

## 8. 全系统错误码号段分配表

| 功能ID | 错误码号段 | 典型异常与故障归类 |
| :---: | :--- | :--- |
| `F01` | `ERR-F01-001` ～ `099` | Telethon 鉴权失败、断线、`FloodWait`、SimHash 异常、LLM 抽取超时、Prompt Injection 检测拦截 |
| `F02` | `ERR-F02-001` ～ `099` | 行情数据源连接失败/限流 429、未闭合尾柱混入、K 线缺洞补拉失败、Parquet 文件损坏、财报日历拉取失败 |
| `F03` | `ERR-F03-001` ～ `099` | 历史 K 线根数不足、ATR 为零或 NaN、通道回归发散、跨周期时间未对齐、图表渲染字体或磁盘 I/O 失败 |
| `F04` | `ERR-F04-001` ～ `099` | `manifest.yaml` 解析异常、卡片文件缺失、强制正反配对无可用陷阱卡、原书对照图路径缺失 |
| `F05` | `ERR-F05-001` ～ `099` | 洁净室污染断言违例、视觉推理超时/Schema 校验失败、Layer-3 校验驳回、同错签名即刻熔断、单日预算耗尽 |
| `F06` | `ERR-F06-001` ～ `099` | 冻结纯 PA 产物校验和篡改、宏观状态板陈旧超时、魔鬼代言人反证不足 2 条、重大风险静音窗硬拦截 |
| `F07` | `ERR-F07-001` ～ `099` | 非白名单 ChatID 越权请求、Telegram 发送限流或超长、回调负载损坏/过期、用户并发双击幂等拦截 |
| `F08` | `ERR-F08-001` ～ `099` | 重复绑定同一建议单、非法自定义入场价、结构失效规则计算异常、高频预警风暴防抖抑制 |
| `F09` | `ERR-F09-001` ～ `099` | MFE/MAE 回溯行情区间缺失、除权拆股跳变异常、历史 Trace 快照损坏、离线重放误写生产库拦截 |
| `F10` | `ERR-F10-001` ～ `099` | 配置启动 Fail-Fast 校验失败、PostgreSQL 连接池/迁移异常、EventBus 队列溢出、子协程连续崩溃熔断、预算 100% 熔断 |

---

## 9. V2.2.1 全局架构不变量核对清单

本套 12 册设计书中的每一条处理逻辑均强制遵守以下 7 条架构不变量：

1. **零未来函数（No Look-ahead Bias）**：所有行情同步严格要求 `include_forming=False`；所有 Swing 摆动点仅在右侧确认柱闭合后才进入可见序列。
2. **上下文洁净隔离**：`F05`（节点 B）物理隔离任何电报/新闻文本；`F06`（节点 C）只读冻结后的纯 PA 结论，无权篡改技术参考价位。
3. **写两遍原则（Guide + Check）**：`BPA-NEV-001~008` 与 `STK-NEV-001~003` 同时存在于知识库指导卡与 `src/validator.py` 确定性 Python 校验逻辑中。
4. **验证循环上限 2 轮 + 同错熔断**：节点 B 最多执行 1 次初始生成 + 1 次定向修正；连续出现相同错误签名立即熔断为 `NO_TRADE`。
5. **人工门禁不越权**：系统仅输出多空双向开仓建议与入场后 `INV-LONG/SHORT-001~006` 结构失效纯预警；下单、SL 与 TP 100% 由用户本人自主决策，系统绝不自动平仓、绝不代发自动移保本或自动分批止盈指令。
6. **\$0 额外 API 费优先**：全部确定性数据采集、过滤、几何识别、绘图、校验、失效监控、PostgreSQL 存储与 Bot 推送均在本地免费运行（官方行情采用 Alpaca/Finnhub 免费层，公开电报优先免账号 Web/RSS）；高阶视觉看图与宏观合成默认复用 Antigravity 原生能力，外部 LLM API 仅作可选插槽。
7. **持久化幂等与差异化可靠投递**：全部推送经由 PostgreSQL `TBL-15` 事务性发件箱（`UNIQUE(dedup_key)` + `FOR UPDATE SKIP LOCKED`）防重复与并发竞态；遇到发出后响应超时（`AMBIGUOUS_TIMEOUT`）时，**`P1/P3` 遵循至多一次（防误导重复开仓/刷屏）**，而涉及实盘持仓风控的 **`P2`（结构失效预警）与 `P4`（致命故障）遵循至少一次（宁可重发绝不漏发），重试时自动附带 `（重发 #n）` 醒目标记**。
