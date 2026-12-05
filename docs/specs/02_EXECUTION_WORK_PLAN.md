# 具体实施作业计划书（V2.2.1 生产加固版）

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `SPEC-002` |
| **文档名称** | 美股 Al Brooks PA + Telegram 实时宏观交易分析机器人 具体实施作业计划书 |
| **适用版本** | **V2.2.1 生产加固版** |
| **上游规格依据** | [00_README_SPEC_INDEX.md](./00_README_SPEC_INDEX.md)（`SPEC-000`）、[01_BUSINESS_FLOW_DESIGN.md](./01_BUSINESS_FLOW_DESIGN.md)（`SPEC-001`）、[detail/DD_F01..F10](./detail/) |
| **当前代码基线** | POC-1 已通过（`src/{schemas,bpa_engine,chart_renderer,validator,llm_vision,pipeline,market_data}.py`，`10/10` 单测全绿）；全书 26 章 112 卡片 / 210 原图 / 94 条 `CODE-*` 知识库已审计通过 |
| **计划周期** | 6 个递进阶段（`Phase 0` ～ `Phase 5`），每阶段均设刚性自动化 + 人工出口门禁（`done_when`） |
| **最终更新日期** | 2026-11-23 |

---

## 1. 总体作业路线与阶段依赖图

本计划严格遵循 **“底座先行 → 核心 PA 引擎与盲测达标 → 宏观融合与零风控采集 → 可靠发件箱与持仓失效监控 → 双轨复盘与混沌演练 → 5 日影子试运行上线”** 的递进顺序，确保每一阶段都能独立验证、独立止损，绝不堆到最后联调才暴露隐患。

```mermaid
flowchart LR
    P0["Phase 0\n环境与 PG16 底座\n(F10 + 15表DDL)"] --> P1["Phase 1\n美股官方行情 + PA 引擎升级\n+ 100% 美股盲测\n(F02/F03/F04/F05)"]
    P0 --> P2["Phase 2\n免账号电报采集 + 宏观板\n+ 节点C融合与反证\n(F01/F06 + POC-2)"]
    P1 --> P3["Phase 3\n发件箱可靠推送(P2带重发)\n+ Bot交互 + 持仓失效监控\n(F07/F08)"]
    P2 --> P3
    P3 --> P4["Phase 4\n双轨MFE-MAE + 离线重放\n+ 端到端联调与混沌演练\n(F09 + E2E)"]
    P4 --> P5["Phase 5\n5个美股交易日影子试运行\n+ 正式24/7上线"]
```

---

## 2. 开工前人工准备清单（约 15 分钟，全部 \$0 免费）

> **并行不阻塞原则**：以下准备项中，**仅项 1（Docker/PostgreSQL）阻塞 Phase 0 真实库联调**；其余 Key 与清单均可在 Phase 0 编码期间并行准备，前期开发可使用内置 Mock 与离线样本推进。

| 序号 | 准备事项 | 用途与对应功能 | 成本与获取方式 | 最晚就绪阶段 |
| :---: | :--- | :--- | :--- | :---: |
| 1 | **本地 PostgreSQL 16** | 多进程零锁主库（`F10`） | \$0；推荐直接用本项目将生成的 `docker-compose.yml` 一键拉起 `postgres:16-alpine`（或 Windows 本机直装 PG 16） | Phase 0 结束前 |
| 2 | **Alpaca + Finnhub 免费 Key** | 官方美股 K 线主源 + 财报日历主源（`F02`） | \$0；注册 Alpaca 免费账户获取 `ALPACA_API_KEY / SECRET_KEY`（200 req/min）；注册 Finnhub 免费账户获取 `FINNHUB_API_KEY`（60 req/min） | Phase 1 联调前 |
| 3 | **首批美股自选股池** | 定义扫描范围（`config/watchlist.yaml`） | 建议先精选 **10–20 只高流动性正股 + 核心 ETF**（如 `SPY, QQQ, NVDA, AAPL, MSFT, META, AMZN, GOOGL, TSLA, AMD, AVGO, SMH`） | Phase 1 开始前 |
| 4 | **Telegram Bot + 财经频道清单** | 写端推送（`F07`）与公开宏观采集（`F01`） | \$0；通过 `@BotFather` 创建专属 Bot 取 `TG_BOT_TOKEN` 与个人 `TG_ADMIN_CHAT_ID`；整理 2–5 个**公开美股/宏观财经频道 `@username`**（优先免账号零封号模式） | Phase 2 / Phase 3 前 |

