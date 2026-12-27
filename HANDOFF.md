# HANDOFF.md — 新会话无缝交接记忆包

> 遵循「记忆落盘（Memory on Disk）」原则：在新窗口打开本项目时，Agent 只需阅读本文件与 [PROGRESS.md](PROGRESS.md) 即可 100% 继承先前全部架构决策、实测经验、环境状态、知识库进度与全套设计文档路径，无需重复背景。

---

## 零、当前活跃任务交接（2026-12-27 · 图表全英文精简、半透明 GAP、因果 TR 修复与头肩双目标 `MM1/MM2` 合入 `main` 上线）

### 0.1 仓库与分支状态（新会话第一时间核对）
- **GitHub 仓库已更名并转公开**：`Gaaracc/GAARAPA`（`PUBLIC`，`https://github.com/Gaaracc/GAARAPA`，原名 `Gaaracc/PriceAction`）。
- **当前分支与上线状态**：
  - `feat/chart-en-mm-ruler` 的全部图表与 Layer-1 MM/TR 升级（纯英文无价格标签、3 根 K 线宽 `0/0.5/1` MM 标尺、头肩双目标天蓝 `MM1 (RS→NL)` + 梅紫 `MM2 (H→NL)`、同向活跃形态优先压制缺口 MM、纯半透明 GAP 阴影块、因果冻结 TR 二次访问裁剪根因修复、Engine/AI/Scanner/Chart 四端 `measured_moves` 统一、`RENDERER_VERSION=renderer_v3.2.0` 缓存刷新）已获用户明确确认，通过 `192/192` 全量测试与 POC-1 `GO`，**Fast-Forward 合入 `main` 并推送 `origin/main` 上线**。
  - 本机 Windows `scripts/auto_run_windows.ps1` 每 60 秒自动拉取 `origin/main` 并重启 Telegram Bot，本轮改动零新增依赖、零触动 `config/watchlist.yaml`，可平滑热更新（Pass-2 缓存因 `RENDERER_VERSION` 升至 `v3.2.0` 自动刷新）。
  - **后续新改动仍严格在独立特性分支开发，未经用户明确指令禁止直接推送 `main`**。
- **基准行情关注**：`SPY/QQQ` 已按用户要求改为期货 `ES=F / NQ=F`。
- **暂缓事项（已记下勿主动改）**：Gemini `503` 高负载触发 `ERR-F01-005` 告警降噪问题用户已明确暂缓；公开仓 `Set B` 按用户决定保留不删（仍严禁代码接触）。

### 0.2 不可违背的科学防污染与工程铁律
1. **严格隔离封存样本（零泄漏）**：
   - `data/holdout_v2/` 下已完整冻结 2022–2024 独立时间外样本：**Set A（20 张裸图 `A01..A20`）** 与 **物理封存 Set B（20 份原始 Parquet `B01..B20`）**（用户明确决定保留不删）。
   - **绝对禁止**对封存 **`Set B` (`B01..B20`)** 运行 `analyze_bpa_structure`、渲染标注图或查看任何代码输出！
   - `scripts/eval_holdout_set.py` 已内置硬过滤：只加载 `data/holdout_v2/set_a_human_labels.yaml` 中 `acceptable_cycles` 非空的样本。
2. **诚实统计与单测纪律**：所有翻转率/命中率必须同时报 **分子/分母 + Wilson 95% CI**，严格区分改码前纯 OOS 成绩与改码后回归成绩；禁止针对个例写特判代码；所有新增阈值必须进入 `EngineThresholds`；`structural_overlays`（含三角形与单边 `SWING_TRENDLINE`）与 `horizontal_key_levels`（Stage 3 裁决 `FAIL` → 永久 Fail-Closed）严禁进入 `to_compact_prompt_dict()`。

### 0.3 已完成进展（已合入 `main` 上线 · `185 passed` + Stage 1/2 全落地 + Stage 3 100 股 × 13 年回测完结：`FAIL` → Fail-Closed）
- **已完成人工盲标并冻结**：**`Set A` 全部 `20 / 20`（`A01 ~ A20`）** 已冻结提交在 `data/holdout_v2/set_a_human_labels.yaml`（`4cefba4`）；封存 **`Set B` (`B01 ~ B20`)** 仍保持 100% 零接触。
- **两批改码前零改码纯 OOS 真实泛化成绩（历史留档）**：
  - **`A11 ~ A15` 纯 OOS（基于 `61fd29d`，n=5）**：`G4 Coverage 3/5 (60.0%)`、`G4 In-Coverage Hit 3/3 (100.0%)`、`G5b 14/15 (93.3%)`、`G6 ±4 9/14 (64.3%)`、`G7 5/5 (100.0%)`。
  - **`A16 ~ A20` 纯 OOS（基于 `5340e0e`，n=5，严格零改码）**：`G4 Coverage 4/5 (80.0%) [37.6%,96.4%]`、`G4 In-Coverage Hit 2/4 (50.0%) [15.0%,85.0%]`（同向族一致 `3/4 = 75.0%`）、`G5b 12/14 (85.7%) [60.1%,96.0%]`、`G6 ±4 9/17 (52.9%)`（8 个 0 根命中）、`G7 5/5 (100.0%)`。
