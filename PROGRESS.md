# PROGRESS.md — 美股 Al Brooks PA + Telegram 宏观机器人推进记录

## 当前阶段（PA V3.1 Layer-1 确定性底座硬化 & 独立时间外盲标验收中 · `155 passed` · `6 / 6` 架构不变量 PASS）
- **仓库与分支**：GitHub 已更名为 **`Gaaracc/GAARAPA`**（`PUBLIC`）；当前活跃开发分支 **`fix/pa-v31-layer1-hardening`**（未推 `main`，`origin/main` 保持在 `d3e689d` 供本机 Windows 自动拉取）。
- **最新里程碑（2026-12-16 ～ 12-20）**：
  - [x] **Layer-1 确定性底座全面硬化 + 图表可读性重构（已合入 `main` `d3e689d`）**：下线重绘 `LIVE_*` 摆动点、SMA(20) 因果 Wilder ATR + `atr_warmup < 40`、固定 `±0.07` 解耦效率不确定带、`BPA-NEV-003` 中轴滞回带、仅保留未破位有效 `MHL/MLH`、多周期区分色 EMA20（`1H` 蓝 / `1D` 橙 / `1W` 紫）与多/空通道段实绘。
  - [x] **构建 2022–2024 独立时间外防污染盲标集**：`Set A`（20 张纯裸 K+EMA20 图 `A01..A20`）与物理封存 `Set B`（20 份原始 Parquet `B01..B20`），落地 `scripts/eval_holdout_set.py`。
  - [x] **`A01 ~ A05` 首轮试测与两项第一性原理修复（分支 `fix/pa-v31-layer1-hardening` `8f41b5c`）**：修复 `A02`（通用 `TR → 突破通道` 分段 + `PRIOR_TR_BREAKOUT_MM`）与 `A03`（`alt_legs >= 3` 区分真 TR 与 2 腿 V 反 `UNCERTAIN` + 移除脆弱单根影线裁剪），`G5b` 召回 `9/12 → 10/12 (83.3%)`，`G6` 拐点对齐 `1/7 → 3/7 (42.9%)`，`G7` 因果前缀 `5/5 (100%)`。
  - [ ] **下一步**：继续对未接触的 **`A06 ~ A20`** 完成人工盲标（`A06~A10` 起步）→ 完整 A 批评估 → 封存 `Set B` 一次性终验 → 解锁 V3.0 AI Pass-1 / Pass-2（M4/M5）。
- **产品定稿（V2.2.1 生产加固版）**：纯美股正股 + 核心指数期货（`ES=F / NQ=F` + 自选美股池 + `^VIX`）；`1W/1D→1H` 两段式下钻；官方行情主源 `Alpaca SIP` + `Finnhub/yfinance`；公开电报免账号 `t.me/s/` 优先；PostgreSQL 16+（E 盘原生）；`TBL-15` 事务发件箱；双轨反推 MFE/MAE；\$0 额外 API 费优先。
- **诚实理解度评分**：**`100.0%`**（`85%` 全书 26 章无损建卡 + `5%` 18 股真实 `Alpaca SIP` 实盘参数校准 + `10%` 10 题未见过真实美股历史盲测与多模态实图复核通关，详见 [docs/us_equity_calibration_and_blind10_report.md](docs/us_equity_calibration_and_blind10_report.md)）。