---

## 3. 单任务标准作业规程（每项 WBS 必走 6 步闭环）

为保证编码质量与设计书 100% 对齐，执行下表任意一个任务 `Wx-yy` 时，严格按以下 6 步推进：

1. **步骤 1 · 锚定设计书**：打开对应 `docs/specs/detail/DD_Fxx_*.md` 与 `01_BUSINESS_FLOW_DESIGN.md`，逐条核对本任务对应的处理编号（`Fxx-Pyy`）、字段表、判定表与错误码（`ERR-Fxx-nnn`），严禁脱离规格自由发挥。
2. **步骤 2 · 编写强类型实现**：所有外部输入输出用 Pydantic v2 校验；所有时间通过 `Clock.now_utc()` 注入；所有数据库读写通过 `TradingRepository` 异步事务完成。
3. **步骤 3 · 同步编写测试**：按对应 `DD_Fxx` 测试观点矩阵，补齐正常系（`TC-*-N*`）、异常系（`TC-*-A*`）与边界值（`TC-*-B*`）单元测试。
4. **步骤 4 · 执行本地门禁**：运行 `uv run pytest -v`（全绿零回归）+ 安全静态断言（F01 零写 API AST 检查、F05 洁净室零宏观污染断言）。
5. **步骤 5 · 沙箱/模拟验证**：用真实或录制回放数据执行一次端到端冒烟，核对日志 JSON、图表像素与数据库记录。
6. **步骤 6 · 更新进度与原子提交**：将完成状态登记至 `PROGRESS.md` 并执行颗粒度清晰的 Git Commit（Commit 消息标注任务号，如 `feat(F02): implement Alpaca/Finnhub providers and cross-check [W1-02]`）。

---

## 4. 分阶段详细作业分解表（WBS：`W0-01` ～ `W5-04`）

### Phase 0：工程底座与 PostgreSQL 16+ 基础设施（对应 `F10`）

**入口条件**：全套 V2.2.1 规格书已定稿（已满足）。  
**阶段目标**：建立可承载 24/7 多进程并发的 PostgreSQL 16+ 底座、全库 15 张表（含 `TBL-15` 发件箱）、类型化事件总线、配置 Fail-Fast 校验与进程监管框架。