- **Stage 1 因果冻结边界加固（已完成并验证）**：
  1. 不依赖 `segments[-2]` 的逐根因果冻结追踪（`track_causal_tr_freeze`）：覆盖突破第 4～19 根转通道保持冻结、假突破回区间沿用旧边界、直接反向砸穿即刻翻边，以及超 `tr_freeze_max_bars` 到期后标记 `has_valid_tr_range = False` 让区间位置规则跳过并交由通道追单守卫接管（`65e91c6`、`d2410e0`）。
  2. `CODE-46-02` 按 `active_channel` 自身高度计算（[`src/validator.py`](src/validator.py)）；旧版关键位立即撤出 AI 输入。
- **Stage 2 反应验真关键位五态机（`ccfd6d7` · `185 passed` · AI 隔离）**：
  - 按预注册规格书 [docs/specs/KEY_LEVEL_STATE_MACHINE_AND_BACKTEST_SPEC.md](docs/specs/KEY_LEVEL_STATE_MACHINE_AND_BACKTEST_SPEC.md)（Section 2.3 修订于 `4494d41`）落地五态机（`BROKEN / REACTED / TOUCHING / APPROACHING / IDLE`）、历史 `R_min × ATR` 有效反应、严格三步互换（`established_side` 状态防重复翻边）、`B0` 量化信号 K 收盘触发（含 `B-1` 强突破隔离防误判 2-bar reversal）及图表分层样式；`horizontal_key_levels` 严格保持移出 `to_compact_prompt_dict()`。
- **Stage 3 预注册对照回测（100 只美股/ETF × 13 年 · `scripts/eval_key_level_baselines.py` · 裁决 `FAIL`）**：
  - 完整报告已归档至 [`docs/stage3_key_level_backtest_report.md`](docs/stage3_key_level_backtest_report.md)。
  - `Dev (2014–2020)` 锁定默认 `R_min = 1.0`；冻结 `Acceptance (2021–2025)` 主口径 `PRIMARY_CLOSE` 实测：
    - **Gate 1（效能）PASS**：`1R: T_MAIN=12,872 / C_RAND=4,840`，`2R: T_MAIN=11,370 / C_RAND=4,588`（0 扩展股）。
    - **Gate 2A（相对同规则随机位）FAIL**：`1R` 关键位组 `48.68% (E=-0.0674)` 反被随机位 `50.31% (E=-0.0348)` 显著跑赢（`Δp=-1.63%`，月度块 Boot 95% CI `[-2.99%, -0.32%]`；`ΔE[R]=-0.0327`，Boot `[-0.0595, -0.0067]`）；`2R` `32.57% (-0.0298)` vs `33.02% (-0.0097)`（`Δp=-0.45%`）。
    - **Gate 2B（绝对正期望 `E[R] > 0`）FAIL**：在 `Dev / Acceptance / Pure 2026` 全部 3 时段 × `PRIMARY_CLOSE / NEXT_OPEN / NEXT_STOP_BO` 全部 3 口径 × `T_MAIN / T_FLIP / T_ALL` 全部子组中，所有净 `E[R]` 均为负（`-0.02 R` 至 `-0.08 R`）。
  - **Fail-Closed 执行结论**：`horizontal_key_levels` **永久保持移出 AI 输入**（仅作人工看图视觉参考），且严禁在 `2021–2025` 回炉调参。
- **全量回归与自动化验收**：
  - **`Set A (A01 ~ A20, n=20)` 回归零退化**：`G4 Coverage 16/20 (80.0%)`、`G4 In-Coverage Hit 13/16 (81.2%)`、`G4 Overall Hit 14/20 (70.0%)`、`G5b Recall 52/54 (96.3%)`、`G7 Causal 20/20 (100.0%)`。
  - **全套自动化验收**：`uv run pytest -q` **`185 passed`** · POC-1 离线 **`GO (PASSED)`** · 知识库 **`FULL_BOOK_AUDIT_PASSED`**。