## 已完成里程碑
- [x] **POC-1 验证闭环**：Layer-1 几何引擎、三尺度绘图、Layer-3 硬校验、10/10 单测、10 题黄金基准 `GO (100%)`，以及 10 日真实 BTC 零 API 盲测审计（[docs/blind_btc_10_audit.md](docs/blind_btc_10_audit.md)）。
- [x] **全书 26 章无损知识库蒸馏（`FULL_BOOK_AUDIT_PASSED`）**：112 张原子卡片 + 210 组高清原图案例 + [knowledge/manifest.yaml](knowledge/manifest.yaml) + 94 条 `CODE-*` 清单 + 4 个操作流 SOP Skill。
- [x] **V2.2.1 全套工程规格书（13 册全审计通过）**：[docs/specs/00_README_SPEC_INDEX.md](docs/specs/00_README_SPEC_INDEX.md) + [01_BUSINESS_FLOW_DESIGN.md](docs/specs/01_BUSINESS_FLOW_DESIGN.md)（11 张泳道图）+ [02_EXECUTION_WORK_PLAN.md](docs/specs/02_EXECUTION_WORK_PLAN.md)（28 项 WBS）+ `detail/DD_F01..F10.md` 10 册编码级详细设计书。
- [x] **Phase 0（`W0-01` ～ `W0-04`）工程底座代码落地与单测全绿（`19 passed`）**：
  - [x] `W0-01`：`git init`、`.gitignore`、`pyproject.toml`（22 个核心包 `uv sync` 就绪）、`.env.example`、`config/{watchlist,telegram_channels,risk_guards}.yaml`（全部数据/缓存指向 E 盘）、`scripts/setup_postgres_e_drive.ps1` + `scripts/init_pg_roles.sql` + `docker-compose.yml`。
  - [x] `W0-02`：`src/core/{clock,config,logging}.py`（Seam 1 抽象时钟、Fail-Fast 配置强校验 `ERR-F10-001`、单行 JSON 日志自动脱敏）。
  - [x] `W0-03`：`src/storage/migrations/001_init_v221_core_tables.sql`（PG16 全库 15 张表 `TBL-01`–`TBL-15` 含唯一防重与 GIN 索引）、`database.py`（SHA256 防篡改迁移器）、`repositories.py`（Seam 4 PG + 内存仓储）。
  - [x] `W0-04`：`src/core/{events,event_bus,budget,supervisor}.py`（`EV-001`–`EV-015`、500 队列背压隔离、80%/100% 预算熔断、崩溃熔断 + 15s 优雅停机 + `TBL-15` 30s 租约回收）与 `src/execution/base.py`（Seam 5 禁单空壳）。

- [x] **本机 E 盘 PostgreSQL 16.16 实装与实库迁移验收（`REAL_PG16_VERIFICATION_ALL_PASSED`）**：`E:\PostgreSQL\16` 运行中、`trading_pa` 强制 UTC 时区、`001` 迁移幂等建齐 15 表（`TBL-01`–`TBL-15`）、实库 `TBL-15` `UNIQUE(dedup_key)` + `FOR UPDATE SKIP LOCKED` + 差异化租约回收通过、`pa_readonly` 写拦截（SQLSTATE `25006`）通过；`19/19` 单测零警告全绿。

- [x] **Phase 1 行情层（`W1-01` & `W1-02`）实盘落地与全量验收（`25 passed`）**：
  - [x] `W1-01`：[src/market/calendar.py](src/market/calendar.py)（NYSE 任意年份节假日、13:00 ET 半日市、EDT/EST 夏冬令时精确换算、交易日财报倒计时）+ [src/market/parquet_store.py](src/market/parquet_store.py)（原子写盘、零未来函数未闭合 K 线剔除、拆股 `>0.5%` 跳变检测与 `.corrupt` 自愈）。
  - [x] `W1-02`：[src/market/equity_provider.py](src/market/equity_provider.py) & [src/market/router.py](src/market/router.py)（`Alpaca SIP` 合并盘口主源 + `yfinance` 兜底/`^VIX`/财报 + `F02-P10` 双源质检）；实测成功捕获 `IEX` 盘口 `QQQ 1D` 高点缺失 `0.766%` 并自动升级为 `SIP` 源（`SPY/QQQ` 误差双双 **`0.00%`**）；19 标的 × 3 周期共 **57 份 Parquet** 落盘 E 盘，PG16 `TBL-06` 19/19 `HEALTHY`、`TBL-07` 311 条财报记录入库。