| 任务ID | 所属功能 | 具体作业内容与目标产物 | 依据设计 | 前置依赖 | 出口验收标准（`done_when`） | 预估工作量 |
| :---: | :---: | :--- | :---: | :---: | :--- | :---: |
| `W0-01` | `F10` | 升级 `pyproject.toml` 依赖（`sqlalchemy[asyncio]`, `asyncpg`, `httpx`, `python-telegram-bot`, `pydantic-settings`, `pyyaml`, `alpaca-py`, `yfinance`），编写 `docker-compose.yml`（`postgres:16-alpine` + 只读角色初始化脚本）与 `.env.example` | `DD-F10` §3–4 | 无 | `uv sync` 成功；`docker compose up -d postgres` 健康检查通过；只读角色写入报权限拒绝 | 0.5 天 |
| `W0-02` | `F10` | 实现 `src/core/clock.py`（Seam 1：`SystemClock` / `SimulatedClock`）、`src/core/config.py`（Fail-Fast 校验 `.env` 与 `config/{watchlist,telegram_channels,risk_guards}.yaml`）、`src/core/logging.py`（单行 JSON 日志 + 密钥自动脱敏） | `DD-F10` §2–3, §7 | `W0-01` | `TC-F10-N01`, `TC-F10-A01`, `TC-F10-B02` 单测全绿 | 0.5 天 |
| `W0-03` | `F10` | 编写 `src/storage/migrations/001_init_v221_core_tables.sql`（完整建齐 `TBL-01` ～ `TBL-15` 含唯一防重索引、`JSONB` GIN 索引与 `TBL-15` 部分索引）与 `src/storage/database.py`（校验和防篡改迁移器）+ `repositories.py` 抽象接口（Seam 4） | `SPEC-000` §6, `DD-F10` §4 | `W0-01` | 迁移脚本在全新 PG16 幂等执行 2 次零报错；修改历史 SQL 触发 `ERR-F10-002` 阻断 | 1.0 天 |
| `W0-04` | `F10` | 实现 `src/core/event_bus.py`（Seam 3 独立 500 队列背压与高优保活）、`src/core/budget.py`（80%/100% 外部 API 预算熔断）、`src/core/supervisor.py`（5 分钟 3 次崩溃熔断 + 15 秒 4 阶段优雅停机 + 30s `TBL-15` 租约回收）与 `src/execution/base.py`（Seam 5 禁单空壳） | `DD-F10` §5 | `W0-02`, `W0-03` | `TC-F10-N02`, `TC-F10-N03`, `TC-F10-A02`, `TC-F10-B01` 全绿 | 1.0 天 |

---

### Phase 1：美股官方行情底座、PA 核心引擎升级与 100% 理解度盲测（对应 `F02` + `F03` + `F04` + `F05`）

**入口条件**：Phase 0 全部验收通过，确认首批美股自选股池。  
**阶段目标**：跑通官方免费美股行情与财报库，完成 94 条 `CODE-*` 的核心编译、两段式 `1W/1D→1H` 下钻绘图、0-Token 知识路由与 20 条 Layer-3 硬校验，并通过**真实未见过美股 10 题盲测**把系统 Al Brooks 理解度从 `85%` 提升至 `100%`。