### 0.4 新会话直接接着干的下一步
1. **实盘观察新版 Layer-1 出图与 Telegram `/analyze`、`/scan` 表现**：确认本机 `auto_run_windows.ps1` 自动拉取新版 `main` 后的出图清晰度与结构判别效果。
2. **解锁 PA V3.1 AI Pass-1 / Pass-2（M4/M5）**：Layer-1 确定性底座已定版上线 `main`，后续可开启新分支推进 M4（ES/NQ 历史样本校准与独立评估）与 M5（Shadow Mode 灰度验证）。
3. **可选后续**：按用户需要安排 Gemini 503/429 冷却表优化或调整图面参考线显示开关。

---

## 一、已拍板的核心产品与生产加固基线（V2.2.1 定稿）

1. **目标市场与自选股池（[config/watchlist.yaml](config/watchlist.yaml)）**：
   - 纯美股正股 + 核心 ETF（共 **18 只** + `^VIX` 基准）：`SPY, QQQ, SMH, NVDA, AMD, AVGO, NBIS, CRWV, AAPL, MSFT, META, AMZN, GOOGL, TSLA, PLTR, ORCL, SPCX`（SpaceX 2026-06 上市）、`ANT`（Anthropic 2026-11-19 上市，极短历史由 `ERR-F03-001` 优雅降级为 `IDLE`）。
2. **两段式多周期联动（`1W/1D` 扫描 → `1H` 下钻）**：
   - **Stage 1**：日常在 `1W + 1D` 大周期扫描全池，命中财报静音窗（`STK-NEV-001`）或 `Barbwire/TTR`/TR 中轴直接 0-Token 短路淘汰；
   - **Stage 2**：仅对 `CANDIDATE_ACTIVE` 标的自动下钻 `1H`，将 `1D` 通道沿、`50% PB`、`1D EMA20`、`MHL/MLH`、缺口、`PDH/PDL` 精准投影到 `UI-IMG-04` `1H` 下钻图，并锁死 `1D` 强单边禁止逆势方向（`CROSS-TF-001`）。
3. **严格职责边界（人工门禁、不越权）**：
   - 仅输出**多空双向开仓建议**（含入场参考区、初始结构失效参考位、磁体/MM 参考、卡片与原书页码引用、≥2 条纯技术反证 + 宏观反证 + 四尺度高清标注图）与**入场后 0-Token 结构失效纯预警**（`INV-LONG/SHORT-001~006` 黄/橙/红三级）。
   - 真实下单、SL 与 TP **100% 由用户自主决定**；Seam 5 `DisabledExecutionGateway` 物理阻断一切实盘下单。
4. **V2.2.1 生产级架构加固（已与用户确认并落地底座）**：
   - **数据库**：本机 E 盘原生 **PostgreSQL 16.16**（安装目录 `E:\PostgreSQL\16`，数据目录 `E:\PostgreSQL\16\data`，服务运行在 `127.0.0.1:5432`，数据库 `trading_pa` 强制 UTC，读写账号 `pa_app` + 只读账号 `pa_readonly`），全库 15 张表（`TBL-01` ～ `TBL-15`）已实库建齐并验收通过。
   - **事务发件箱与差异化投递（`TBL-15: notification_outbox`）**：`UNIQUE(dedup_key)` + `FOR UPDATE SKIP LOCKED` + `45s` 租约回收。遇到未知超时时：`P1/P3`（`AT_MOST_ONCE`）宁停不重发防刷屏；**`P2`（持仓结构失效预警）与 `P4`（关键系统告警）为 `AT_LEAST_ONCE`，超时自动带 `（重发 #n）` 标题前缀重试至多 3 次**（按用户明确要求：P2 风险预警宁可重发绝不漏发）。
   - **官方免费行情主源**：主源 **`Alpaca SIP`（全市场合并盘口，历史自动按 `now - 16min` 截断取完整 NYSE+NASDAQ OHLCV 与真实成交量 + 实时 `1H` 无缝 IEX 桥接）** → `Polygon`（可选）→ `yfinance`（兜底、`^VIX` 专供与 `F02-P10` 双源 `>0.3%/0.6%` 质检）。财报源 `Finnhub → yfinance`。
   - **公开电报零封号优先**：公开美股频道优先走免账号 `t.me/s/<channel>` / RSSHub；仅私有频道才启用只读 Telethon。宏观权重在节点 B 严格为 `0%`（洁净室防火墙 `ERR-F05-001`），仅在冻结纯 PA 后进入节点 C 执行风控否决/降仓与反证，并在 `F08` 触发 `INV-*-006` 持仓红警。
   - **双轨反推 MFE/MAE（`F09`）**：Track A 用真实 `1H` 行情自动反推成交/失效状态（不依赖人工点按钮），Track B 区分 `UNRESPONDED` 与 `SKIPPED` 并支持 `/log` 补录。
   - **\$0 额外 API 费优先（当前选定方案 A，方案 B 预留备用）**：
  - **方案 A（当前试运行选定）**：全部确定性模块跑本地 Python，`INFERENCE_MODE=antigravity_native`。后台 `src/main.py` 命中高价值战区时将四尺度高清图 + 路由正反知识卡包落盘 `data/pending_jobs/<run_id>.json` 并推送手机提醒，由用户在 Antigravity 对话中 `$0` 触发原生多模态深度看图裁定。
  - **方案 B（已登记预留，未来可一键升级）**：若未来需要 24/7 完全无人值守自动多模态看图，可在 `.env` 配置 `INFERENCE_MODE=external_api` + Gemini/Claude/OpenAI Key（配合 `LLM_DAILY_BUDGET_USD` 每日预算硬封顶），并在 `src/main.py` 增加几行视觉客户端工厂路由接入已写好的 `src/llm_vision.py`。

