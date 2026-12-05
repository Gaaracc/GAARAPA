---
name: pa-chart-analysis-workflow
description: >-
  End-to-end operational procedure for analyzing US equity multi-timeframe charts (1W/1D scan -> 1H drill-down), enforcing pure-PA context isolation, counter-evidence verification against routed atomic cards, Layer-3 deterministic validation with circuit breaking, and traceable card/page citations.
  Use whenever evaluating a US stock chart to produce an entry recommendation (LONG, SHORT, or NO_TRADE).
---

# 美股两段式看图推理与校验溯源规程（`pa-chart-analysis-workflow`）

本 Skill 专职规定**实际分析美股多尺度 K 线图、执行两段式下钻、对照知识包推理、通过代码硬校验并输出可追溯开仓建议的标准流程**。  
**铁律：本 Skill 只管看图流程与纪律，具体交易细则必须 100% 从 `pa-knowledge-router` 装包进来的 `knowledge/cards/` 中动态读取。**

---

## 一、三大不可违背的纪律门禁

1. **纯 PA 洁净隔离（Context Firewall）**：
   - 在纯 PA 结论通过 Layer-3 硬校验并深度冻结之前，**严禁读入任何 Telegram 新闻、宏观状态板、社交媒体或基本面评论**；
   - 宏观共振与魔鬼代言人复核必须在纯 PA 结论冻结后、于独立上下文阶段执行，且无权篡改已冻结的技术参考位。
2. **两段式条件门禁（Stage 1 → Stage 2）**：
   - 必须先完成 `Stage 1（1W Macro + 1D Context + 1D Micro）` 全景审核与正股前置门禁（财报窗、大盘基准状态）；
   - 若 Stage 1 判定无高价值机会战区或触碰禁单条件，**立即终止并输出 `NO_TRADE`，禁止强行下钻 `1H` 找单做**。
3. **先证伪，再立论（Trap-First Reasoning）**：
   - 阅读 `pa-knowledge-router` 装包进来的原子卡片与原书视觉对照图时，**必须先逐条核对配对进来的 `TRAP_WARNING` / `DISCRIMINATOR` 卡片**；
   - 只有在明确排除陷阱条件后，才允许依据 `ENTRY_PLAYBOOK` 卡片给出开仓建议。

---

## 二、标准 6 步看图执行流程

### Step 1 · 准备多尺度图表与 Layer-1 场景指纹
1. 确认所有行情切片严格截止到最新已闭合 K 线（零未来函数，严禁使用跳动中的未闭合尾柱）。
2. 检查 Stage 1 三尺度图（`1W` Macro + `1D` Context + `1D` Micro）及 Layer-1 输出的结构快照与正股上下文（财报倒计时、大盘基准状态）。

### Step 2 · 调用 `pa-knowledge-router` 装包（Stage 1）
1. 按 Stage 1 场景指纹调用 `pa-knowledge-router`（`STAGE1_HTF` 模式），获取常驻宪法、命中原子卡片及视觉对照图。
2. 逐条核对命中卡片中的「实盘看图逐条核对清单（Checklist）」，判定：
   - 当前大周期是否进入高价值机会战区？
   - 大周期允许的交易方向（仅多 / 仅空 / 双向 / 观望）？
   - 需要投影到小周期的关键大级别锚点价位（通道边界、回调分位、均线、前高前低/缺口边沿）。

### Step 3 · 条件触发 Stage 2（`1H` 精细入场下钻）
仅当 Step 2 明确命中大周期机会战区时执行：
1. 渲染叠加了 `1D` 关键锚点线的 `1H` Context + `1H` Micro 标注图。
2. 再次调用 `pa-knowledge-router`（`STAGE2_1H_DRILLDOWN` 模式）加载 `1H` 精细入场与开盘/信号 K 卡片。
3. **跨周期冲突检查**：核验 `1H` 拟入场方向是否违背 `1W/1D` 强单边约束；若有硬冲突，立刻否决。
4. 若 `1H` 尚未出现合格信号 K 或二次确认，输出 `WAIT / WATCHLIST`（持续跟踪），绝不抢跑。

### Step 4 · 视觉对照与逐条推演
1. 若路由器附带了原书视觉对照图（`knowledge/cases/`），将实时图与原书正反图并列对比，在推理中**明确写出当前图形更接近正例还是反例、具体差异在哪几根 K 线**。
2. 确定核心输出字段（仅开仓建议，不代管用户下单与止盈止损）：
   - 方向（`LONG` / `SHORT` / `NO_TRADE`）；
   - 建议入场参考区（`Entry Zone`）与入场方式；
   - **初始结构失效参考位（`Invalidation Level`）**及精确到价位/收盘的文字失效条件；
   - 潜在磁体与等距测量参考区（`Magnet / MM Reference`）；
   - **强制反证**：至少 2 条可能导致该判断失效的纯技术反面理由。

### Step 5 · Layer-3 Python 硬校验与熔断循环
1. 将结构化输出提交 `src/validator.py` 执行确定性校验（几何合法性、净盈亏空间、规则编号真实性、红线一票否决、正股财报窗与大盘共振校验）。
2. 若校验不通过：阅读精确的 `Expected vs Saw` 报错信息，**最多进行 1 次定向重看与修正**；
3. **同错熔断**：若第 2 轮仍不通过、或触发连续相同错误签名，立即强制熔断返回 `NO_TRADE`，绝不绕过校验器。

### Step 6 · 冻结纯 PA 结论与强制页码溯源交付
1. 校验通过后深度冻结纯 PA 产物（只读），再交由独立宏观融合环节叠加美股宏观状态板与魔鬼代言人审查。
2. 最终交付的每一条核心依据，**必须显式附带引用的 `card_id` 与原笔记页码 `[p.XX]`**，确保用户 1 秒即可回溯核查。