| 任务ID | 所属功能 | 具体作业内容与目标产物 | 依据设计 | 前置依赖 | 出口验收标准（`done_when`） | 预估工作量 |
| :---: | :---: | :--- | :---: | :---: | :--- | :---: |
| `W1-01` | `F02` | 实现 `src/market/calendar.py`（美东夏/冬令时、NYSE 休市/半日市、`1H` 7 根标准闭合点）与 `src/market/parquet_store.py`（`FS-01` 原子 `os.replace` 读写、缺洞检测、拆股 `>0.5%` 复权跳变自愈） | `DD-F02` §2.3, `F02-P01/06/07/09` | `W0-02` | `TC-F02-N01`, `TC-F02-N02`, `TC-F02-N03`, `TC-F02-A01` 全绿 | 1.0 天 |
| `W1-02` | `F02` | 实现 `src/market/equity_provider.py`（K 线降级链 `Alpaca → Polygon → yfinance`；财报降级链 `Finnhub → Nasdaq → yfinance`；交易日 `days_to_earnings`）与 `F02-P10` 双源 `>0.3%` 交叉质检；实拉 `SPY/QQQ/^VIX` 与首批自选股 `1W/1D/1H` 历史入本地 Parquet | `DD-F02` `F02-P02~05,08,10` | `W1-01`, `W0-03` | 实拉 10+ 只美股历史成功；`TC-F02-A02`, `TC-F02-B01`, `TC-F02-B02` 全绿；双源偏差注入测试触发 `ERR-F02-007` | 1.5 天 |
| `W1-03` | `F03` | 升级 `src/schemas.py` 与 `src/bpa_engine.py`：编译 **第一批 P0 核心 `CODE-*`（见第 5 节表）**，覆盖 `50%/61.8% PB`、20 根 Endless PB、缺口四分型、模糊通道降级窄通道、`MHL/MLH`、Micro Channel、Stairs、TTR、Final Flag 与 `active_flags` 导出 | `DD-F03` §2.2, `F03-P04` | `W1-02` | 因果零未来函数逐柱截断测试 100% 通过；`TC-F03-N02`, `TC-F03-N03`, `TC-F03-B02` 全绿 | 2.0 天 |
| `W1-04` | `F03` | 实现 `src/scanner.py`（Stage 1 财报/禁区 0-Token 短路 → Stage 2 `1H` 下钻 + `TBL-08` PG 唯一约束防重占位）并升级 `src/chart_renderer.py` 输出四尺度高清 PNG（含 `UI-IMG-04` 叠加 `1D` 通道/50%PB/EMA20/缺口紫橙锚点线） | `DD-F03` `F03-P01~03,05~10` | `W1-03`, `W0-03` | 实跑首批自选股产出清晰四尺度图并人工肉眼抽检对齐 TradingView；`TC-F03-N01`, `TC-F03-A01`, `TC-F03-A02` 全绿 | 1.5 天 |
| `W1-05` | `F04` | 实现 `src/knowledge/router.py`（0-Token 缓存解析 `manifest.yaml`、三模式硬过滤、加权打分、防确认偏见强制正反配对、视觉案例 `<=2` 组筛选、截断保护受护陷阱卡） | `DD-F04` `F04-P01~07` | `W0-02` | 路由耗时 `< 25ms`；100 次同指纹 `bundle_id` 100% 一致；`TC-F04-N01`~`B02` 全绿 | 1.0 天 |
| `W1-06` | `F05` | 升级 `src/validator.py` 实装全部 **20 条确定性硬规则**（补齐 `BPA-NEV-006~008`、`STK-NEV-001~002`、`CROSS-TF-001`、`CODE-*` 护栏与卡片页码校验）；升级 `src/pipeline.py` 增加洁净室黑名单断言、Antigravity 原生（\$0）与外部 API 双模式、SHA256 深度冻结 | `DD-F05` §2–3 | `W1-04`, `W1-05` | `TC-F05-N01`~`B03` 全部通过；洁净室污染注入触发 `ERR-F05-001` | 1.5 天 |
| `W1-07` | 专项验收 | **美股参数校准（`+5%`）+ 10 题真实未见过美股盲测（`+10%`）**：选取历史 10 个不同年份/形态的真实美股切片（含多头、空头、财报陷阱、跳空高潮陷阱、TR 中轴陷阱）封存真值盲测，产出《美股盲测审计报告》并更新 `docs/study_journal/README.md` 理解度至 `100%` | `HANDOFF.md` §3, `DD-F05` | `W1-06` | 陷阱题零放过（100% 拦截），机会题逻辑与页码溯源准确，人工复核通过 | 1.0 天 |

---

### Phase 2：零风控分级电报采集、美股宏观状态板与节点 C 融合（对应 `F01` + `F06`）

**入口条件**：Phase 0 通过；用户提供 2–5 个公开财经电报频道清单。  
**阶段目标**：跑通零封号风险的公开电报采集 + 三级 0-Token 去重 + 美股实时 `MacroStateBoard` + 节点 C 防篡改融合与魔鬼代言人反证，通过 **POC-2 48h 离线重放验收**。

