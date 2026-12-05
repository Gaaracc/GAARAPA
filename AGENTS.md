# AGENTS.md — 美股 Al Brooks PA + Telegram 宏观交易分析机器人项目地图

本项目是《实时 Price Action + Telegram 宏观交易分析机器人》的正式工程仓库（**V2.2 定稿**：聚焦纯美股正股 + 核心 ETF，`1W/1D` 大周期扫描 + `1H` 精细入场下钻 + 仅给开仓建议与入场后结构失效纯预警 + \$0 额外 API 费优先）。

新会话开始时请优先阅读 [HANDOFF.md](HANDOFF.md) 与 [PROGRESS.md](PROGRESS.md) 获取完整上下文。

## 目录地图

### 架构设计、方案与复盘文档（`docs/`）
- `docs/MASTER_FUNCTIONAL_DESIGN.md` — **V2.2 总功能设计蓝图（当前定稿）**
- `docs/specs/00_README_SPEC_INDEX.md` — **V2.2.1 高颗粒度工程规格书总目录**（含全系统功能清单、PostgreSQL 15 表与 CRUD 矩阵、业务流程泳道图全集 `01_BUSINESS_FLOW_DESIGN.md`、具体实施作业计划书 `02_EXECUTION_WORK_PLAN.md` 与 `detail/DD_F01..F10.md` 10 册功能详细设计书）
- `docs/implementation_plan.md` — Phase 0 ~ Phase 4 总控实施计划与 `done_when` 契约
- `docs/design/00..06` + `03b` — 全套 8 册详细工程设计书（按 Map 模式按需查阅，叠加 V2.2 裁剪，严禁推倒重写）
- `docs/poc1_walkthrough.md` & `docs/blind_btc_10_audit.md` — POC-1 验收报告与真实 BTC 10 日零 API 盲测审计（配图在 `docs/assets/`）
- `docs/study_journal/` — 《Price Action 笔记.pdf》全书 26 章 5 阶段学习日志与理解度追踪

### Al Brooks 知识库与操作规范（`knowledge/`, `rules/`, `.agents/skills/`）
- `Price Action 笔记.pdf` — 228 页原书资料（正文 `p.3–227` + 后记 `p.228`）
- `knowledge/manifest.yaml` — 0-Token 确定性路由总索引（覆盖全部 26 章）
- `knowledge/cards/` — **112 张**无损原子知识卡（`ENTRY_PLAYBOOK` / `DISCRIMINATOR` / `TRAP_WARNING`）
- `knowledge/cases/` — **210 张**高清原图案例 PNG + **210 份**配套 `.md` 标注
- `knowledge/code_compilation_backlog.md` — **94 条**待编译确定性 `CODE-*` 规则清单
- `rules/INDEX.md` + `rules/01..05.md` + `rules/al_brooks_core.md` — 按需加载的浓缩规则索引与核心红线（`BPA-*` / `STK-*` / `INV-*`）
- `.agents/skills/` — 4 个独立 SOP 工作流（`pa-note-distiller`、`pa-knowledge-router`、`pa-chart-analysis-workflow`、`pa-invalidation-monitor-workflow`）

### 代码工程与测试（`src/`, `scripts/`, `tests/`）
- `src/schemas.py` — 全部 Pydantic 强类型数据结构与输出契约
- `src/bpa_engine.py` — Layer 1：确定性 Al Brooks 数学/几何识别引擎（零未来函数）
- `src/chart_renderer.py` — 三尺度金字塔标注图渲染器（Macro / Context / Micro）
- `src/validator.py` — Layer 3：Al Brooks 专属硬校验引擎（Expected vs Saw 反馈）
- `src/llm_vision.py` — Layer 2：多模态视觉 LLM 网关（Gemini Interactions / OpenAI / Anthropic / Offline）
- `src/pipeline.py` — 纯 PA 证据验证循环（最多 2 轮 + 同错熔断 + 冻结产物）
- `src/market_data.py` — 分页长历史拉取 + Parquet 缓存 + 10 题黄金基准案例生成
- `scripts/run_poc1_benchmark.py` — POC-1 一键评测入口（`offline` / `llm` / `live` 三模式）
- `scripts/run_blind_btc_test.py` — 零 API 真实历史盲测脚本
- `scripts/audit_knowledge_base.py` — 全书知识库（112 卡片 / 210 图例 / manifest）完整性审计脚本
- `scripts/extract_pdf_charts.py` — PDF 原图无损提取工具
- `tests/` — 全量单元测试与循环熔断验证

## 架构铁律（不可违背）
1. **零未来函数（No Look-ahead Bias）**：Swing 摆动点仅在右侧确认柱闭合后才可见；所有切片严格截止到 `B0` 闭合时刻。
2. **上下文洁净隔离**：节点 B 纯 PA 分析严禁混入任何外部电报/新闻文本；宏观融合与魔鬼代言人反证仅在节点 B 通过校验并冻结后的节点 C 执行。
3. **写两遍（Guide + Check）**：`Barbwire` 禁单、窄通道禁逆势、震荡区间中轴禁追、未破 EMA20 禁首次逆通道摸顶/抄底（`BPA-NEV-006`）、财报窗与跳空保护（`STK-NEV-*`）、几何合法性与净盈亏比均在 `src/validator.py` 强制代码校验。
4. **验证循环上限**：最多 2 轮（首轮 + 1 次定向修正），连续相同错误签名立即熔断返回 `NO_TRADE`。
5. **人工门禁与不越权**：系统仅给开仓建议与入场后结构失效纯预警；真实下单、SL 与 TP 100% 由用户自主决策。

## 常用命令
```bash
# 运行全部单元测试
uv run pytest -v

# 审计全书 Al Brooks 知识库完整性（112 卡片 + 210 图例 + manifest.yaml）
uv run python scripts/audit_knowledge_base.py

# 运行 POC-1 离线基准（0 API 费用，验证 Layer 1 形态识别 + 三视图渲染 + Layer 3 硬校验）
uv run python scripts/run_poc1_benchmark.py --mode offline

# 运行 POC-1 多模态视觉大模型 10 题盲测（需配置 .env 中的 API Key）
uv run python scripts/run_poc1_benchmark.py --mode llm

# 拉取真实长跨度数据并运行实时切片分析
uv run python scripts/fetch_real_data.py --symbol BTC/USDT
uv run python scripts/run_poc1_benchmark.py --mode live --symbol BTC/USDT
```
