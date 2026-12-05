# 05 · Step 5 详细设计书：Telegram 交互推送、模拟盘自动盯盘与复盘升级闭环

> **所属层级**：Human Gate（不可撤销人工门禁） + Feedback & Learning Loop（以实盘模拟绩效驱动系统持续进化）  
> **核心目标**：让你在手机或电脑 Telegram 上 3 秒看懂机会与风险，一键记录反馈；同时后台自动用严格、保守的规则跑通模拟盘结算，用冷冰冰的净 R 数据驱动 PA 规则和宏观权重的迭代。

---

## 1. Telegram Bot 推送与交互设计（`src/delivery/tg_bot.py`）

### 1.1 告警四级分流（避免信息疲劳）
1. **P1 · 交易计划推送（`APPROVE_FULL` / `APPROVE_REDUCED_SIZE`）**：发送 `plan_view.png` 标注图 + 结构化中文卡片 + 交互按钮。
2. **P2 · 在途持仓突发风险预警（`HIGH_IMPACT_MACRO` 命中当前 `OPEN`/`PENDING` 模拟单）**：当你在追踪一笔 `XAUUSD LONG`，而电报突然爆出 5 级重磅鹰派消息时，10 秒内推送紧急风险提醒，辅助你手动决定是否减仓或推保本。
3. **P3 · 模拟盘结算简报**：当某笔追踪中的模拟单触发入场、命中 TP1/TP2 或触及止损时，发送一行静默消息（`disable_notification=True`），不打扰日常工作。
4. **P4 · 系统健康告警**：Telethon 断线超 10 分钟、日预算达 80%/100%、行情 Provider 连续超时等运维异常。

### 1.2 P1 交易计划推送卡片模板
随标注 K 线图 `plan_view.png` 一起发送（Caption 严格控制在 950 字符内确保单条图文完整呈现）：

```text
🟢 [XAUUSD | 15m] 做多计划 · 建议仓位 1.0R
━━━━━━━━━━━━━━━━━━━━━━
📌 策略模型：PDH扫损回踩确认 (PA-ENT-003)
🧭 宏观共振：✅ 顺风共振 (RISK_OFF · 黄金偏多)
📊 代码实算净盈亏比：2.65R (已扣点差)

🎯 交易价位 (LIMIT 挂单 | 有效期 4h)
• 入场价：2642.50
• 止损位：2636.80 (-5.70 / 1.1 ATR)
• 目标 1：2657.60 (+2.65R · 建议平半仓移保本)
• 目标 2：2668.00 (+4.47R)
• 提前失效：15m 实体跌破 2638.00 则取消挂单

📐 纯 PA 依据 (隔离新闻独立判定)
• 4H 多头结构完整，回调至前日高点转化支撑区
• B0 收出强下影线看涨吞没，下破亚洲盘低点后迅速收回

🌍 宏观主线 & 魔鬼代言人挑刺
• 支撑：美债收益率回落 + 避险情绪升温
• ⚠️ 反证1：距纽约开盘仅 35 分钟，开盘初段易有二次洗盘
• ⚠️ 反证2：4H 左侧 2658 附近存在前高阻力堆叠

🆔 Run: #20261121-042 | PaperTrade #18
```

下方挂载 **Inline Keyboard 交互按钮**：
- `[✅ 我已跟单]` → callback: `fb:18:TAKEN`
- `[⏭️ 跳过观察]` → callback: `fb:18:SKIPPED`
- `[❌ 判定误判]` → callback: `fb:18:FALSE_SIGNAL`（点击后 Bot 自动回复一条提示：“请直接回复本条消息写一句误判原因，将自动录入复盘学习库”）
- `[🔍 查看完整 Trace]` → callback: `trace:20261121-042`（返回加载的规则 ID、校验轮次、Token 消耗及完整电报事件摘要）

### 1.3 主动交互指令集（仅响应 `TG_ADMIN_CHAT_ID`）

| 指令 | 功能说明 |
| :--- | :--- |
| `/macro [crypto\|fx_gold\|us_equity]` | 查看当前实时宏观状态板、主线叙事、活跃高权重事件及即将到来的静音风险时间窗 |
| `/analyze <SYMBOL> [TF]` | 绕过定时触发，立即按完整 `节点B -> 硬校验 -> 节点C` 链路跑一次指定品种分析并回传图文 |
| `/paper [7d\|30d\|all]` | 查看模拟盘当前 `PENDING`/`OPEN` 列表，以及胜率、总净 R、期望值、最大连亏、按市场与规则 ID 的分项绩效 |
| `/mute <1h\|4h\|12h\|off>` | 暂停非 P4 推送（后台依然持续采集电报、更新状态板与结算在途模拟单） |
| `/postmortem` | 生成最新一期复盘归因摘要与待审规则升级建议列表 |
| `/health` | 查看 6 个后台协程存活状态、各市场最新 K 线时间戳、今日已用 Token 美元预算 |

---

## 2. 模拟盘自动盯盘状态机（`src/paper/tracker.py`）

为了杜绝“回测看起来很美、实盘全是幻觉”，模拟盘引擎采用**极度保守的现实撮合规则**。

### 2.1 模拟单完整 8 状态流转图