| 任务ID | 所属功能 | 具体作业内容与目标产物 | 依据设计 | 前置依赖 | 出口验收标准（`done_when`） | 预估工作量 |
| :---: | :---: | :--- | :---: | :---: | :--- | :---: |
| `W2-01` | `F01` | 实现 `src/macro/sources/base.py`（Seam 2）、`public_web_adapter.py`（免账号 `t.me/s/` + RSSHub 轮询，带随机抖动与 `ETag`）与 `tg_listener.py`（私有频道可选严格只读 Telethon，含 AST 零写单测与 `FloodWait + 2s`） | `DD-F01` `F01-P01~03` | `W0-03`, `W0-04` | 实抓 2 个公开财经频道消息入库 `TBL-02` 零报错；AST 静态扫描通过零写 API 断言 | 1.0 天 |
| `W2-02` | `F01` | 实现 `src/macro/prefilter.py`（Level 1 规范化与广告拦截 / Level 2 4h `SHA256+64bit SimHash<=6+数值实体签名` 跨台共振加权 / Level 3 20 条/分令牌桶 + 硬宏观词直通） | `DD-F01` `F01-P04~08` | `W2-01` | `TC-F01-N02`, `TC-F01-B01`, `TC-F01-B02` 全绿；单条预筛 `< 5ms` | 1.0 天 |
| `W2-03` | `F01` | 实现 `src/macro/extractor.py`（XML 沙箱防注入 + 静态越狱拦截 + `ExtractedMacroEvent`）与 `src/macro/state_board.py`（美股状态板增量合成、风险静音窗 `[T-30m, T+15m]`、10 分钟 TTL 衰减、4–5 级广播 `EV-003`） | `DD-F01` `F01-P09~14` | `W2-02` | `TC-F01-N01`, `N03`, `N04`, `A01` 全绿 | 1.0 天 |
| `W2-04` | POC-2 验收 | **POC-2 48 小时真实频道离线重放脚本**：导出 2–3 个公开美股财经频道近 48h 消息重放，统计 0-Token 拦截率、跨台去重率、状态板演进准确性与 Token 消耗 | `HANDOFF.md` §3, `DD-F01` | `W2-03` | 0-Token 广告/去重拦截率 `>= 75%`；无 Prompt Injection 穿透；状态板叙事准确 | 0.5 天 |
| `W2-05` | `F06` | 实现 `src/agents/fusion_gate.py`（SHA256 防篡改验签、`VAL-009` 静音窗 0-Token 截断、`STK-NEV-003` 大盘对称逆风代码兜底、入场区 `>70%` 重叠去重）与 `src/agents/macro_reviewer.py`（节点 C 独立上下文、强制 `>=2` 反证、`VETO` 影子单与原子写 `TBL-15`） | `DD-F06` `F06-P01~09` | `W1-06`, `W2-03` | `TC-F06-N01`~`B02` 全绿；篡改价位立即报 `ERR-F06-001` | 1.0 天 |

---

### Phase 3：事务发件箱可靠推送、Bot 交互与入场后结构失效监控（对应 `F07` + `F08`）

**入口条件**：Phase 1 与 Phase 2 验收通过；已备齐 `TG_BOT_TOKEN` 与 `TG_ADMIN_CHAT_ID`。  
**阶段目标**：完成从 `TBL-15` 发件箱到手机 Telegram 的生产级可靠投递（含 **`P2` 超时自动带 `（重发 #n）` 标记重试**），以及用户点击 `[✅ 我已入场]` 后的 0-Token 12 条结构失效持续跟踪。

