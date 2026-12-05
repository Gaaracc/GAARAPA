# F05 功能详细设计书：节点 B 纯 PA 洁净室视觉分析与 Layer-3 硬校验熔断循环

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `DD-F05` |
| **功能编号 / 名称** | `F05` · `PURE_PA_VERIFY_LOOP`（节点 B 纯 PA 洁净室视觉分析与 Layer-3 硬校验熔断循环） |
| **对应业务流程** | [01_BUSINESS_FLOW_DESIGN.md · BF-05](../01_BUSINESS_FLOW_DESIGN.md#5-功能-f05-业务流程节点-b-纯-pa-洁净室视觉分析与-layer-3-硬校验熔断循环bf-05) |
| **上游参考文档** | [00_README_SPEC_INDEX.md](../00_README_SPEC_INDEX.md)、[03_dd_pa_knowledge_and_validator.md](../../design/03_dd_pa_knowledge_and_validator.md)、[04_dd_agent_loop_and_graph.md](../../design/04_dd_agent_loop_and_graph.md)、[pa-chart-analysis-workflow SKILL](../../../.agents/skills/pa-chart-analysis-workflow/SKILL.md) |
| **目标实现源码** | `src/schemas.py`、`src/llm_vision.py`、`src/validator.py`、`src/pipeline.py` |
| **依赖知识与规则** | `rules/al_brooks_core.md`、`rules/05_us_equity_mtf_and_invalidation.md`、`F04` 产出的 `KnowledgeBundle` |
| **最终更新日期** | 2026-11-23 |

---

## 1. 功能边界与架构红线

### 1.1 职责范围内（In-Scope）
1. **洁净室物理隔离（Context Firewall）**：在输入进入视觉多模态推理前执行强断言，确保上下文 100% 仅含纯行情数值、多尺度标注图与 `F04` 正反知识包，杜绝任何新闻/电报造成的确认偏见。
2. **先证伪再立论的多模态视觉分析（Layer 2）**：同时支持 **Antigravity 原生推理模式（\$0 额外 API 费，读写 `FS-03` 任务包）** 与 **外部视觉 LLM API 网关模式（Gemini / OpenAI / Anthropic，带 Structured Output 与备选降级）**，强约束输出 V2.2 结构化开仓建议（入场参考区、初始结构失效位、磁体/MM 参考、引用 `card_id` 与原书页码 `[p.XX]`、≥2 条纯技术反证）。
3. **Al Brooks 与美股正股确定性硬校验（Layer 3）**：在本地 Python 中以 0-Token 执行全部几何、盈亏比、红线（`BPA-NEV-001~008` + `STK-NEV-001~002` + 核心 `CODE-*`）与引用真实性校验，输出精确 `Expected vs Saw` 错误清单。
4. **有界修正循环与同错熔断**：严格限制 `max_attempts = 2`（首轮 + 最多 1 次定向修正）；连续出现相同错误签名立即熔断为 `NO_TRADE`；校验全通过后深度冻结并签名（SHA256）交付 `F06`。

### 1.2 绝对禁止事项（Out-of-Scope / 红线）
1. **物理零访问电报与宏观表**：本功能严禁读取 `TBL-02`、`TBL-03`、`TBL-04`、`TBL-05` 或将任何宏观叙事字符串注入 Prompt。
2. **绝不绕过 Layer-3 硬校验**：任何 `has_valid_setup == True` 的视觉分析结果未经 `validator.validate() == passed` 绝不允许发布 `EV-007`。
3. **绝不输出自动止损/止盈执行指令**：所有价位字段明确语义为「建议入场参考区」「初始结构失效参考位」「潜在磁体/MM 参考位」，由用户 100% 自主决策。

---

## 2. 接口与数据结构契约

### 2.1 V2.2 节点 B 强类型输出契约（`PurePASetupV22`）

| 字段名 | 类型 | 必填 | 取值约束 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `has_valid_setup` | `bool` | 是 | `True / False` | 仅当完全符合 Al Brooks 规则且零红线违例时为 `True` |
| `execution_timeframe` | `Literal` | 是 | `1D \| 1H` | 最终建议所依托的执行周期 |
| `market_cycle_assessment` | `MarketCycle` | 是 | 7 类标准周期枚举 | 视觉结合上下文后的市场周期裁定 |
| `always_in_assessment` | `AlwaysInBias` | 是 | `ALWAYS_IN_LONG \| ALWAYS_IN_SHORT \| NEUTRAL` | Always In 方向裁定 |
| `direction` | `Literal` | 是 | `LONG \| SHORT \| NONE` | `has_valid_setup=True` 时必为 `LONG`/`SHORT` |
| `trade_style` | `Literal` | 是 | `SWING \| NONE`（V2.2 禁用 SCALP） | 波段开仓风格 |
| `setup_name` | `str` | 是 | `1 ~ 80` 字符 | 具体 Al Brooks 形态名（如 `1D 50%PB + 1H H2 双底牛旗`） |
| `signal_bar_label` | `str \| None` | 条件必填 | 正则 `^B(0\|-\d{1,2})$` | 对应 Micro 图编号（`has_valid_setup=True` 时必填） |
| `entry_type` | `Literal` | 是 | `STOP \| LIMIT \| MARKET \| NONE` | 建议介入方式 |
| `entry_zone_low` | `float \| None` | 条件必填 | `> 0` 且 `<= entry_zone_high` | 建议入场参考区下沿（`entry_ref = (low+high)/2`） |
| `entry_zone_high` | `float \| None` | 条件必填 | `> 0` | 建议入场参考区上沿 |
| `initial_invalidation_level` | `float \| None` | 条件必填 | `> 0` | **初始结构失效参考位**（置于 MHL/MLH 或形态极值外侧，用于用户自设止损参考与 `F08` 跟踪） |
| `magnet_target_1` | `float \| None` | 条件必填 | `> 0` | 第一大磁体 / MM 参考区（用于验算 `net R:R >= 2.0`） |
| `magnet_target_2` | `float \| None` | 否 | `> 0` | 延伸磁体 / 2MM 参考区 |
| `invalidation_condition_zh` | `str` | 是 | `>= 8` 字符且含明确数字价位或 K 线收盘条件 | 精确文字失效条件（`F08` 存档参考） |
| `matched_rule_ids` | `list[str]` | 条件必填 | 非空，均存在于 `rules/al_brooks_core.md` | 如 `["BPA-MC-003", "BPA-ENT-001"]` |
| `cited_cards` | `list[CardCitation]` | 条件必填 | `>= 1` 条，每条含 `card_id` 与 `source_pages`（如 `p.94-95`） | 必须全部属于本次 `KnowledgeBundle` 已装包卡片 |
| `visual_case_comparison_zh` | `str` | 否 | 若装包了原书对照图则必填（`>= 15` 字符） | 明确写清实时图更接近正例还是反例及具体哪几根 K 线差异 |
| `trap_exclusion_notes` | `list[str]` | 条件必填 | `>= 1` 条 | 逐条说明已排除 `KnowledgeBundle` 中哪张 `TRAP_WARNING` 卡 |
| `technical_counter_arguments` | `list[str]` | 条件必填 | `>= 2` 条（每条 `>= 12` 字符） | 纯技术面反证理由（移交 `F06` 与宏观反证合并） |
| `rationale_zh` | `str` | 是 | `<= 260` 字符 | 简明中文逐 K 线与大背景推理摘要 |

### 2.2 冻结封装与校验返回契约

#### `FrozenPurePASetup`（通过 `EV-007` 交付 `F06`）
- `run_id: str`
- `symbol: str`
- `setup: PurePASetupV22`（深度拷贝且设为不可变）
- `computed_net_rr: float`（Python 实算净盈亏空间）
- `immutable_payload_sha256: str`（对 `(symbol, direction, execution_timeframe, entry_zone_low, entry_zone_high, initial_invalidation_level, magnet_target_1, matched_rule_ids, cited_cards)` 规范 JSON 计算的 SHA256）

---

## 3. 详细处理逻辑规格（`F05-P01` ～ `F05-P08`）

### `F05-P01` 洁净室上下文防火墙断言
在组装节点 B 请求之前执行强制静态检查：
1. 递归扫描入参 `dict` 所有键名与字符串值，断言不包含任何黑名单关键字（`MacroStateBoard`, `dominant_narrative`, `tg_raw_messages`, `macro_events`, `upcoming_risk_windows`, `untrusted_telegram_data`）。
2. 若命中任一黑名单特征，立刻抛出 `ContextContaminationError (ERR-F05-001)` 并中止流程，绝不允许受污染上下文进入视觉分析。

### `F05-P02` & `F05-P03` 双模式多模态推理接入
- **模式 A（Antigravity 原生订阅模式，\$0 额外 API 费，默认）**：
  - 将洁净 Prompt、压缩结构 JSON、`KnowledgeBundle` 及图片路径清单写入 `FS-03` 待推理槽位，由 Antigravity 原生多模态会话（定时 `/schedule` 或交互触发）按 `pa-chart-analysis-workflow` 读取图表与知识包后写回 `PurePASetupV22` JSON，再由本循环自动接管执行 `F05-P04~P08` 硬校验；
  - `TBL-14` 记录 `provider="antigravity_native"`, `estimated_cost_usd=0.0`。
- **模式 B（外部视觉 LLM API 网关模式，未来 VPS 可选插槽）**：
  - 调用前向 `F10` 检查每日预算未超 100%；
  - 按厂商启用原生 Structured Output（Gemini `response_schema` / OpenAI `json_schema` / Anthropic 强制 Tool Call），附带四尺度实时图 + `<= 2` 组原书对照图；
  - 温度固定 `0.1`，单次超时 `45s`，遇 429/5xx 退避重试 `2` 次（`2s -> 6s`），仍失败切 `fallback_model`。

### `F05-P04` 诚实无机会正常退出门禁
- 当模型输出 `has_valid_setup == False` 时：
  - 仍调用 `validator.validate()` 确认基本字段一致（返回 `passed=True`）；
  - **立即正常结束循环，绝不发起重试**，将 `decision = "NO_TRADE"` 写入 `TBL-08`。

### `F05-P05` Layer-3 确定性硬校验规则全表（`src/validator.py` V2.2 完整版）

所有 `has_valid_setup == True` 的输出必须一次性通过下表全部 **20 条硬规则**；任一条失败均收集为 `ValidationIssue(rule_id, location, expected, saw)`（收集全量错误一次性返回，不半路短路漏报）：

| 编号 | 规则代码 | 校验维度 | 精确 Python 确定性判定逻辑 |
| :---: | :--- | :--- | :--- |
| 1 | `VAL-001` | 价格几何合法性 | `entry_zone_low <= entry_zone_high`；做多必满足 `inv < entry_low <= entry_high < target1 (<= target2)`；做空必满足 `inv > entry_high >= entry_low > target1 (>= target2)` |
| 2 | `VAL-002` / `BPA-EXT-002` | 交易者方程净 R:R | 取 `entry = (entry_low + entry_high)/2`，算 `risk = |entry - inv|`、`reward = |target1 - entry|`、`friction = spread + entry * 2 * commission_bps / 10000`，强制 `net_rr = (reward - friction)/risk >= 2.0` 且 `trade_style == "SWING"` |
| 3 | `VAL-003` / `BPA-EXT-001` | 结构失效宽度 ATR 边界 | `sl_atr = risk / atr_20`；常规必须落在 `[0.30, 3.80]`；若 `ltf_market_cycle in (SPIKE_BULL, SPIKE_BEAR)` 上限放宽至 `5.50`（并附提示等比缩仓 `CODE-41-02`） |
| 4 | `VAL-004` | 入场区现价偏离 | `MARKET` 须 `|entry - current_price| / atr <= 0.35`；`LIMIT`/`STOP` 须 `<= 2.20` |
| 5 | `VAL-005` | 规则 ID 与卡片页码真实性 | `matched_rule_ids` 非空且全属于 `rules/al_brooks_core.md`；`cited_cards` 非空，每张 `card_id` 必须属于本次 `KnowledgeBundle` 且 `source_pages` 匹配 `manifest.yaml` |
| 6 | `VAL-006` | 结构失效位外置保护 | 做多 `inv` 不得高于最近有效 `MHL`/信号结构低点；做空 `inv` 不得低于最近有效 `MLH`/信号结构高点 |
| 7 | `VAL-010` / `BPA-EXT-003` | 失效条件与反证完备性 | `len(invalidation_condition_zh) >= 8` 且含数字正则 `\d`；`len(technical_counter_arguments) >= 2` 且每条 `>= 12` 字符；`len(trap_exclusion_notes) >= 1` |
| 8 | `BPA-NEV-001` | 禁交易 Barbwire 与 TTR | `snapshot.is_barbwire == True` OR `snapshot.is_ttr_low_space == True` → 硬拦截 |
| 9 | `BPA-NEV-002` | 窄通道/强突破/微通道禁逆势 | 当前或 `1D` 大周期为 `SPIKE_*` / `TIGHT_*_CHANNEL` / `is_micro_channel` / `has_continuous_open_gaps` 且 `has_trendline_break == False` 时，硬拦截任何逆势单（含逆势楔形 `CODE-14-03`） |
| 10 | `BPA-NEV-003` | 交易区间三分法 BLSHS | `TRADING_RANGE` 中：无外侧起源大 MTR 豁免时，`0.35 <= range_pos <= 0.65` 硬拦截；`LONG` 且 `range_pos > 0.65` 拦截；`SHORT` 且 `range_pos < 0.35` 拦截 |
| 11 | `BPA-NEV-004` | 信号 K 质量门禁（含 `CODE-08-02` 细化） | `STOP`/`MARKET` 入场：逆势或 TR 反转强制做多 `close_pos >= 0.45` 且非普通十字星（做空 `<= 0.55`）；顺势回调允许 `close_pos > 0.50` 阴线买反转柱 |
| 12 | `BPA-NEV-006` | 宽通道禁首次摸顶/抄底 | 处于 `ALWAYS_IN_LONG`（或 `SHORT`）通道且 `has_trendline_break == False`（未破趋势线/EMA20 且无二次测试/10 根消耗 `CODE-21-01`），硬拦截波段逆势单 |
| 13 | `BPA-NEV-007` | 末期高潮与 2nd Leg Trap 禁追 | `CLIMAX_EXHAUSTION_RISK` 或 `EXHAUSTION_GAP_ALERT`（无窄通道开放缺口好 FT 豁免 `CODE-11-06`）或 `TR_2ND_LEG_TRAP` 时，硬拦截极值顺势追突破单 |
| 14 | `BPA-NEV-008` | TR 同向 FBO 连损 2 次熔断 | 查询 `TBL-09`/`TBL-11` 同标的同周期同一边界假破反转已连续失效 `>= 2` 次（`CODE-47-03`），硬拦截第 3 次反向单 |
| 15 | `STK-NEV-001` | 美股财报静音窗硬拦截 | 非 ETF 正股 `-1 <= days_to_earnings <= 3` 时硬拦截一切新开仓建议 |
| 16 | `STK-NEV-002` | 大幅开盘跳空衰竭禁盲追 | 开盘跳空偏离 `EMA20 > 2.5 ATR` 或处于 `>=20` 根末期且无 `1H` 回测支撑/双底旗形确认时，拦截 `MARKET`/`STOP` 追单；跳空高开后连出 `3–5` 根低收大阴拦截追多（`CODE-48-02`） |
| 17 | `CODE-09-05` | Endless Pullback 禁常规旗形 | `is_endless_pullback == True`（`>= 20` 根回调）时，拦截仅引用常规顺势旗形 `BPA-ENT-001` 且无强突破+好 FT 的单 |
| 18 | `CODE-16-03` | 5 连强柱禁首次通道逆势 | 近 5 根为连续极值收盘逆向强柱（`CODE-22-01` 五连阴禁挂多单 / `CODE-23-02` 3–4 连大阳禁挂空单）时，硬拦截首次反转挂单，要求等第二入场点 |
| 19 | `CODE-46-02` | 宽下降通道前低禁追空 | `BROAD_BEAR_CHANNEL` 中在刚跌破前新低处拦截追空（对称：宽多头通道刚破前高拦截极值追多） |
| 20 | `CROSS-TF-001` | 跨周期强单边硬拦截 | `STAGE2` `1H` 建议方向若命中 `htf_anchors.forbidden_directions`，无条件硬拦截 |

### `F05-P06` / `F05-P07` / `F05-P08` 验证循环状态迁移矩阵、冻结与熔断逻辑

- **`F05-P06`（校验通过深度冻结）**：深度拷贝并计算 `immutable_payload_sha256`，更新 `TBL-08` 后发布 `EV-007`；
- **`F05-P07`（错误签名去重与 `Expected vs Saw` 定向修正）**：生成 `sig = tuple(sorted(f"{rule_id}:{location}"))`，追加 `dead_ends` 并构造定向修正提示供第 2 轮重看；
- **`F05-P08`（同错熔断与诚实收口落盘）**：触发 `SAME_VALIDATION_ERROR_TWICE` / `MAX_ATTEMPTS_EXHAUSTED` 或诚实无机会时，将完整轮次记录与终态 `NO_TRADE` 落盘 `TBL-08`。

| 当前状态 | 事件 / 条件 | 执行动作 | 目标状态 |
| :--- | :--- | :--- | :--- |
| `ATTEMPT_1` | `has_valid_setup == False` | 写 `TBL-08 (NO_TRADE)` | `DONE_NO_TRADE` |
| `ATTEMPT_1` | `validator.passed == True` | 深度拷贝 + 计算 `immutable_payload_sha256` + 写 `TBL-08` + 发布 `EV-007` | `DONE_FROZEN` |
| `ATTEMPT_1` | `validator.passed == False` | 记录错误签名 `sig_1 = tuple(sorted(f"{rule_id}:{location}"))`；追加 `dead_ends`；构造 `Expected vs Saw` 反馈 | `ATTEMPT_2` |
| `ATTEMPT_2` | `has_valid_setup == False` | 写 `TBL-08 (NO_TRADE)`（模型认错放弃） | `DONE_NO_TRADE` |
| `ATTEMPT_2` | `validator.passed == True` | 深度冻结 + 算 SHA256 + 写 `TBL-08` + 发布 `EV-007` | `DONE_FROZEN` |
| `ATTEMPT_2` | `sig_2 == sig_1`（同错） | 标 `circuit_broken=True`, `reason="SAME_VALIDATION_ERROR_TWICE"`，写 `TBL-08` | `CIRCUIT_BROKEN` |
| `ATTEMPT_2` | `sig_2 != sig_1`（仍未通过） | 标 `circuit_broken=True`, `reason="MAX_ATTEMPTS_EXHAUSTED"`，写 `TBL-08` | `CIRCUIT_BROKEN` |

---

## 4. 错误处理与错误码总表

| 错误码 | 触发场景 | 日志级别 | 自动恢复 / 降级动作 | 是否推送告警 | 数据一致性保障 |
| :--- | :--- | :---: | :--- | :---: | :--- |
| `ERR-F05-001` | 洁净室防火墙检测到电报/宏观数据污染 | `CRITICAL` | 立即中止该次推理，抛异常记审计日志 | 是（P4 红警） | 绝不执行受污分析 |
| `ERR-F05-002` | 模型返回非法 JSON 或 Pydantic Schema 校验失败 | `ERROR` | 视同本轮失败；第 1 轮附 Schema 错因重试 1 次，仍败归 `NO_TRADE` | 连续 3 次发 P4 | Trace 保留原始响应哈希 |
| `ERR-F05-003` | 外部视觉 API 超时或 429/5xx 连续失败 | `ERROR` | 退避重试 2 次 → 切 `fallback_model` → 仍败结束本次 | 是（P4 告警） | 不产生残缺冻结产物 |
| `ERR-F05-004` | 触发 `SAME_VALIDATION_ERROR_TWICE` 同错熔断 | `INFO` | 正常业务熔断，安全收口 `NO_TRADE` 落盘 `TBL-08` | 否 | 杜绝死循环与假点位 |
| `ERR-F05-005` | 外部 API 模式当日预算已达 100% | `WARNING` | 拒绝外部 API 调用，自动降级为写入 `FS-03` 供 Antigravity 本地零费分析 | 是（P4 告警） | 费用绝不超支 |

---

## 5. 非功能指标与安全要求
- **Layer-3 校验延迟**：单次全量 20 条硬规则校验耗时 `<= 5 ms`（纯本地内存计算，零 IO）。
- **洁净室审计**：单元测试必须强制验证节点 B 构造出的 `messages` 序列化字节流中零出现电报关键词。

---

## 6. 单元测试与集成测试观点矩阵

| 用例ID | 分类 | 测试场景描述 | 预期结果 |
| :---: | :---: | :--- | :--- |
| `TC-F05-N01` | 正常系 | 首轮输出合法 `1H H2` 多头建议，net R:R=2.4，含 2 条技术反证与合法 `card_id`/页码 | 1 轮通过校验，生成 `immutable_payload_sha256` 并发布 `EV-007` |
| `TC-F05-N02` | 正常系 | 第 1 轮因 `net_rr=1.7` 驳回，第 2 轮改选大磁体使 `net_rr=2.3` 且几何合法 | 第 2 轮通过冻结并记录 2 轮完整 `validation_history` |
| `TC-F05-A01` | 异常系 | 企图在节点 B 入参字典中混入 `MacroStateBoard` 字段 | 防火墙立即抛出 `ERR-F05-001`，零调用推理层 |
| `TC-F05-A02` | 异常系 | 第 1 轮与第 2 轮连续触发 `BPA-NEV-001:has_valid_setup`（铁丝网强行开单） | 立即触发 `SAME_VALIDATION_ERROR_TWICE` 同错熔断输出 `NO_TRADE` |
| `TC-F05-A03` | 异常系 | 模型伪造不存在的 `card_id="CARD-99-99"` 或错误页码 | `VAL-005` 精准报错 `Expected vs Saw` 驳回 |
| `TC-F05-B01` | 边界值 | `net_rr == 1.999` vs `net_rr == 2.000`（扣点差与双边佣金后） | `1.999` 驳回，`2.000` 通过 |
| `TC-F05-B02` | 边界值 | `SPIKE_BULL` 周期下结构失效宽 `4.9 ATR`（常规限 3.8，Spike 限 5.5）vs 宽通道下 `4.0 ATR` | `SPIKE_BULL` 放行并附等比缩仓提示；宽通道驳回 |
| `TC-F05-B03` | 边界值 | 1D 为 `TIGHT_BULL_CHANNEL` 无 TLB，1H 申报 `SHORT` | `CROSS-TF-001` 与 `BPA-NEV-002` 双重硬拦截 |