---

## 二、运行环境、云端/本机分工与密钥状态（禁止在回复中回显明文密钥）

### 2.1 云端开发 + 本机实盘运行 分工约定
- **云端开发环境（Antigravity Linux VM）**：
  - 负责全部代码研发、重构、规则编译、全量单元/集成测试（`uv run pytest -v`）、知识库完整性审计（`scripts/audit_knowledge_base.py`）、离线 POC-1/POC-2 基准回归，以及通过 GitHub Feature Branch + Pull Request 提交审核。
  - **严格无实盘密钥、不启 Telegram Bot 轮询、不连本机 PG16**：[src/core/config.py](src/core/config.py) 默认 `data_dir=Path("data")`、`tg_session_name=Path("data/tg_readonly_session")`，确保 Linux/macOS/Windows 跨平台零硬编码盘符，不会在 Linux 误建 `E:` 目录。
- **本机实盘运行环境（Windows 11 + E 盘原生 PG16）**：
  - 推荐直接运行 [scripts/start_auto_bot.bat](scripts/start_auto_bot.bat)（底层调用 [scripts/auto_run_windows.ps1](scripts/auto_run_windows.ps1)）：本机仅需启动一次，每 60 秒自动检查 `origin/main`；云端合入新 PR 后自动安全停机 → 保护性暂存本地 `/watchlist` 改动 → `git pull --ff-only` → 按需 `uv sync --frozen` → 重新拉起新版 `src.main`（完全免手动拉取重启）。
  - 依托本机 `.env`（显式覆写 `DATA_DIR=E:\WORK\PriceAction\data` 与全部实盘 API/DB/Bot 密钥）承载 Alpaca SIP 行情同步、11 频道电报监控、Telegram Bot 实盘交互、F08 持仓结构失效监控与 F09 周日双轨 MFE/MAE 复盘。
  - 本机与云端严禁同时启动同一个 `TG_BOT_TOKEN` 轮询实例（避免 Telegram `409 Conflict`）。

### 2.2 本机实盘环境与密钥现状
- **操作系统 / 工具链**：Windows 11 + PowerShell 5.1（注意：PS 5.1 不支持 `&&`，请用 `;` 或分开执行）+ Python 3.12.8（`uv` 管理虚拟环境）。
- **本机数据库**：PostgreSQL 16.16 运行于 `127.0.0.1:5432`（`E:\PostgreSQL\16`，强制 UTC，读写账号 `pa_app` + 只读账号 `pa_readonly`）。
- **`.env` 配置现状**（已加入 `.gitignore`，仅存于本机，严禁输出原始密钥）：
  - ✅ 已配置：`DATABASE_URL`、`DATABASE_RO_URL`、`ALPACA_API_KEY`、`ALPACA_SECRET_KEY`、`GEMINI_API_KEY`、`TG_BOT_TOKEN`（`@F0rCa11MEbot`）、`TG_ADMIN_CHAT_ID`、`APP_TIMEZONE=Asia/Tokyo`（JST, UTC+9）、`DATA_DIR=E:\WORK\PriceAction\data`、**11 个**实测直连公开美股/宏观电报频道（[config/telegram_channels.yaml](config/telegram_channels.yaml)：`@FinanceNewsDaily`, `@fnnew`, `@GlobalFinance_ZH`, `@finguider_official`, `@Conchstreet120`, `@DNSPODT`, `@tnews365`, `@xhqcankao`, `@pelosi3`, `@Gooaye`, `@glassnode`）。
  - ✅ 自选池已支持 Telegram 内动态 `/watchlist add|remove <SYM>` 持久化写回 [config/watchlist.yaml](config/watchlist.yaml) 并实时补齐 `1W/1D/1H` 行情（已含 `SNDK` 等共 19+ 标的）。
  - ⏳ 可选增强项：`FINNHUB_API_KEY` / `POLYGON_API_KEY`（目前 `Alpaca SIP` + `yfinance` 财报已可独立运行）。