- [x] **Phase 1 PA 引擎、路由与校验闭环（`W1-03` ～ `W1-07`）全部完工并实盘验收（`32 passed` + POC-1 `10/10` + 理解度 `100.0%`）**：
  - [x] `W1-03`：升级 [src/schemas.py](src/schemas.py)（新增 `HTFAnchors` / `PurePASetupV22` / `FrozenPurePASetup` + SHA256）与 [src/bpa_engine.py](src/bpa_engine.py)（编译 P0 核心 28+ 条 `CODE-*` 确定性规则：`50%/61.8% PB`、`20+` 根 Endless PB、四类缺口与高潮、`MHL/MLH` 主次摆动、不确定通道强制默认窄通道、`Micro Channel`、`Stairs`、`TTR`、`Final Flag`、`active_flags`）。
  - [x] `W1-04`：落地 [src/scanner.py](src/scanner.py)（Stage-1 财报/陷阱 0-Token 短路 → Stage-2 `1H` 精细下钻 + PG16 `uq_analysis_runs_auto_dedup` 幂等锁）与升级 [src/chart_renderer.py](src/chart_renderer.py)（四尺度 150 DPI 渲染，含 `UI-IMG-04` `1H` 叠加 `1D` 投影锚点图）。
  - [x] `W1-05`：落地 [src/knowledge/router.py](src/knowledge/router.py)（0-Token 确定性加权路由、三模式硬隔离、防确认偏见强制陷阱配对、`<= 2` 视觉对照图与保护性预算裁切，实测均值 `6.84 ms`）。
  - [x] `W1-06`：升级 [src/validator.py](src/validator.py)（全量 20 条硬校验规则含 `STK-NEV-001/002`、`CROSS-TF-001`、卡片页码验真）与 [src/pipeline.py](src/pipeline.py)（洁净室防火墙 `ERR-F05-001` + SHA256 深度冻结 + `EV-007`）。
  - [x] `W1-07`：完成 18 股真实 `Alpaca SIP` 实盘参数校准（全池 `545 ms` / 单股 `4.41 ms`）与 10 题未见过真实美股零未来函数盲测及实图复核（[docs/us_equity_calibration_and_blind10_report.md](docs/us_equity_calibration_and_blind10_report.md)）。

- [x] **Phase 2 零风控分级电报采集、美股宏观状态板与节点 C 融合（`W2-01` ～ `W2-05`）全部完工并实库验收（`50 passed` + `POC2_GATE=GO` + `PHASE2_REAL_PG16_VERIFICATION_ALL_PASSED`）**：
  - [x] `W2-01`：落地 [src/macro/models.py](src/macro/models.py)、[src/macro/sources/base.py](src/macro/sources/base.py)、[src/macro/sources/public_web_adapter.py](src/macro/sources/public_web_adapter.py)（免账号 `t.me/s/` + RSSHub + ETag + 翻页回溯）与 [src/macro/tg_listener.py](src/macro/tg_listener.py)（可选严格只读 Telethon、`FloodWait + 2s`、`ERR-F01-001` 吊销熔断、AST 源码零写 API 断言全绿）；完成用户提供的 6 个公开美股/宏观频道实测直连分级配置（[config/telegram_channels.yaml](config/telegram_channels.yaml)）。
  - [x] `W2-02` & `W2-03`：落地 [src/macro/store.py](src/macro/store.py)（PG16 `TBL-02..05` 仓储）、[src/macro/prefilter.py](src/macro/prefilter.py)（三级 0-Token 漏斗：繁简归一/`#` 剥离 + 4h 滑窗 `SHA256 + 64-bit 有符号 SimHash<=6 + 数值实体签名` 跨台共振升权 + 时钟令牌桶与硬宏观词紧急配额）、[src/macro/extractor.py](src/macro/extractor.py)（XML 防注入沙箱 + 静态拦截 `ERR-F01-006` + `\$0` 繁简英三语美股抽取与前后时区静音窗解析）与 [src/macro/state_board.py](src/macro/state_board.py)（`MacroStateBoard` 增量合成、风险静音窗 `TBL-05`、`EV-002/003` 与 10 分钟 TTL 衰减）。
  - [x] `W2-04`（`POC-2`）：使用用户 6 个真实频道抓取的 **311 条**实时消息离线重放（[scripts/run_poc2_macro_replay.py](scripts/run_poc2_macro_replay.py)，报告 [docs/poc2_macro_replay_report.md](docs/poc2_macro_replay_report.md)）达成 **`GO`**：0-Token 降噪率 **`79.42%`**（高权压缩率 `84.57%`）、均值预筛延迟 **`0.613 ms`**（P95 `1.499 ms`）、Prompt Injection 探针 **`2/2` 拦截（0 穿透）**，终点状态板精准捕捉美股核心 PCE 3.3% / 纳指半导体抛售 `RISK_OFF`。
  - [x] `W2-05`（`F06`）：落地 [src/agents/models.py](src/agents/models.py)、[src/agents/store.py](src/agents/store.py)（PG16 单事务原子写 `TBL-09` + 更新 `TBL-08` + 入队 `TBL-15`）、[src/agents/fusion_gate.py](src/agents/fusion_gate.py)（SHA256 防篡改验签 `ERR-F06-001`、`VAL-009` 静音窗 0-Token 硬 `VETO`、`STK-NEV-003` 大盘对称逆风代码覆写、魔鬼代言人 `>=2` 条后置守卫、IoU `>0.70` 重叠去重）与 [src/agents/macro_reviewer.py](src/agents/macro_reviewer.py)（独立节点 C + `VETO` 影子单落库）；本机 E 盘 PG16 实库端到端验收通过（[scripts/verify_phase2_pg16.py](scripts/verify_phase2_pg16.py)）。