| 任务ID | 所属功能 | 具体作业内容与目标产物 | 依据设计 | 前置依赖 | 出口验收标准（`done_when`） | 预估工作量 |
| :---: | :---: | :--- | :---: | :---: | :--- | :---: |
| `W3-01` | `F07` | 实现 `src/delivery/formatter.py`（`P1`–`P4` HTML 安全排版、`<=950 字` 自动拆续接消息、`P2/P4` 超时重试自动前置 `（重发 #n）` 标记、`<=64B` 紧凑回调编码）与 `outbox_dispatcher.py`（PG `FOR UPDATE SKIP LOCKED` 抢占 + `AT_MOST_ONCE` vs `AT_LEAST_ONCE` 差异化超时判定） | `DD-F07` §2.3, §3, `F07-P01~04` | `W0-03`, `W2-05` | `TC-F07-N01`, `N03`, `B01`, `B02`, `B03` 全绿；实测向管理员手机发出完整四图 + 卡片无格式错误 | 1.5 天 |
| `W3-02` | `F07` | 实现 `src/delivery/callbacks.py`（`@admin_only` 白名单鉴权、防双击幂等、按钮锁定态改写、上下文回复捕获自定义成交价与误判原因）与 `src/delivery/commands.py`（全部 8 项主动指令：`/macro`, `/analyze`, `/positions`, `/review`, `/mute`, `/health`, `/watchlist`, `/log`） | `DD-F07` §2.1–2.2, `F07-P05~07` | `W3-01` | `TC-F07-N02`, `A01`, `A02` 全绿；手机端实测 8 条指令与全部按钮回调闭环 | 1.0 天 |
| `W3-03` | `F08` | 实现 `src/position_store.py`（持仓 3 状态机、`UNIQUE(rec_id)` 防重绑定、自定义成交价 `±10%` 校验）与 `src/invalidation_monitor.py`（单向阶梯 `MHL/MLH` 动态更新、`INV-LONG/SHORT-001~006` 12 条判据、首次洗盘甄别、4h 防抖与升级穿透、`UI-IMG-05` 失效图、原子入 `TBL-15` `P2` 必达） | `DD-F08` `F08-P01~09` | `W1-03`, `W3-02` | `TC-F08-N01`~`B02` 全绿；20 持仓单次全检耗时 `< 150ms`；绝不输出任何自动下单/移损指令 | 2.0 天 |
| `W3-04` | `F03`/`F05` | 编译 **第二批 P1 增强 `CODE-*` 规则**（约 36 条：5 连强柱拦截、TR FBO 连损 2 次熔断、Surprise Bar 五型分类、Give-up 3-Bar、开盘 `K1/K7/K12/K18` 锚定）并回归美股盲测集 | `code_compilation_backlog.md` | `W3-03` | 全量单测与美股 10 题盲测零退化 | 1.0 天 |

---

### Phase 4：双轨反推 MFE/MAE、复盘演进闭环与混沌联调（对应 `F09` + 全系统 E2E）

**入口条件**：Phase 3 验收通过。  
**阶段目标**：上线脱离人工按钮依赖的双轨 MFE/MAE 统计与周度归因提案、只读离线重放器，完成 `src/main.py` 全服务总装与生产级混沌故障演练。

| 任务ID | 所属功能 | 具体作业内容与目标产物 | 依据设计 | 前置依赖 | 出口验收标准（`done_when`） | 预估工作量 |
| :---: | :---: | :--- | :---: | :---: | :--- | :---: |
| `W4-01` | `F09` | 实现 `src/review/mfe_mae_tracker.py`（轨道 A：`1H` 行情反推入场四态机 `INFERRED_FILLED/MISSED_RUNAWAY/FRONT_INVALIDATED/EXPIRED`；轨道 B：`UNRESPONDED` vs `SKIPPED` 分离 + 2h 静默补录提醒；每日 `5/10/20` 日复权 MFE/MAE 与 `alert_saved_r` 避险价值结算） | `DD-F09` `F09-P01~03` | `W1-02`, `W3-03` | `TC-F09-N01`~`N03`, `B01`~`B03` 全绿 | 1.5 天 |
| `W4-02` | `F09` | 实现 `src/review/postmortem.py`（周度双轨多维聚合、`VETO` 影子单对比、四层归因提案落库 `TBL-13` 与入 `TBL-15` 发 `P3`）与 `tools/replay_run.py`（强制只读 PG 角色 + 禁发 Bot 离线对比 Diff） | `DD-F09` `F09-P04~08` | `W4-01` | `TC-F09-A01`（只读拦截写操作 `ERR-F09-004`）通过；重放历史 `run_id` 输出精确前后对比 | 1.0 天 |
| `W4-03` | 全链路总装 | 编写 `src/main.py` 串联全部 8 大常驻协程服务 + 完整 Docker Compose 部署编排（App + PostgreSQL 16 + 日志卷 + 备份脚本）；编写端到端集成测试 `tests/integration/test_e2e_pipeline.py` | `SPEC-001` `BF-00`, `DD-F10` | `W4-02` | 从模拟电报+行情收盘 → 发 P1 → 点入场 → 触发破位 → 发 P2 → 算 MFE/MAE 全链路一次跑通 | 1.0 天 |
| `W4-04` | 混沌演练 | **6 项生产级故障混沌演练**：① Alpaca 429 降级 Polygon/yfinance；② 注入双源 `0.5%` 价差触发 `ERR-F02-007` 熔断；③ 模拟 `ReadTimeout` 确认 `P1` 停发、`P2` 自动带 `（重发 #1）` 重试送达；④ 强杀消费者协程验证 `F10` 30s 回收租约与自动重启；⑤ 触发日预算 100% 验证 0-Token 持仓监控照常运行；⑥ `SIGINT` 15 秒优雅停机 | `DD-F02`, `DD-F07`, `DD-F10` | `W4-03` | 6 项演练全部符合预期，形成《混沌演练验收记录》 | 0.5 天 |

