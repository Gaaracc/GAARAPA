# 实时 Al Brooks PA + Telegram 宏观交易分析机器人：完整功能设计蓝图（V2.2 · 美股正股大周期 + 1H 下钻 + 结构失效跟踪定稿）

> **版本定稿说明（V2.2）**：本蓝图在 POC-1 真实 BTC 10 日零 API 盲测（见 [blind_btc_10_audit.md](file:///E:/WORK/PriceAction/docs/blind_btc_10_audit.md)）与 228 页本地《[Price Action 笔记.pdf](file:///E:/WORK/PriceAction/Price%20Action%20笔记.pdf)》完整编译（见 [rules/INDEX.md](file:///E:/WORK/PriceAction/rules/INDEX.md)）基础上，正式锁死以下 **5 项最终产品决策**：
> 1. **纯美股正股 + 核心 ETF**（不覆盖 A 股与港股），大盘共振基准锚定 `SPY / QQQ` + `VIX`；
> 2. **两段式多周期联动（1W/1D 扫描 + 1H 精细入场下钻）**：日常按 `1W` Macro + `1D` Context + `1D Micro(32根)` 扫描大周期战区；一旦大周期出现潜在高价值机会，**自动下钻至 `1H` 周期寻找精细入场点**（如 `1H` 通道底部/顶部、`50% PB` 回调位、`EMA20` 双底/双顶/楔形）；
> 3. **多空双向开仓建议**：同时支持做多（LONG）与做空（SHORT）波段开仓建议；
> 4. **极简精准的「确认入场后结构失效持续跟踪」**：下单、止损（SL）与止盈（TP）全部由用户自主决策；用户在 Telegram 点击 `[✅ 我已入场]` 后，系统**不发自动移保本/时间止损/分批止盈指令**，而是**0-Token 持续跟踪原 Al Brooks 结构是否失效**（`INV-LONG/SHORT-001~006`），一旦破坏立即推送高优「⚠️ 结构失效预警」；
> 5. **0 额外 API 费优先**：90% 确定性底座使用本地免费 Python，高阶视觉分析与宏观合成默认使用 Antigravity 原生订阅（外部 API 仅作未来云端可选预留）。

---

## 第一部分：全局端到端拓扑（V2.2 美股两段式下钻 + 结构失效监控）

```mermaid
flowchart TD
    subgraph P1["本地 24/7 免费常驻层 (Python Daemon, $0 费用)"]
        TG["Telethon 只读监听\n(财经频道白名单)"] --> PF["0-Token 三级预筛\n(清广告/SimHash跨台去重)"]
        PF --> Q_MAC[("待提炼重点电报队列\nSQLite")]

        MKT["美股行情引擎\nyfinance/Alpaca + 财报日历\n(自选股池 + SPY/QQQ/VIX)"] --> PARQ[("本地长跨度 Parquet\n1W 5年 / 1D 5年 / 1H 1年")]
        PARQ --> S1["Stage 1: 大周期 0-Token 扫描\n(1W Macro + 1D Context/Micro\n+ 财报窗/Gap/50%PB/通道)"]
        S1 -- "命中高价值机会战区" --> S2["Stage 2: 自动下钻 1H 几何引擎\n(叠加1D锚点: 通道底顶/50%PB/EMA20)"]
        S2 --> IMG["渲染多尺度高清标注图\n(1W + 1D + 1H Context/Micro)"]
        IMG --> Q_PA[("待分析候选包队列\npending_jobs/")]
    end

    subgraph P2["高阶推理层 (Antigravity /schedule 或手动触发, $0 额外 API 费)"]
        Q_MAC --> A_MAC["节点A: 美股宏观状态板增量更新\n(防注入沙箱, 分板块/个股/大盘)"]
        A_MAC --> MSB[("SQLite: 实时宏观状态板\nMacroStateBoard + 风险静音窗")]

        Q_PA --> A_PA["节点B: 纯 PA 视觉分析员\n(严格屏蔽电报, 按需加载 rules/01..05)"]
        A_PA --> VAL{"Layer-3 Python 硬校验器\n(BPA-NEV-001~008 + STK-NEV-001~003\n最多2轮, 同错熔断)"}
        VAL -- "不通过" --> A_PA
        VAL -- "通过 (冻结纯PA结论)" --> A_REV["节点C: 宏观融合 & 魔鬼代言人\n(读冻结PA + 宏观板 + SPY共振, 找≥2条反证)"]
        MSB --> A_REV
    end

    subgraph P3["交付、入场后结构失效持续监控 & MFE/MAE 复盘 (本地 Python, $0 费用)"]
        A_REV --> BOT["Telegram Bot 开仓建议卡片\n(多尺度图 + 入场区 + 结构失效位 + 反证 + 按钮)"]
        BOT -- "用户点击 [✅ 我已入场]" --> INV["结构失效持续跟踪器\n(0-Token 盯 1H/1D: INV-LONG/SHORT-001~006)"]
        PARQ --> INV
        MSB -- "4-5级反向突发宏观 / 临近财报" --> INV
        INV -- "⚠️ 触发结构失效预警\n(附最新标注图)" --> BOT
        PARQ --> MFE["轻量化 MFE/MAE 复盘统计\n(建议后 5/10/20 交易日极值波动)"]
        BOT -- "人工反馈: 跳过/误判/已平仓" --> PM[("复盘学习库\n周度归因 -> 升级 rules/ 与 validator")]
        MFE --> PM
    end
```

---

## 第二部分：核心模块 V2.2 定稿规范

### 模块 1：美股正股行情、财报日历与两段式触发器
- **数据源与持久化**：美股正股 + 核心 ETF（附大盘 `SPY / QQQ` + `VIX`），首次自动拉取长历史落盘本地 Parquet（`1W` 5 年、`1D` 3–5 年、`1H` 6–12 个月），严格过滤未闭合 K 线并内置美东夏/冬令时与美股休市日历。
- **财报日历自动同步**：拉取并缓存自选股财报日，自动计算 `days_to_earnings`（供 `STK-NEV-001` 拦截新单 & `INV-*-006` 持仓临近财报提醒）。
- **两段式触发（Stage 1 → Stage 2）**：
  - **Stage 1（日线收盘扫描）**：对全自选股池运行 `1W + 1D` Layer-1 几何扫描，筛出进入「大周期机会战区」（通道下/上沿、`50% PB`、`1D EMA20`、突破回踩、大结构双底/双顶/头肩/楔形、区间上下 1/3）的标的；
  - **Stage 2（自动下钻 `1H`）**：仅对命中战区的标的拉取最新 `1H` K 线，把大周期锚点（`1D` 通道边界、`50% PB`、`1D EMA20`、昨日 `O/H/L/C`、跳空缺口边沿）直接投影到 `1H` 图上，寻找精准的低风险多/空入场结构（盘中遇大周期候选区标的可按 `1H` 收盘持续巡检）。

### 模块 2：Al Brooks 228 页知识库与三层混合识别引擎
- **模块化规则卡（已完成编译）**：见 [rules/INDEX.md](file:///E:/WORK/PriceAction/rules/INDEX.md) 及 `01`–`05` 五大专题卡，按需加载保持上下文极度洁净。
- **Layer-1 几何引擎升级清单（吸收 228 页笔记精华）**：
  - 现有能力：零未来函数双档 ATR ZigZag、通道拟合分类、突破与 MM、双顶底、头肩 MTR、三推楔形、自动数 K 线（`H1-H3 / L1-L3`）、`ii/ioi/oo`、`MAG-20`、`Barbwire`；
  - V2.2 升级项：`50% PB` & `61.8%` 自动测算、趋势持续根数与 `20+ 根 Endless Pullback` 计数、**缺口分类器（Breakaway / Measuring / Exhaustion + 传统开盘跳空）**、`Micro Channel`、`Major vs Minor Swing (MHL/MLH)` 分级、`Stairs` 楼梯形态、`Final Flag`、`1D→1H` 跨周期锚点叠加渲染。
- **Layer-3 硬校验红线（11 条核心红线）**：`BPA-NEV-001~008` + `STK-NEV-001~003`（完整定义见 [rules/al_brooks_core.md](file:///E:/WORK/PriceAction/rules/al_brooks_core.md)），外加几何顺序、`net R:R >= 2.0`（以入场参考区 → 结构失效参考位 → 大磁体/MM 测算）、规则 ID 真实性与失效条件完备性校验。

### 模块 3：Telegram 实时宏观状态板与防注入隔离（POC-2 待验证）
- 独立只读 Telethon 小号监听用户财经频道白名单 + 官方 Bot 推送，代码级隔离读写权限。
- 0-Token 广告拦截 + 4 小时滑窗 `SHA256 + SimHash + 实体数值` 跨台去重（累加 `corroboration_count`）。
- 维护美股专属实时宏观状态板（`MacroStateBoard`：美联储/利率/CPI/非农/美债收益率/核心板块与个股重磅催化 + 数据公布前 30m ~ 后 15m 风险静音窗），TTL 自动过期防上下文膨胀。
- 节点 B（纯 PA）与节点 C（宏观融合 & 魔鬼代言人）彻底上下文隔离；节点 C 强制列出 **≥ 2 条反面风险理由**，并叠加 `SPY/QQQ` 大盘共振给出 `APPROVE_FULL (1.0x)` / `APPROVE_REDUCED (0.5x)` / `WAIT` / `VETO`。

### 模块 4：Telegram 开仓建议卡片 & 入场后结构失效持续监控
- **开仓建议卡片（P1）**：附带多尺度高清标注图（`1W/1D` 全景 + `1H` 精细入场图）、方向（LONG/SHORT）、建议入场参考区、**初始结构失效参考位**、上方/下方磁体与 MM 参考区、Al Brooks 规则依据、大盘与 Telegram 宏观共振、≥2 条魔鬼代言人反证，以及交互按钮：`[✅ 我已入场]` `[⏭️ 跳过]` `[❌ 误判标注]` `[🔍 完整 Trace]`。
- **已入场持仓结构失效持续跟踪（P2，V2.2 核心特色）**：
  - 用户点击 `[✅ 我已入场]` 后，进入持续追踪列表（支持手动回复自定义入场价或一键 `[🏁 我已平仓]` 结束跟踪）；
  - 每根 `1H` / `1D` 收盘后 0-Token 自动运行 **12 条 Al Brooks 结构失效规则（`INV-LONG-001~006` / `INV-SHORT-001~006`，详见 [05_us_equity_mtf_and_invalidation.md](file:///E:/WORK/PriceAction/rules/05_us_equity_mtf_and_invalidation.md)）**，分三级预警（黄警-动能退化 / 橙警-趋势转弱或高潮衰竭 / 红警-破 MHL/MLH、连续反向强 K、二次触损、突发宏观或临近财报），触发即附最新标注图推送手机。
- **轻量化复盘闭环（P3）**：对每条发出的开仓建议（含宏观 `VETO` 影子单），自动回溯发出后 **5 / 10 / 20 个交易日的 MFE（最大有利幅度）与 MAE（最大不利幅度）**，并统计结构失效预警的提前避险价值，周度归因反哺 `rules/` 与 `validator.py`。