- [x] **Phase 3 事务发件箱可靠推送、Bot 交互、12 条持仓失效监控与 P1 规则编译（`W3-01` ～ `W3-04`）全部完工并实库验收（`68 passed` 零警告 + `PHASE3_REAL_PG16_VERIFICATION_ALL_PASSED` + POC-1 `10/10` 零退化）**：
  - [x] `W3-01`（`F07` 排版与发件箱）：落地 [src/delivery/formatter.py](src/delivery/formatter.py)（`P1`–`P4` 安全 HTML 排版、`<=950` 字符自动拆续接消息、`P2/P4` 超时重试强制前置 `（重发 #n）`、`<=64B` 紧凑回调编解码与禁自动下单文案守卫）与 [src/delivery/outbox_dispatcher.py](src/delivery/outbox_dispatcher.py)（PG16 `FOR UPDATE SKIP LOCKED` 抢占、`/mute` 静音控制与 `P2-RED`/`P4-CRIT` 强制穿透、`AT_MOST_ONCE` 遇 `ReadTimeout` 停发 `AMBIGUOUS_TIMEOUT` vs `AT_LEAST_ONCE` 自动带重发标记重试并回填 `tg_message_id`）。
  - [x] `W3-02`（`F07` 回调与指令）：落地 [src/delivery/callbacks.py](src/delivery/callbacks.py)（`@admin_only` 白名单静默拦截 `ERR-F07-002`、防双击幂等、按钮锁定态、24h 上下文回复捕获自定义成交价 `ERR-F07-005` 与误判/误报备注写入 `TBL-13`）、[src/delivery/commands.py](src/delivery/commands.py)（全部 8 条管理员指令 `/macro`, `/analyze`, `/positions`, `/review`, `/mute`, `/health`, `/watchlist`, `/log`）与 [src/delivery/tg_bot.py](src/delivery/tg_bot.py)（`python-telegram-bot >= 21` 写端网关）。
  - [x] `W3-03`（`F08` 持仓失效监控）：落地 [src/position_store.py](src/position_store.py)（PG16 `TBL-10/11` + 原子入队 `TBL-15 P2`、`UNIQUE(rec_id)` 防重绑定、自定义成交价 `±10%` 校验 `ERR-F08-002` 严禁改失效位）、[src/invalidation_monitor.py](src/invalidation_monitor.py)（单向阶梯 `MHL/MLH` 动态追踪、12 条 `INV-LONG/SHORT-001~006` 0-Token 判据、首次洗盘甄别、4h 防抖与升级穿透、`EV-003` 宏观与 `EV-005` 财报红警、20 持仓 `<150ms` SLA）及 `UI-IMG-05` 失效标注图（[src/chart_renderer.py](src/chart_renderer.py)）。
  - [x] `W3-04`（P1 批 `CODE-*` 编译）：在 [src/bpa_engine.py](src/bpa_engine.py) 与 [src/validator.py](src/validator.py) 中编译 P1 增强规则（含实盘盲测复盘的 `CODE-16-02 / CARD-16-01` `TSLA` 通道过冲卖出/买入真空硬拦截、`Give-up 3-Bar` + MM、`Surprise Bar` 五型分类、弱突破长影拦截 `CODE-15-05`、强趋势楔形拦截 `CODE-14-03`、微通道首次破位 `CODE-17-02`、`50%PB+EMA20` 共振 `CODE-22-04` 与开盘区间窗 `CODE-48-01/03`）；实库 PG16 验证（[scripts/verify_phase3_pg16.py](scripts/verify_phase3_pg16.py)）与 POC-1 `10/10` 均 100% 通过。