---

## 三、已完成工程里程碑与实测战绩

### 1. 全套设计书与 26 章无损知识库（100% 完成并通过审计）
- **V2.2.1 工程规格书（13 册）**：[docs/specs/00_README_SPEC_INDEX.md](docs/specs/00_README_SPEC_INDEX.md)、[01_BUSINESS_FLOW_DESIGN.md](docs/specs/01_BUSINESS_FLOW_DESIGN.md)（11 张泳道图）、[02_EXECUTION_WORK_PLAN.md](docs/specs/02_EXECUTION_WORK_PLAN.md)（Phase 0–5 共 28 项 WBS）及 [docs/specs/detail/](docs/specs/detail/) 10 册编码级设计书。
- **Al Brooks 全书 26 章无损知识库**：112 张原子卡片（`knowledge/cards/`）+ 210 组原图案例（`knowledge/cases/`）+ [knowledge/manifest.yaml](knowledge/manifest.yaml) + 94 条 `CODE-*` 清单（[knowledge/code_compilation_backlog.md](knowledge/code_compilation_backlog.md)）+ 4 个 SOP Skills（`.agents/skills/`）。
- **诚实理解度评分**：**`100.0%`**（`85%` 全书 26 章 + `5%` 18 股真实 `Alpaca SIP` 参数校准 + `10%` 10 题未见过真实美股历史盲测，见 [docs/study_journal/README.md](docs/study_journal/README.md) 与 [docs/us_equity_calibration_and_blind10_report.md](docs/us_equity_calibration_and_blind10_report.md)）。

### 2. Phase 0（`W0-01` ～ `W0-04`）& Phase 1（`W1-01` ～ `W1-07`）— 100% 完工验收
- **底座（`F10`）**：`src/core/{clock,config,logging,events,event_bus,budget,supervisor}.py`、`src/storage/{database,repositories}.py`、`001_init_v221_core_tables.sql`（15 表已实库迁移并通过 `scripts/init_and_verify_db.py` 验收）、`src/execution/base.py`（Seam 5 禁单空壳）。
- **行情层（`F02`）**：`src/market/{models,calendar,parquet_store,equity_provider,router}.py` + `scripts/sync_us_equities.py`。实盘已将全部 19 标的 × 3 周期共 **57 份**全市场 `Alpaca SIP` 原子 Parquet 落盘至 `E:\WORK\PriceAction\data\candles`（`SPY/QQQ` 双源校验误差 **`0.00%`**），PG16 `TBL-06` 19/19 `HEALTHY`、`TBL-07` 311 条财报记录入库。
- **PA 引擎与绘图（`F03`）**：升级 `src/schemas.py`、`src/bpa_engine.py`（编译 P0 核心 28+ 条 `CODE-*` 确定性规则，全池 18 股扫描仅 `545 ms` / 单股 `4.41 ms`）、`src/scanner.py`（两段式门禁 + PG16 `uq_analysis_runs_auto_dedup` 防重锁）、`src/chart_renderer.py`（四尺度 150 DPI 渲染，含 `UI-IMG-04` `1H` 叠加 `1D` 锚点图）。
- **知识路由（`F04`）**：`src/knowledge/{models,router}.py`（0-Token 确定性加权路由、三模式硬隔离、强制防确认偏见陷阱配对、均值 `6.84 ms`）。
- **洁净室与硬校验（`F05`）**：升级 `src/validator.py`（全量 **20 条**硬校验规则含 `STK-NEV-001/002`、`CROSS-TF-001`、卡片页码验真）与 `src/pipeline.py`（洁净室防火墙 `ERR-F05-001` + SHA256 深度冻结 + `EV-007`）。
- **自动化回归全绿**：`uv run pytest -v` **`85 / 85 passed`**（零警告）；POC-1 离线黄金基准 **`10 / 10 (100%)`**；POC-2 6 频道真实消息重放 **`GO`**；全书知识库审计 **`FULL_BOOK_AUDIT_PASSED`**；主程序 `--check-only` 实库自检通过。