---

### Phase 5：5 个美股交易日影子试运行（Dry-Run）与正式投产

**入口条件**：Phase 4 全部自动化测试与 6 项混沌演练 100% 通过。  
**阶段目标**：在真实美股交易时段无人值守连续运行 5 个完整交易日，量化验证稳定性与信号质量，通过后正式投产。

| 任务ID | 所属功能 | 具体作业内容 | 验收指标（`GO / NO-GO` 门禁） | 预估周期 |
| :---: | :---: | :--- | :--- | :---: |
| `W5-01` | 实盘影子运行 | 接入真实公开财经频道 + 真实 Alpaca/Finnhub 行情，连续运行 **5 个美股交易日**（包含至少 1 次盘中 `1H` 下钻、1 次 `1D` 全池扫描、模拟几笔点击 `[✅ 我已入场]` 实测 `F08` 跟踪） | ① 0 次进程崩溃、0 次 PostgreSQL 锁报错；② 0 次重复推送 `P1`；③ 100% 闭合柱零滞后缺洞；④ 稳态内存 `< 350 MB` | 5 个交易日 |
| `W5-02` | 质量人工抽检 | 逐条人工复核 5 日内产出的全部 `P1` 建议、`VETO` 影子单与 `P2` 预警的图表质量、页码溯源准确度与反证说服力 | 规则违例率 `0%`（Layer-3 零漏网）；卡片移动端 3 秒可读；`P2` 预警延迟 `< 3s` | 第 5 日盘后 |
| `W5-03` | 首期复盘演练 | 执行首次周日 `/review` 与 `tools/replay_run.py`，验证双轨 MFE/MAE（5 日窗口）与归因提案生成 | 轨道 A 反推状态准确无误；轨道 B 2h 漏点提醒触发正常 | 周日复盘 |
| `W5-04` | 正式投产与交接 | 根据试运行微调频道权重与自选股池，按需开启第三批 `CODE-*` 微调规则，锁定 `v2.2.1-prod` Git Tag 进入常规运行 | 签署上线确认，开启每周日固定 15 分钟复盘迭代节奏 | 0.5 天 |

---

## 5. 94 条 `CODE-*` 规则分批编译排期策略

为避免在 Phase 1 一次性堆砌 94 条规则导致复杂度失控与过度拟合，按“先主干、后增强、再微调”分三批编译：

