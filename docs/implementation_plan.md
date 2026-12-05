# 实时 Price Action + Telegram 宏观交易分析机器人：总控实施计划与设计书目录

## Goal Description

构建一套**事件驱动、24/7 常驻、完全遵循用户本地 Price Action 交易方法，并融合 Telegram 财经频道实时宏观基本面**的跨资产交易分析机器人（覆盖**加密货币、外汇/黄金/指数 CFD、美股/ETF**），实现图文交易计划推送、人工交互反馈与模拟盘自动追踪复盘闭环。

本方案摒弃 [E:\TradingAgents](file:///E:/TradingAgents) 的“离线批处理 + 12 节点多空嘴炮辩论”架构，全面落地 **Harness（环境与护栏）→ Loop（证据与熔断）→ Graph（隔离上下文 3 节点）→ Human Gate（不可撤销人工门禁）** 的工程体系。

---

## 详细设计书体系总目录（全套 7 册）

为便于逐模块评审并直接指导编码落地，已将总体技术方案、每一步功能详细设计、Al Brooks 专项识别引擎、以及后续扩展预留拆分为 **8 册独立工程设计书**：

| 编号 | 设计书文档 | 覆盖范围与核心产物 |
| :---: | :--- | :--- |
| **00** | [00_technical_architecture.md](./design/00_technical_architecture.md) | **总体技术方案与系统架构**：技术栈选型依据、单进程多协程运行时拓扑、全局类型化 `EventBus` 协议、`.env` + YAML 配置体系、SQLite WAL 物理策略、Prompt Injection 与只读安全架构、Windows/Docker 双部署拓扑 |
| **01** | [01_dd_macro_telegram_engine.md](./design/01_dd_macro_telegram_engine.md) | **Step 1：Telegram 实时财经采集与宏观状态板引擎**：Telethon 只读监听防风控、频道分层配置、三级 0-Token 预筛与 SimHash 跨频道去重加权、分资产方向 `MacroEvent` 抽取、增量状态板与 TTL 过期、高冲击事件广播 |
| **02** | [02_dd_market_data_and_charting.md](./design/02_dd_market_data_and_charting.md) | **Step 2：跨资产统一实时行情、时段锚点与多周期标注绘图引擎**：Crypto(CCXT)/FX-Gold(MT5+TwelveData)/US-Equity(Polygon+yfinance) 统一 Provider、UTC 闭合校验、Session 流动性锚点（PDH/PDL/Asia/London/NY）、0-Token 双轨触发与冷却防抖、`mplfinance` 高清标注图 |
| **03** | [03_dd_pa_knowledge_and_validator.md](./design/03_dd_pa_knowledge_and_validator.md) | **Step 3A：本地 Price Action 知识编译与“写两遍”硬校验引擎**：文档/PDF/截图/口述/Pine Script 四类资料入库流水线、规则地图与编号规范（`PA-*`）、Pine 无未来函数转译与对齐验证、通用几何与风控硬校验规则、黄金案例验收题库 |
| **03B** | [03b_dd_al_brooks_pa_engine.md](./design/03b_dd_al_brooks_pa_engine.md) | **Step 3B 专项：Al Brooks 价格行为长跨度数据与多形态混合识别引擎**：本地数千根历史 Parquet 冷启动分页拉取、Macro/Context/Micro 三尺度视图金字塔、突破/窄宽通道/不等高双顶底/头肩 MTR/楔形三推/H1-H3 自动数 K 线三层混合识别算法、Al Brooks 专属硬红线（Barbwire/BLSHS/Trader's Equation） |
| **04** | [04_dd_agent_loop_and_graph.md](./design/04_dd_agent_loop_and_graph.md) | **Step 4：隔离上下文 3 节点分析图、证据验证循环与 LLM 网关**：多模型分层路由与日预算熔断、节点 B 纯 PA 洁净室隔离（严禁电报污染）、证据验证 Loop（最多 2 轮 + 同错熔断 + 产物冻结）、节点 C 宏观融合与强制魔鬼代言人四级裁定矩阵、Trace 离线重放调试 |
| **05** | [05_dd_delivery_and_paper_ledger.md](./design/05_dd_delivery_and_paper_ledger.md) | **Step 5：Telegram 交互推送、模拟盘自动盯盘与复盘升级闭环**：四级告警分流、图文卡片与交互按钮反馈、模拟盘 8 状态保守撮合（SL-First + 跳空 + 点差手续费净 R 计算）、按规则/宏观维度自动归因与系统升级提案 |
| **06** | [06_dd_extensibility_and_future_roadmap.md](./design/06_dd_extensibility_and_future_roadmap.md) | **后续开发扩展方向预留设计书**：MVP 预埋的 6 大架构接缝（Seams），详细预留半自动实盘下单（二次确认+风控总闸）、全历史事件驱动回测、经济日历/链上/X 多源情报插件、本地 Web 复盘控制台、交易行为防上头教练及云端分布式演进路径 |

---

## 系统端到端模块依赖总览

```mermaid
flowchart TD
    D0["00 · 总体底座\n(EventBus / Clock / Config / SQLite WAL / LLMGateway)"]
    D1["01 · Step 1\nTelegram 宏观采集与状态板"]
    D2["02 · Step 2\n跨资产行情、时段锚点与绘图"]
    D3["03 · Step 3\n本地 PA 知识编译与硬校验器"]
    D4["04 · Step 4\n3 节点隔离图与证据验证 Loop"]
    D5["05 · Step 5\nBot 图文交互与模拟盘复盘闭环"]
    D6["06 · 预留扩展层\n(日历插件 / 历史回测 / Web台 / 半自动实盘)"]

    D0 --> D1
    D0 --> D2
    D0 --> D3
    D2 --> D3
    D1 --> D4
    D2 --> D4
    D3 --> D4
    D4 --> D5
    D2 --> D5
    D5 -. "预埋接缝 Seams 平滑扩展" .-> D6
```

---

## User Review Required

> [!WARNING]
> **Telegram 读写隔离与风控安全**
> 读取第三方财经频道必须使用 MTProto 客户端（`Telethon`），强烈建议配置**独立小号且严格只读**；推送交易计划和指令交互则使用官方 `@BotFather` 创建的独立 Bot，详见 [00_technical_architecture.md](./design/00_technical_architecture.md) 与 [01_dd_macro_telegram_engine.md](./design/01_dd_macro_telegram_engine.md)。

> [!IMPORTANT]
> **实盘边界与渐进信任策略**
> MVP 阶段**严格不配置任何实盘下单密钥**，只运行“图文计划推送 + 保守规则模拟盘追踪”；半自动下单接口虽已在 [06_dd_extensibility_and_future_roadmap.md](./design/06_dd_extensibility_and_future_roadmap.md) 预留接缝，但建议仅在模拟盘连续稳定跑出正期望值后再考虑启用。

---

## Open Questions

在你审阅完上述 7 册设计书并准备进入编码实施（Phase 1）前，请确认以下 4 项具体环境与资料信息：

> [!IMPORTANT]
> 1. **新建项目根目录路径**：你已新建或计划新建的项目绝对路径是什么（建议同时在 IDE 中设为当前工作区）？
> 2. **本地 PA 资料路径与流派**：文档/PDF、复盘截图文件夹、Pine Script 源文件存放在本地何处？我们将在 Phase 2 优先做一轮规则提取与共审。
> 3. **MVP 首批标的与周期**：先定 3~6 个跨资产主力品种（如 `BTC/USDT`, `XAUUSD`, `EURUSD`, `SPY`）以及你常用的大小周期组合（如 `4H/15M` 或 `D1/1H`）。
> 4. **API 与本地终端现状**：
>    - 首选哪些 LLM API（Fast / Vision PA / Review 三个角色可同家也可混搭）；
>    - 本机 Windows 是否有在运行 **MetaTrader 5**（用于外汇/黄金零延迟免费对接）。

---

## Proposed Changes（分阶段工程交付计划）

按照依赖顺序分 5 个里程碑推进，每完成一个里程碑均须满足 `done_when` 自动化与人工双重验收才进入下一阶段：

| 阶段 | 对应设计书 | 核心代码交付清单 | 阶段完成契约（`done_when`） |
| :--- | :--- | :--- | :--- |
| **Phase 0：工程脚手架与元护栏** | [00](./design/00_technical_architecture.md) | `AGENTS.md`, `PROGRESS.md`, `pyproject.toml`, `.env.example`, `src/core/{clock,event_bus}.py`, `src/storage/{schema.sql,database.py,repositories.py}` | `uv sync` 成功，SQLite WAL 建表与 `EventBus` 单元测试全绿 |
| **Phase 1：实时电报宏观引擎** | [01](./design/01_dd_macro_telegram_engine.md) | `src/macro/{models,tg_listener,prefilter,extractor,state_board}.py`, `config/telegram_channels.yaml`, `src/llm/client.py` | 私有测试频道发消息 5 秒内完成去重/抽取/状态板更新，广告与跨台重复消息 0-Token 拦截 |
| **Phase 2：跨资产行情 + PA 知识“写两遍”** | [02](./design/02_dd_market_data_and_charting.md) · [03](./design/03_dd_pa_knowledge_and_validator.md) · [03B](./design/03b_dd_al_brooks_pa_engine.md) | `src/market/**`, `tools/ingest_pa_knowledge.py`, `knowledge/pa_rules/**`, `src/pa_engine/{indicators,validator}.py`, `config/{instruments,risk_guards}.yaml` | 三类资产实时拉取 UTC 闭合 K 线并渲染清晰双周期标注图；Pine 转译 CSV 误差 `< 1e-6`；10 条硬校验规则边界测试 100% 拦截 |
| **Phase 3：3 节点分析管道 + 黄金题库验证** | [04](./design/04_dd_agent_loop_and_graph.md) | `src/agents/{schemas,pa_analyst,macro_reviewer,pipeline}.py`, `tools/replay_run.py`, `knowledge/golden_cases/**` | 上下文隔离断言通过；Loop 2 次上限与同错熔断通过单测；在你的历史黄金复盘案例集上跑通基准评估 |
| **Phase 4：Bot 图文交互 + 模拟盘闭环 + 容器打包** | [05](./design/05_dd_delivery_and_paper_ledger.md) · [06](./design/06_dd_extensibility_and_future_roadmap.md) | `src/delivery/tg_bot.py`, `src/paper/{tracker,postmortem}.py`, `src/execution/base.py`, `src/main.py`, `Dockerfile`, `docker-compose.yml` | 完整端到端事件流跑通；Bot 图文卡片、内联按钮与 `/macro`/`/analyze`/`/paper` 实测可用；保守模拟盘结算准确；本地与 Docker 双模式可启动 |

---

## Verification Plan

### Automated Tests
```bash
# 1. 全量单元测试（预筛、状态板、行情时段、Pine对齐、10条硬校验、Loop熔断、模拟盘状态机）
uv run pytest tests/unit -v

# 2. 端到端 Mock 集成测试（电报消息 -> 宏观更新 -> 行情触发 -> 节点B/C -> Bot推送载荷 -> 模拟盘结算）
uv run pytest tests/integration -v

# 3. 黄金案例回归评估（使用你本地真实复盘截图与行情切片）
uv run pytest tests/golden_eval -m golden_eval -v
```

### Manual Verification
1. **私密测试频道 + Bot 双向演练**：发送模拟 CPI 突发消息与广告噪音，核对 `/macro` 状态板响应时间、去重效果与 Bot 图文推送/按钮落库。
2. **多资产图表肉眼核对**：对 Crypto / FX-Gold / US-Equity 各执行一次 `/analyze`，将系统生成的双周期标注图与 TradingView / MT5 实盘图逐项核对关键位、PDH/PDL 与时间对齐。
3. **48 小时无人值守稳态运行**：确认断网自动恢复、休市自动静默、日预算控制生效、且内存/SQLite WAL 体积平稳。