### 3. Phase 2（`W2-01` ～ `W2-05`）— 100% 完工并实库验收
- **电报采集与宏观板（`F01`）**：`src/macro/{models,store,prefilter,extractor,state_board,tg_listener}.py` + `src/macro/sources/{base,public_web_adapter}.py`。6 个公开频道全走零封号 `public_web` 直连；AST 静态扫描通过零写 API 断言；311 条真实消息 POC-2 重放达成 **`GO`**（0-Token 降噪率 **`79.42%`**、均值预筛 **`0.613 ms`**、Prompt Injection `2/2` 全拦截，见 [docs/poc2_macro_replay_report.md](docs/poc2_macro_replay_report.md)）。
- **节点 C 宏观融合与反证（`F06`）**：`src/agents/{models,store,fusion_gate,macro_reviewer}.py`。强制 SHA256 防篡改验签（`ERR-F06-001`）、`VAL-009` 静音窗 0-Token `VETO` 影子单、`STK-NEV-003` 大盘对称逆风代码硬降级 `0.5x`、魔鬼代言人 `>=2` 条后置守卫、IoU `>0.70` 重叠去重、单 PG16 事务原子写 `TBL-08/09/15`；实库验证脚本 [scripts/verify_phase2_pg16.py](scripts/verify_phase2_pg16.py) 通过 **`PHASE2_REAL_PG16_VERIFICATION_ALL_PASSED`**。

### 4. Phase 3（`W3-01` ～ `W3-04`）— 100% 完工并实库验收
- **可靠推送与 Bot 交互（`F07`）**：`src/delivery/{formatter,outbox_dispatcher,callbacks,commands,tg_bot}.py`。完整落地 `P1`–`P4` 安全 HTML 卡片（`<=950` 字符自动拆续接、`<=64B` 回调编码）、PG16 `FOR UPDATE SKIP LOCKED` 差异化调度（`P1/P3` 遇 `ReadTimeout` 停发 `AMBIGUOUS_TIMEOUT`，`P2/P4` 自动带 `（重发 #n）` 重试至多 3 次并回填 `tg_message_id`）、`/mute` 静音但 `P2-RED`/`P4-CRIT` 强制穿透、`@admin_only` 白名单、防双击幂等、24h 上下文回复捕获及全部 8 条管理员指令（含 `/log`）。
- **入场后 0-Token 结构失效监控（`F08`）**：`src/position_store.py`、`src/invalidation_monitor.py` 与 `UI-IMG-05` 失效图（`src/chart_renderer.py`）。单向阶梯 `MHL/MLH` 追踪、12 条 `INV-LONG/SHORT-001~006` 判据、首次洗盘甄别、4h 防抖与升级穿透、20 持仓 `<150ms` SLA、单 PG 事务原子写入 `TBL-11 + TBL-15 P2`；实库验证 [scripts/verify_phase3_pg16.py](scripts/verify_phase3_pg16.py) 通过 **`PHASE3_REAL_PG16_VERIFICATION_ALL_PASSED`**。
- **P1 批 `CODE-*` 编译（`W3-04`）**：已将盲测洞见 `TSLA` 通道过冲卖出/买入真空硬拦截（`CODE-16-02 / CARD-16-01`）、`Give-up 3-Bar`、`Surprise Bar` 五型、`CODE-14-03` 强趋势楔形拦截、`CODE-15-05` 弱突破拦截、`CODE-17-02` 微通道首破与 `CODE-22-04` `50%PB+EMA20` 共振编译进 `bpa_engine.py` 与 `validator.py`，POC-1 `10/10` 零退化。

### 5. Phase 4（`W4-01` ～ `W4-04`）— 100% 完工并实库验收
- **双轨 MFE/MAE 与周度复盘闭环（`F09`）**：`src/review/{models,store,mfe_mae_tracker,postmortem}.py` 与 `tools/replay_run.py`。Track A 100% 脱离人工按钮反推四态入场；Track B 严禁混算 `UNRESPONDED`/`SKIPPED` 且 2h 漏点静默提醒（带补记按钮）至多 1 次；支持 5/10/20 日复权 MFE/MAE、保守优先 `reached_2r` 与 `alert_saved_r` 量化；周报输出 4 维度双轨聚合、`VETO` 影子单 Alpha 对比与 4 层异常归因提案（仅写 `TBL-13 PENDING_REVIEW`，严禁自动改代码/卡片）；`tools/replay_run.py` 强制 `pa_readonly` 物理只读防写（`ERR-F09-004`）+ `NullTelegramTransport`。
- **整机 8 服务总装、部署编排与 6 项混沌演练**：`src/main.py`（`TradingBotApplication` 统一监管 8 大常驻协程 + `--check-only` + 15s 优雅停机）、`docker-compose.yml`、`Dockerfile`、`scripts/backup_pg16.ps1`、`tests/integration/{test_e2e_pipeline,test_chaos_drills}.py`、`scripts/verify_phase4_pg16.py`（通过 **`PHASE4_REAL_PG16_VERIFICATION_ALL_PASSED`**）及 [docs/chaos_drill_report.md](docs/chaos_drill_report.md)（6/6 `PASS`）。