- [x] **Phase 4 双轨 MFE/MAE、复盘演进闭环、整机装配与 6 项混沌演练（`W4-01` ～ `W4-04`）全部完工并实库验收（`85 passed` 零警告 + `PHASE4_REAL_PG16_VERIFICATION_ALL_PASSED` + `GO`）**：
  - [x] `W4-01`（`F09` 双轨 MFE/MAE）：落地 [src/review/models.py](src/review/models.py)、[src/review/store.py](src/review/store.py)（PG16 `TBL-09/11/12/13/15` + 内存仓储）与 [src/review/mfe_mae_tracker.py](src/review/mfe_mae_tracker.py)（Track A `1H` 行情客观反推入场四态机 `INFERRED_FILLED/MISSED_RUNAWAY/FRONT_INVALIDATED/EXPIRED`；Track B 严禁混算 `UNRESPONDED`/`SKIPPED` 且 2h 漏点单行静默提醒至多 1 次并带 `[✅ 补记已入场]`/`[⏭️ 确认未跟]` 按钮；每日 5/10/20 日复权 MFE/MAE、保守优先 `reached_2r_before_1r_loss` 与 `alert_saved_r` 避险量化，50 单 3 窗口结算 `< 500ms` SLA 达标）。
  - [x] `W4-02`（`F09` 周度归因与只读重放）：落地 [src/review/postmortem.py](src/review/postmortem.py)（4 维度双轨聚合、`VETO` 影子单 Alpha 对比、连续 `>=5` 单负期望漂移标黄、4 类异常样本自动四层归因写入 `TBL-13 PENDING_REVIEW` + 原子入 `TBL-15 P3` + `EV-012`）与 [tools/replay_run.py](tools/replay_run.py)（强制 `DATABASE_RO_URL`/`pa_readonly` 物理只读防写 `ERR-F09-004` + `NullTelegramTransport` 禁推 + 90 天缺图自动降级 `ERR-F09-003` 输出结构化前后 Diff）。
  - [x] `W4-03`（全链路总装与 E2E）：落地 [src/main.py](src/main.py)（`TradingBotApplication` 通过 `ServiceSupervisor` 统一监管全部 8 大常驻协程服务 + Seam 5 `DisabledExecutionGateway` + `--check-only` 启动自检 + 15s 4 阶段优雅停机）、完整容器编排 [docker-compose.yml](docker-compose.yml) / [Dockerfile](Dockerfile) / PG16 E 盘备份脚本 [scripts/backup_pg16.ps1](scripts/backup_pg16.ps1) 与端到端全链路集成测试 [tests/integration/test_e2e_pipeline.py](tests/integration/test_e2e_pipeline.py)（从电报 `EV-001` 到 `P1`、点入场、`F08` 红警穿透 `/mute`、到 `F09` MFE/MAE 与 `P3` 周报一次跑通）。
  - [x] `W4-04`（6 项生产混沌演练）：落地 [tests/integration/test_chaos_drills.py](tests/integration/test_chaos_drills.py)、实库验真脚本 [scripts/verify_phase4_pg16.py](scripts/verify_phase4_pg16.py) 与验收报告 [docs/chaos_drill_report.md](docs/chaos_drill_report.md)（Alpaca 429 降级、双源 `0.5%` 价差 `ERR-F02-007`、`ReadTimeout` `P1` 停发 vs `P2` 带 `（重发 #1）` 重试、消费者强杀重启与 30s 租约回收、100% 预算熔断下 0-Token `F08` 照常运行、`SIGINT` 15s 优雅停机 6/6 全绿）。