| 批次 | 对应阶段 | 规则数量 | 覆盖核心清单（源自 [code_compilation_backlog.md](../../knowledge/code_compilation_backlog.md)） |
| :---: | :---: | :---: | :--- |
| **P0 · 主干必编** | Phase 1 (`W1-03`/`W1-06`) & Phase 3 (`W3-03`) | **~28 条** | 单 K 强度与反转柱（`CODE-08-01~06`）、`50% PB` & `Endless PB`（`09-02/04/05`）、缺口四分型与 `MAG-20`（`11-01~06`）、四分类模糊降级窄通道（`12-01~03`）、`MHL/MLH` 阶梯（`14-01`, `46-01`）、窄通道/TTR 禁单（`17-01/03`, `43-01`）、TR 三分法（`19-02`, `47-01`）、`MTR` 10 根门槛与 `2MM` 赔率（`21-01/03`, `38-01`）、12 条 `INV-*` 失效核验（`22-06`, `27-02`, `38-02/03`） |
| **P1 · 高价值增强** | Phase 3 (`W3-04`) | **~36 条** | 买卖压评分（`10-01~03`）、阶梯形态 `Stairs` & `Final Flag`（`13-04`, `14-04`, `23-01`, `43-02`）、`Give-up 3-Bar` & `Surprise Bar` 五型（`15-02~05`）、通道 5 连强柱拦截 & 20 根最大 K 高潮（`16-01~06`）、`Micro Channel` 首次破位（`17-02`）、`50% PB + EMA20` 共振（`22-04`）、五连阴/四连阳禁挂反向单（`22-01`, `23-02`）、TR FBO 连损 2 次熔断（`47-03`）、美股开盘 `OCHL/K1/K7/K12/K18` 与跳空定势（`48-01~03`） |
| **P2 · 实盘数据驱动微调** | Phase 5+（周度复盘按需） | **~30 条** | 其余细分形态边缘变体（如扩张三角形分型 `26-01`、窄通道晚期豁免细分、宽通道外沿微型双顶细分 `18-02` 等），依据实际 MFE/MAE 归因按需开启并跑黄金集回归验证 |

---

## 6. 关键工程风险与应对预案

| 风险项 | 概率 / 影响 | 预防与兜底措施 |
| :--- | :---: | :--- |
| **Alpaca 免费 IEX 盘中小时柱极值与全市场 SIP 偶有微小偏差** | 中 / 中 | `F02-P10` 对命中候选股做双源交叉校验（收盘 `>0.3%` / 极值 `>0.6%` 阻断告警）；首批聚焦高流动性大盘龙头股与核心 ETF（价差极小） |
| **公开电报频道 `t.me/s/` 页面 HTML 结构偶发微调** | 中 / 低 | 独立封装 `public_web_adapter.py` 解析器并加单测快照；预留自建 RSSHub 与严格只读 Telethon 备选通道随时切换 |
| **高阶多模态推理耗时偏长或遇到外部限流** | 中 / 低 | 默认走 Antigravity 原生订阅（\$0 费、无外部账单风险）；EventBus 独立队列确保慢推理绝不拖慢 `F02` 行情同步与 `F08` 0-Token 持仓失效预警 |
| **94 条 `CODE-*` 编译过多导致过度过滤“零信号”** | 中 / 中 | 分 P0/P1/P2 三批上线；每批必跑 10 题美股盲测（同时考核机会召回率与陷阱拦截率），杜绝“把好机会一刀切杀光” |
| **Windows 本地电脑休眠/断网导致夜间或盘中漏跑** | 高 / 中 | 明确配置本机电源不休眠；支持随时用 `docker-compose.yml` 一键平滑迁移至低配海外 Linux VPS（2C2G 即可跑满全套）实现真正 24/7 |

---

## 7. 建议的立即开工第一步

完成人工准备清单第 1 项（确认本机 Docker 可用或已装 PostgreSQL 16）与第 3 项（确认首批 10–20 只美股自选股代码）后，建议立刻按序启动：
1. **`W0-01` ～ `W0-04`（Phase 0，预计 3 天）**：拉起 PostgreSQL 16 底座、建齐 15 张表与 `TBL-15` 事务发件箱、跑通全部基础设施单测；
2. 紧接切入 **`W1-01` ～ `W1-07`（Phase 1）**：拉通官方美股行情与财报、编译 P0 核心规则并完成 10 题美股盲测冲刺 `100%` 理解度。