### 6. 零作弊真随机美股盲测实盘模拟（Antigravity 原生多模态实战演练）
- 真随机抽样 10 组不同标的（`PLTR, SMH, NBIS, SPY, QQQ, ORCL, AMD, AAPL, TSLA, AVGO`），先 SHA256 封存决策（`99e5e6934146...`，10/10 一次过 20 条硬校验）再拆封未来逐根 `1H` 结算（产物在 `outputs/blind_live_sim/`）：
  - **成交战绩**：4 笔计划 → 2 笔成交（`NBIS`/`QQQ` 靠 `STOP` 确认未触发零损避坑），**`1 胜 1 负`**：`AMD LONG` **`+2.05R`（`+13.95%`，MAE 仅 `0.04R` 精准打到 `562.00` 顶）**、`TSLA SHORT` **`-1.02R`（`-3.37%`）** → 扣滑点手续费净赚 **`+1.03R`**。
  - **6 笔观望全避坑**：`SMH`（守 `BPA-NEV-003` 中轴拒买，躲过 `-5.2%`）、`AAPL`（守 `CROSS-TF-001` 1D 顶拒买，躲过 `-6.7%`）。
  - **待编译 P1 实战洞见**：`TSLA -1.02R` 暴露 `1H Surprise Bar` 砸穿 `1D ChLo` 通道下轨时的 70% 过冲卖出真空（`CARD-16-01`），建议在 Phase 3 `P1` 规则编译批次写入 `validator.py`。

### 7. 实盘重大升级汇总（2026-12-02 ～ 12-05，`99 passed` 全绿）
1. **100% 大脑全语义批量宏观引擎（彻底废除关键词白名单）**：
   - [src/macro/gemini_macro_ai.py](src/macro/gemini_macro_ai.py) + [src/macro/state_board.py](src/macro/state_board.py) + [src/main.py](src/main.py)：彻底移除关键词过滤白名单，改为 **Batch LLM Triage（`extract_batch`，1.2s 微批聚合，每批 ≤10 条合并为 1 次 Gemini 请求）**，仅保留 0-Token 去广告、4h 去重、Prompt 注入防护与纯早报大杂烩抬头拦截。
   - **时间半衰期排序 + 去重前置**（[src/macro/scoring.py](src/macro/scoring.py)、[src/macro/store.py](src/macro/store.py)）：汇总窗口扩至 `80` 条并先按主题聚类去重（合并同题材重复快讯如多条美债 5%、黄仁勋听证会、OpenAI 现金消耗），引入时间衰减权重，彻底消除旧闻霸榜挤出今日重磅事件。
   - **确定性定量评分 + 防抖滞回**（[src/macro/scoring.py](src/macro/scoring.py)）：总分 `[-10,+10]`（盘面 35% + 联储 20% + 去重快讯 35% + AI 限幅校准 ±1.5）+ 板块分 `[-5,+5]`，`MACRO_RATES` 更名 `美股大盘` 消除收益率/股市正负反转。
2. **宏观边际美联储鹰鸽指数 + 3 个月领先滞后因子**：
   - [src/macro/sources/ocmacro_fed_client.py](src/macro/sources/ocmacro_fed_client.py)：直连免费公开 JSON `https://ocmacro.com/data/fed-hawk-dove.json`（30min 礼貌轮询 + 本地缓存，强制署名 `来源：宏观边际`）。
   - 自动从 1,451 条历史序列提取 `3个月前指数 / Δ3M 斜率 / 近3月均值与峰谷 / 滞后传导截止月份` 及五态（`HAWKISH_HEADWIND / LAGGED_HAWKISH_OVERHANG / DOVISH_TAILWIND / LAGGED_DOVISH_FADING / NEUTRAL`），接入 `compute_fed_policy_score()` 与 `/analyze` Node-C 宏观叠加提示。
3. **Friday 风格多模态 PA 看图 + 112 卡实盘问答引擎**：
   - [src/pa_assistant.py](src/pa_assistant.py) + [src/knowledge/router.py](src/knowledge/router.py) + [src/delivery/tg_bot.py](src/delivery/tg_bot.py)：
     - `/analyze <SYM>`：Node-B 洁净室四图看图 + 完整路由卡片正文 + Layer-3 硬校验（含 1 轮 Expected-vs-Saw 定向自修复循环）+ 新增 **`⚡ 条件埋伏（CONDITIONAL）`** 中间态 + Node-C 冻结后宏观融合；
     - `/scan`：0-Token 全自选池一键扫描排榜 Top 5；
     - 直接发任意 K 线截图（2 阶段 112 卡选卡 → Friday 深度看图/复盘）与直接文字/`/ask`（自动识别美股代码拉取真实 `1D/1H` 日期 K 线表回答实盘问题，无代码时走纯 PA 知识精答）；
     - **前后端解耦 UX 铁律**：Telegram 前端零斜体 `<i>`、零 `(p.XX)` 页码噪音、零底部 `笔记依据`、零反引号；全量卡片调用数据静默写入结构化日志与 `<data_dir>/logs/pa_card_audit.jsonl`。