- [x] **实盘试用 UX 升级 & Route-1 后台 AI 持续滚动宏观引擎（`87 passed` + PG16 `002` 增量迁移 + 真实 Gemini 端到端通关）**：
  - [x] 落地 [src/macro/gemini_macro_ai.py](src/macro/gemini_macro_ai.py)（0-Token 美股候选前置闸门防 RPM 浪费 + XML 沙箱 `GeminiMacroExtractor` + `GeminiMacroBoardSynthesizer` 24/7 增量滚动宏观策略师，使用 `google-genai` Interactions API，受 `BudgetGuard` 与 `TBL-14` 计费监管并支持 503 自动多模型回退）与 [src/storage/migrations/002_macro_board_analysis_meta.sql](src/storage/migrations/002_macro_board_analysis_meta.sql)。
  - [x] 升级 [src/main.py](src/main.py)、[src/delivery/commands.py](src/delivery/commands.py) 与 [src/delivery/tg_bot.py](src/delivery/tg_bot.py)：后台防抖批合并滚动重算宏观快照、`/macro` 全新交易员研判卡片（含精确发布时间、来源频道、核心宏观观点、较上一版变化、板块传导逻辑与 PA 交易提示）、新增 `/macro now` 即时全频道拉取+AI 现场重评，并补全 `/analyze` 别名解析、全路径中文响应与日志脱敏。

- [x] **实盘生产化深度升级（2026-12-02 ～ 12-05，`98 passed`）**：
  - [x] **100% 批量过大脑宏观引擎（废除关键词白名单）**：[src/macro/gemini_macro_ai.py](src/macro/gemini_macro_ai.py) + [src/macro/state_board.py](src/macro/state_board.py) + [src/main.py](src/main.py) 落地 `extract_batch`（1.2s 微批聚合，≤10 条/次直通 Gemini），叠加 [src/macro/scoring.py](src/macro/scoring.py) 定量总分 `[-10,+10]`、板块分 `[-5,+5]`、滞回防抖、去重前置（80 条窗口）与时间半衰期排序。
  - [x] **宏观边际美联储鹰鸽指数 + 3 个月领先滞后因子**：[src/macro/sources/ocmacro_fed_client.py](src/macro/sources/ocmacro_fed_client.py) 接入官方免费 JSON（署名 `来源：宏观边际`），自动计算 `3个月前水位 / Δ3M 斜率 / 3月峰谷 / 滞后传导窗口` 并融入联储评分与 Node-C 提示。
  - [x] **Friday 风格多模态 PA 看图与 112 卡实盘问答引擎**：[src/pa_assistant.py](src/pa_assistant.py) 落地 `/analyze`（含 `CONDITIONAL` 条件埋伏态与 1 轮自修复）、`/scan` Top 5、直接传图看图/复盘、直接文字/`/ask` 实盘精答、`/watchlist add|remove` 持久化与 `E:\WORK\PriceAction\data\logs\pa_card_audit.jsonl` 后端审计解耦。
  - [x] **实时行情同步、时区换算与稳定性修复**：补齐过期 `1W/1D/1H` 自动同步、短连接 `genai.Client` 消除假死、中文频道正文“北京时间”准确转 `Asia/Tokyo (JST)`、修复 `f08_invalidation_monitor` 财报同步方法名拼写与异常隔离。