```mermaid
stateDiagram-v2
    [*] --> PENDING: LIMIT / STOP 挂单计划推送
    [*] --> OPEN: MARKET 市价计划推送 (按实时 ask/bid 立刻成交)

    PENDING --> EXPIRED: 超过有效K线数/有效期未触发
    PENDING --> CANCELLED: 未成交前价格先触及失效位/SL 或人工取消
    PENDING --> OPEN: 价格触及挂单价 (含点差缓冲)

    OPEN --> CLOSED_SL: 触及止损价 (同根K线先撞SL优先)
    OPEN --> HIT_TP1: 触及 TP1 (按配置平半仓锁定利润, 剩余仓位 SL 移至保本 BE)
    OPEN --> CLOSED_TP: 单目标模式直达 TP1

    HIT_TP1 --> CLOSED_BE: 剩余半仓回撤触及保本价
    HIT_TP1 --> CLOSED_TP: 剩余半仓触及 TP2 (全额止盈结算)
```

### 2.2 四条严苛撮合铁律（防止虚高胜率）
1. **买卖价差真实计入**：
   - 做多入场按 `ask`（或 `price + spread/2`），止损/止盈平多按 `bid`；
   - 做空入场按 `bid`，平空按 `ask`。
   - 额外扣减 `instruments.yaml` 配置的双边手续费 `2 * commission_bps`。
2. **同 K 线碰撞保守原则（Conservative SL-First）**：
   - 如果因短时断网补拉 K 线，发现某一根 1m/15m K 线同时覆盖了 `SL` 和 `TP1`，在无法确认精细 Tick 顺序时，**一律按先触及止损（`CLOSED_SL`）结算**，绝不往对自己有利的方向猜。
3. **跳空滑点真实结算**：
   - 美股隔夜跳空或周末外汇跳空直接越过止损价时，按**实际开盘价**（而不是理想止损价）结算真实亏损，可能出现 `-1.4R` 而非理论 `-1.0R`。
4. **未成交先行失效（Front-run Invalidation）**：
   - 限价挂单尚未回调成交前，价格就先打到 `TP1` 或破坏了 `SL` 结构，自动转 `CANCELLED`，杜绝事后马后炮成交。

### 2.3 净 R 倍数计算公式
设单笔初始计划风险距离为 $D_{\text{risk}} = |\text{Entry} - \text{SL}|$，总摩擦成本为 $C_{\text{friction}} = \text{spread} + \text{Entry} \times 2 \times \text{commission\_rate}$：
- **单笔平仓净 R**：
  $$R_{\text{net}} = \frac{\text{sign} \times (\text{Exit}_{\text{actual}} - \text{Entry}_{\text{actual}}) - C_{\text{friction}}}{D_{\text{risk}}}$$
- **分批平仓净 R（TP1 平 50% + 余仓移保本追踪 TP2）**：
  $$R_{\text{net}} = 0.5 \times R_{\text{TP1, net}} + 0.5 \times R_{\text{rem, net}}$$
- 若节点 C 给出 `APPROVE_REDUCED_SIZE (0.5R)`，则在计算组合账户贡献时记录 `weighted_r = 0.5 * realized_r`，客观量化“宏观减仓”到底提升了还是拉低了资金曲线！

---

## 3. “每次失败升级系统”复盘闭环（`src/paper/postmortem.py`）

落实文章核心思想：**Every Failure Should Upgrade the System**——不修单次输出，而是修“导致这类失败的系统层级”。

### 3.1 自动绩效归因维度
每周日 UTC 22:00（或执行 `/postmortem`）自动汇总过去 7/30 天已结算模拟单与人工标红的 `FALSE_SIGNAL`：
1. **按规则 ID 统计**：列出每条 `PA-ENT-*` 的触发次数、胜率、平均 R、期望值；连续 5 次期望值为负的规则自动标黄预警。
2. **按宏观共振统计**：对比 `ALIGNED` vs `NEUTRAL` vs `CONFLICT_MINOR` vs 被 `VETO` 影子单的实际表现，检验电报宏观信号质量与各频道准确度（为频道权重调优提供数据依据）。
3. **按市场与时段统计**：对比加密 / 外汇黄金 / 美股，以及 Asia / London / NY 时段盈亏分布。

### 3.2 结构化归因与升级流程
对亏损单及用户标红误判单，结合 `analysis_runs` Trace 生成归因草案写入 `postmortem_lessons`：
- **Harness 数据缺失**（如当时没把某高周期关键位画出来）→ 提案升级 `indicators.py` 或 `chart_renderer.py`；
- **PA 规则模糊**（如某形态边界没写清导致模型反复误认）→ 提案修订 `knowledge/pa_rules/*.md` 并把该案例加入 `knowledge/golden_cases/`（确保以后永不重犯！）；
- **硬校验遗漏**（如允许了不合理的止损/逆势）→ 提案在 `validator.py` 增加一条确定性规则；
- **电报噪音频道**（某频道频繁提供反指或假消息）→ 提案在 `telegram_channels.yaml` 下调权重或移出白名单。

> [!IMPORTANT]
> **人工审批演进原则**：`postmortem.py` **只生成升级建议提案，绝不自动修改规则文件或代码**。你审阅确认后，再将变更提交版本库并跑一遍 `tests/golden_eval` 回归，保证系统越用越稳、绝不悄悄跑偏。