4. **稳定性、实时行情与时区加固**：
   - 短连接 `genai.Client`（每次调用独立创建/关闭 + 显式超时 + `attempts=1`），消除空闲连接假死；
   - 启动时、每 5 分钟、`/macro` 与 `/analyze` 前自动补齐过期 `1W/1D/1H` 行情；
   - 中文频道正文内嵌“北京时间”正确锚定 `UTC+8` 并换算至用户本机 `Asia/Tokyo (JST, UTC+9)`（[src/macro/extractor.py](src/macro/extractor.py)、[src/macro/gemini_macro_ai.py](src/macro/gemini_macro_ai.py)）；
   - 修复 `f08_invalidation_monitor` 财报同步方法名拼写（`evaluate_earnings_proximity`）并加异常隔离（[src/main.py](src/main.py)）。
5. **跨平台默认路径修复 & Friday PA → F06/F07(P1 按钮卡)/F08/F09 全闭环打通**：
   - [src/core/config.py](src/core/config.py)：`data_dir` 与 `tg_session_name` 默认值改为相对路径 `data` / `data/tg_readonly_session`，消除 Linux 云端误建 `E:` 目录问题（Windows 实盘仍由 `.env` 显式指向 E 盘）。
   - [src/scanner.py](src/scanner.py) + [src/pa_assistant.py](src/pa_assistant.py) + [src/agents/store.py](src/agents/store.py) + [src/agents/macro_reviewer.py](src/agents/macro_reviewer.py) + [src/delivery/formatter.py](src/delivery/formatter.py) + [src/main.py](src/main.py)：
     - 补齐 `MANUAL_CMD` 写入 `analysis_runs`（满足 `pa_recommendations` 外键与 `🔍 完整 Trace` 联表查询）；
     - `pa_assistant` 产出 `LONG`/`SHORT` 后构建并冻结 SHA256 `FrozenPurePASetup`，回写 `analysis_runs` 并发布 `EV-007 (PASetupFrozenEvent)` 进入 F06 宏观融合与 `pa_recommendations` 原子落库；
     - F07 下发保留 Friday 简洁前端风格的 P1 交互卡（附 `[✅ 我已入场]` / `[⏭️ 不跟]` / `[❌ 误判]` / `[🔍 完整 Trace]` 按钮），并将回调自定义成交价接通 `invalidation_monitor.set_custom_entry_price`，完整激活 F08 持仓结构失效预警与 F09 周日双轨 MFE/MAE 复盘；
     - 手动 `/analyze` 命中 F06 `VETO`（影子单入库）或 24h IoU 重叠去重时自动补发简洁 P3 说明卡，杜绝静默无响应。

---

## 四、接下来的待办路线（严格按 `docs/specs/02_EXECUTION_WORK_PLAN.md`）

- [x] **Phase 2（`W2-01` ～ `W2-05`）— 已 100% 通关验收**
- [x] **Phase 3（`W3-01` ～ `W3-04`）— 已 100% 通关验收**
- [x] **Phase 4（`W4-01` ～ `W4-04`）— 已 100% 通关验收**
- [x] **实盘生产化增强（Batch LLM 宏观引擎 + 宏观边际联储 3M 滞后因子 + Friday 多模态 PA 助手 → F06/F07(P1)/F08/F09 全闭环 + 跨平台路径修复）— `99/99` 单测全绿**
- [ ] **Phase 5（`W5-01` ～ `W5-04`）— 当前进行中**：真实美股交易日 24/7 连续运行观察、Telegram 实盘交互打磨与首期周日 MFE/MAE 复盘验收（本机拉取合并后的 `main` 并在 PowerShell 启动 `uv run python -m src.main`）。

---

## 五、常用一键核验命令
```powershell
uv run pytest -v
uv run python scripts/audit_knowledge_base.py
uv run python scripts/init_and_verify_db.py
uv run python scripts/verify_phase2_pg16.py
uv run python scripts/verify_phase3_pg16.py
uv run python scripts/verify_phase4_pg16.py
uv run python -m src.main --check-only
uv run python scripts/run_poc1_benchmark.py --mode offline
uv run python scripts/run_poc2_macro_replay.py
uv run python scripts/sync_us_equities.py
```