- [x] **PA 读图引擎 V3.1 演进 — M1（确定性底座 + 协议冻结）& M2（Layer 0/1A 确定性计算事实层 + 三级知识路由）& M3（独立几何裁判 + 两阶段严格隔离 + 三段缓存与审计）全部完工（`136 passed` + `6/6` 不变量审计全绿）**：
  - [x] **M1 (`bab287a`)**：彻底剥离旧自由价格坐标原型；冻结零价格协议 [src/chart_protocol.py](src/chart_protocol.py)（`StandardizedBarWindow`、`pa_annotation_v1`、`PASS/REJECT/INCONCLUSIVE` 三态与 11 个 `ReasonCode`）。
  - [x] **M2 (`2fc93b7`)**：落地 [src/objective_facts.py](src/objective_facts.py)（Layer 0 严格已收盘 `B-N..B0` + Tick 归一化 SHA-256 哈希 + 完整数据源/合约/换月口径元信息；Layer 1A `Deterministic Facts`：`PDH/PDL/PDO/PDC`、分周期隔离 OR、`OPEN/TOUCHED/FILLED` 三态缺口、CME 季月换月警示、`ATR/ADR` 与同价位双源合并防挤出）；升级 [src/knowledge/router.py](src/knowledge/router.py)（三级检索：常驻核心规则 + 全 112 卡动态检索含 0 匹配 `NO_MATCH` 与动态扩容 + 形态概念关联图补充检索与 4 态 `coverage_status`）；贯通 [src/scanner.py](src/scanner.py)、[src/chart_renderer.py](src/chart_renderer.py)、[src/pa_assistant.py](src/pa_assistant.py) 与 [src/main.py](src/main.py)。
  - [x] **M3**：落地 [src/structure_verifier.py](src/structure_verifier.py)（独立纯 Python 几何裁判，首批开放 `micro_double_top`、`micro_double_bottom`、`trendline` 区分 `validated_trendline` vs `candidate_trendline`，含极值簇 Pivot Cluster 唯一解、ATR 吸附跳变上限、显著性去噪与图文方向一致性仲裁）、[src/annotation_cache.py](src/annotation_cache.py)（Pass-1 / Verifier / Pass-2 三段独立版本哈希缓存、`--fresh` 保留历史归档与全量 `pa_annotation_audit.jsonl`）、[src/chart_protocol.py](src/chart_protocol.py)（`VerifiedStructureRegistry` 5 项校验 + 正文反复活拦截），以及 [src/pa_assistant.py](src/pa_assistant.py) / [src/chart_renderer.py](src/chart_renderer.py) / [src/main.py](src/main.py)（严格仅限手动 `/analyze` 的两阶段物理隔离、`PA_PASS2_VISION_MODE=data_only` 默认关图反复活、Pass-1 超时/503 无缝降级 `1A+1B` 确定性成品图）。

## 下一步执行路线（严格按 `SPEC-002` 与 `PA V3.1` 路线）
- [ ] **PA V3.1 M4（ES/NQ 历史样本校准与独立验收评估）**：导出按行情事件/交易日严格隔离的 `dev_calibration` 与 `holdout_eval` 样本包（含困难负例）与一键离线评估脚本，按形态单独统计 `TP / FP / FN / Precision / Recall` 与置信下限，校准参数后再逐类扩展 B/C 类形态。
- [ ] **PA V3.1 M5（Shadow Mode 影子运行 → 单类白名单灰度开放自动扫描）**：默认 `PA_AUTO_SCAN_VERIFIED_TYPES=[]` 保持 7×24 纯确定性图层，达标后再按影子运行 + 自动回滚护栏逐步开放。
- [ ] **Phase 5（`W5-01` ～ `W5-04`）— 24/7 实盘试运行与复盘调优**：持续观察美股实盘周期中的 `/macro`、`/scan`、`/analyze` 与持仓结构失效预警表现，并完成首期周日双轨 MFE/MAE 复盘验收。

## 待处理技术债 / Backlog（已记录，按需排期）
- [ ] **Gemini API `503 high demand` & `gemini-4-hydrogen` 每日 20 次 `429` 弹性优化**（2026-12-08 实盘日志定位）：
  - **现象**：美股盘中 Google `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` 间歇性 `503 service_unavailable`，导致宏观面板 `board_synth`（20s 防抖，几小时跑 90 版）把 `gemini-4-hydrogen` 免费版 20 次/日配额提前烧光，后续 16h 持续撞 `429`，并波及部分股票 PA 看图与 `ERR-F01-005` 告警。
  - **待落地 4 项方案**：① 进程内共享模型 429 冷却表 + 将 `gemini-4-hydrogen` 专留给 PA 看图（不让 `board_synth` 消耗）；② 针对 503/超时增加指数退避交错重试（`1.5s→3.0s→4.5s`）并放宽超时；③ `macro_synthesis_debounce_sec` 默认 `20s→90s` 节流；④ `ERR-F01-005` 附带具体原因摘要与阶梯防刷屏（5/15/30 次）并静默 `yfinance` `Pandas4Warning`。

