# F07 功能详细设计书：Telegram Bot 开仓建议图文推送、用户交互反馈与运维指令

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `DD-F07` |
| **功能编号 / 名称** | `F07` · `TG_DELIVERY_CMD`（Telegram Bot 开仓建议图文推送、用户交互反馈与运维指令） |
| **对应业务流程** | [01_BUSINESS_FLOW_DESIGN.md · BF-07](../01_BUSINESS_FLOW_DESIGN.md#7-功能-f07-业务流程telegram-bot-开仓建议推送交互反馈与运维指令bf-07) |
| **上游参考文档** | [00_README_SPEC_INDEX.md](../00_README_SPEC_INDEX.md)、[05_dd_delivery_and_paper_ledger.md](../../design/05_dd_delivery_and_paper_ledger.md)（叠加 V2.2 裁剪） |
| **目标实现源码** | `src/delivery/tg_bot.py`、`src/delivery/formatter.py`、`src/delivery/callbacks.py`、`src/delivery/commands.py` |
| **配置文件** | `.env`（`TG_BOT_TOKEN`, `TG_ADMIN_CHAT_ID`, `APP_TIMEZONE`） |
| **最终更新日期** | 2026-11-23 |

---

## 1. 功能边界与架构红线

### 1.1 职责范围内（In-Scope）
1. **读写彻底隔离的写端交付网关**：基于 `python-telegram-bot >= 21` 官方 Bot API，承接 `P1`（开仓建议）、`P2`（持仓结构失效预警）、`P3`（周度复盘简报）、`P4`（系统健康/预算告警）四级消息发送。
2. **极简高信息密度图文卡片**：在手机端 3 秒内清晰呈现方向、入场参考区、初始结构失效位、磁体参考区、带 `card_id` 与原书页码 `[p.XX]` 的纯 PA 依据、宏观与大盘共振、≥2 条魔鬼代言人反证以及多尺度高清标注图。
3. **按钮交互与回复状态机**：处理 `[✅ 我已入场]`、`[⏭️ 跳过]`、`[❌ 误判标注]`、`[🔍 完整 Trace]`、`[🏁 我已平仓]`、`[👀 继续持有观察]`、`[❌ 误报标注]` 回调与用户回复（自定义成交价 / 误判理由），严格幂等防双击。
4. **管理员专属主动指令集**：提供 `/macro`、`/analyze`、`/positions`、`/review`、`/mute`、`/health`、`/watchlist` 7 项即时控制指令。

### 1.2 绝对禁止事项（Out-of-Scope / 红线）
1. **严格白名单鉴权**：任何 `effective_chat.id != TG_ADMIN_CHAT_ID` 的入站消息/回调一律静默丢弃零响应（不暴露 Bot 存在与版本信息）。
2. **严禁推送越权执行指令**：卡片与预警文案中**严禁出现**“自动平半仓”“强制移保本”“已自动为您下止损单”等越权措辞；必须明确标注「下单、SL 与 TP 由您本人自主决策」。
3. **严禁违反 Telegram API 协议边界**：单张图片 Caption 严格 `<= 950` 字符（官方上限 1024，留 74 字符安全余量）；任意 `callback_data` 严格 `<= 64 bytes` UTF-8。

---

## 2. 接口与协议规格（回调编码 + 指令定义）

### 2.1 Inline Keyboard `callback_data` 紧凑编码规范（硬约束 `<= 64 bytes`）

统一采用冒号分隔紧凑协议：`{domain}:{id}:{action}`（纯 ASCII，实测最大长度 `<= 28 bytes`）：

| 按钮显示文案 | 所属卡片 | `callback_data` 格式 | 示例（字节数） | 触发动作与下游事件 |
| :--- | :---: | :--- | :--- | :--- |
| `[✅ 我已入场]` | `UI-CARD-P1` | `rec:{rec_id}:ENT` | `rec:1042:ENT` (12B) | 更新 `TBL-09.user_feedback='ENTERED'`，发 `EV-009(ENTERED)` 绑定 `F08`；发回复提示支持填实际成交价 |
| `[⏭️ 跳过]` | `UI-CARD-P1` | `rec:{rec_id}:SKP` | `rec:1042:SKP` (12B) | 更新 `TBL-09.user_feedback='SKIPPED'`，锁定按钮，发 `EV-009(SKIPPED)` |
| `[❌ 误判标注]` | `UI-CARD-P1` | `rec:{rec_id}:FLS` | `rec:1042:FLS` (12B) | 更新 `TBL-09.user_feedback='FALSE_SIGNAL'`，发 `EV-009(FALSE_SIGNAL)` 并引导回复误判原因写入 `TBL-13` |
| `[🔍 完整 Trace]` | `UI-CARD-P1` | `trc:{rec_id}:V` | `trc:1042:V` (10B) | 即时查询 `TBL-08` 回传本次加载卡片、校验轮次、各周期数值摘要与耗时（不改业务状态） |
| `[🏁 我已平仓]` | `UI-CARD-P2` | `pos:{pos_id}:CLS` | `pos:88:CLS` (10B) | 发 `EV-009(CLOSED)` 终止 `F08` 对该持仓监控，锁定按钮 |
| `[👀 继续持有观察]` | `UI-CARD-P2` | `alt:{alert_id}:HLD` | `alt:305:HLD` (11B) | 标记 `TBL-11.user_ack='HOLD_WATCH'`，同条黄/橙警静默 1 周期（红警仍穿透） |
| `[❌ 误报标注]` | `UI-CARD-P2` | `alt:{alert_id}:FAL` | `alt:305:FAL` (11B) | 标记 `TBL-11.user_ack='FALSE_ALERT'`，引导回复误报说明写入 `TBL-13` 归因库 |
| `[✅ 补记已入场]` | 漏点提醒 | `rec:{rec_id}:LENT` | `rec:1042:LENT` (13B) | 补录入场（与 `rec:id:ENT` 同效），立即补绑 `F08` 结构监控 |
| `[⏭️ 确认未跟]` | 漏点提醒 | `rec:{rec_id}:LSKP` | `rec:1042:LSKP` (13B) | 将 `UNRESPONDED` 修正为 `SKIPPED`，防止复盘分组混淆 |

### 2.2 管理员主动指令规格表（`UI-CMD-01` ～ `UI-CMD-08`）

| 指令ID | 语法与参数校验正则 | 异步耗时预估 | 核心查询表 / 发布事件 | 回显内容规格 |
| :---: | :--- | :---: | :--- | :--- |
| `UI-CMD-01` | `/macro` | `< 100 ms` | 读 `TBL-04`, `TBL-03`, `TBL-05` | 美股宏观状态板 `net_bias`、主线叙事、活跃 Top 5 事件（含过期倒计时）、未来 24h 风险静音窗、更新时间戳 |
| `UI-CMD-02` | `/analyze <SYM> [--force]`（`SYM` 匹配 `^[A-Z.\-]{1,8}$`） | 先秒回再异步 10–25s | 发布 `EV-013 (user.manual_analyze)` | 立即回“⏳ 已触发 `<SYM>` 两段式扫描”；完成后推送完整图文卡片或明确 `NO_TRADE` 及截断/校验原因 |
| `UI-CMD-03` | `/positions` | `< 100 ms` | 读 `TBL-10`, `TBL-11`, `TBL-07` | 全部 `ACTIVE` 持仓清单：方向、入场参考/实际价、初始结构失效位、当前阶梯 MHL/MLH、距财报天数、最近预警状态 + 快捷 `[🏁 我已平仓]` 按钮 |
| `UI-CMD-04` | `/review [7d\|30d\|all]`（默认 `7d`） | `< 500 ms` | 读 `TBL-09`, `TBL-12`, `TBL-13` | 双轨（客观行情反推 vs 人工实盘跟单）MFE/MAE 中位数、`VETO` 影子单对比、失效预警平均避险 R、待审归因提案 |
| `UI-CMD-05` | `/mute <1h\|4h\|12h\|off>` | `< 50 ms` | 写内存/配置静音截止时刻 | 确认静音生效至本地展示时间（明确声明：持仓红警 P2 与系统故障 P4 仍强制穿透） |
| `UI-CMD-06` | `/health` | `< 150 ms` | 读 `F10` 心跳、 `TBL-06`, `TBL-14`, `TBL-15` | 后台各协程存活状态、PostgreSQL 连接池、发件箱积压/超时数、最新 `SPY/1D/1H` 时间戳、0-Token 拦截率、今日预算 |
| `UI-CMD-07` | `/watchlist [add\|remove <SYM>]` | `< 100 ms` | 读/更新 `config/watchlist.yaml` & `TBL-06` | 查看当前自选股池、Stage 1 候选状态与财报倒计时；支持增删标的并触发 `F02` 冷启动同步 |
| `UI-CMD-08` | `/log <rec_id> <entered\|skipped\|closed> [price]` | `< 100 ms` | 更新 `TBL-09`, 触发 `EV-009` | **漏点容错手动补录指令**：随时补录某建议单的入场（含成交价并补启 `F08` 监控）、跳过或平仓状态 |

---

## 2.3 事务性推送发件箱物理表定义（`TBL-15`: `notification_outbox` · PostgreSQL 16+）

| 物理列名 | 逻辑名 | PostgreSQL 类型 | NOT NULL | 键约束 | 默认值 | 取值域/说明 |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- |
| `outbox_id` | 发件箱主键 | `BIGSERIAL` | 是 | `PK` | — | 自增流水号 |
| `dedup_key` | 全局幂等去重键 | `TEXT` | 是 | **`UNIQUE`** | — | `P1:{sym}:{dir}:{tf}:{bar_utc}` / `P2:{pos}:{rule}:{sev}:{bar_utc}` / `P3:{rep}` / `P4:{code}:{hour}` |
| `channel_priority` | 告警通道级别 | `TEXT` | 是 | — | — | `P1 \| P2 \| P3 \| P4` |
| `delivery_semantics` | 投递语义 | `TEXT` | 是 | — | — | `P1`/`P3` 固定 `AT_MOST_ONCE`；**`P2`/`P4` 固定 `AT_LEAST_ONCE`** |
| `severity` | 严重度 | `TEXT` | 是 | — | `'INFO'` | `INFO \| YELLOW \| ORANGE \| RED \| WARN \| CRIT` |
| `payload_json` | 完整渲染载荷 | `JSONB` | 是 | — | — | 含文案字段、图片路径列表与按钮定义 |
| `status` | 投递状态 | `TEXT` | 是 | `IDX_OUTBOX_POLL` | `'PENDING'` | `PENDING \| SENDING \| SENT \| SUPPRESSED_MUTED \| AMBIGUOUS_TIMEOUT \| FAILED_EXPIRED` |
| `retry_count` | 已重试次数 | `INTEGER` | 是 | — | `0` | `P2`/`P4` 上限 `3` 次；`>=1` 时卡片标题自动附加 `（重发 #n）` |
| `locked_until_utc` | 消费租约截止时刻 | `TIMESTAMPTZ` | 否 | — | `NULL` | `SENDING` 状态下 `NOW() + 45s`，超时由 `F10` 回收 |
| `next_retry_at_utc` | 下次可重试时刻 | `TIMESTAMPTZ` | 是 | `IDX_OUTBOX_POLL` | `NOW()` | 退避重试调度时间 |
| `tg_message_id` | Telegram 消息号 | `BIGINT` | 否 | — | `NULL` | 发送成功后回填 |
| `last_error` | 最近异常摘要 | `TEXT` | 否 | — | `NULL` | 审计排查用 |
| `created_at_utc` | 创建时间 | `TIMESTAMPTZ` | 是 | — | `NOW()` | 入队时间 |
| `sent_at_utc` | 成功送达时间 | `TIMESTAMPTZ` | 否 | — | `NULL` | 终态时间 |

**索引**：`UNIQUE(dedup_key)`、`INDEX idx_outbox_poll ON notification_outbox(status, next_retry_at_utc) WHERE status IN ('PENDING', 'SENDING')`。

---

## 3. 输出卡片精确排版规格（`UI-CARD-P1` ～ `UI-CARD-P4`）

### 3.1 四级告警分流与静音穿透矩阵

| 通道 | 触发事件 | `disable_notification` | 处于 `/mute` 静音期行为 | 发送形态 |
| :---: | :--- | :---: | :--- | :--- |
| **P1 · 开仓建议** | `EV-008` (`APPROVE_FULL`/`APPROVE_REDUCED`/`WAIT`) | `False`（响铃） | **抑制发送**（仅落库） | 先发 4 图 MediaGroup（`1W/1D Ctx/1D Micro/1H Drill`），紧跟带 Inline Keyboard 的 P1 建议卡片 |
| **P2 · 结构失效预警** | `EV-010` (`YELLOW`/`ORANGE`/`RED`) | `RED`/`ORANGE`: `False`; `YELLOW`: `True` | **`RED` 强制穿透响铃**；`YELLOW`/`ORANGE` 遵循静音 | 单张最新失效标注图 (`UI-IMG-05`) + P2 预警卡片 + Inline Keyboard |
| **P3 · 复盘简报** | `EV-012` | `True`（静默） | 抑制发送（可随时 `/review` 查） | 纯文本 Markdown 简报 |
| **P4 · 系统健康告警** | `EV-014` (`WARN`/`CRIT`) | `CRIT`: `False`; `WARN`: `True` | **`CRIT` 强制穿透响铃** | 纯文本故障码 + 恢复指引 |

### 3.2 `UI-CARD-P1` 开仓建议卡片精确模板（严格 `<= 950 字符`）

```text
🟢 [NVDA | 1D→1H] 做多开仓建议 · 参考仓位 1.0x
━━━━━━━━━━━━━━━━━━━━━━
📌 形态模型：1D 50%PB + 1H H2 双底牛旗 (BPA-ENT-001)
🧭 宏观与大盘：✅ 顺风共振 (RISK_ON · SPY 宽多头)
📊 代码验算净盈亏空间：2.45R (入场中价→失效位→磁体1)

🎯 结构参考位（下单/SL/TP 均由您自主决策）
• 建议入场参考区：132.10 ~ 132.60 (STOP 破B0高点)
• 初始结构失效位：130.40 (-1.95 / 1.15 ATR · MHL外侧)
• 潜在磁体参考区：137.20 (MM1) / 140.50 (前高)
• 失效条件：1H 实体收盘跌破 130.40 或连出2根低收阴线

📐 纯 PA 依据（隔离宏观独立判定 · 附页码溯源）
• 1D 回踩 50% PB 与 EMA20 共振，排除高潮陷阱 [CARD-22-07 p.94-95]
• 1H 走清晰 H2 双底且 B0 收顶 15% 强阳 [CARD-09-02 p.10-11]

🌍 宏观与魔鬼代言人反证（必读风险）
• ⚠️ 反证1：距离周三美联储纪要仅剩 18 小时，盘中易双向洗盘
• ⚠️ 反证2：1D 左侧 136.80 存在前突破口套牢阻力带

🆔 建议单 #1042 | Run: 20261123-01JDX | 财报安全(19交易日后)
```

### 3.3 `UI-CARD-P2` 持仓结构失效预警卡片模板（严格 `<= 950 字符`）

> **超时重发标记规范**：当 `TBL-15.retry_count >= 1`（例如前一次发送遇到网络响应超时 `AMBIGUOUS_TIMEOUT` 后触发保底重发）时，标题行强制自动前置 **`（重发 #n）`**（如 `🔴（重发 #1）[红警 · 硬结构失效] ...`），确保**宁可重发绝不漏发**，同时明确提示交易员属于容错补发而非二次新破位。

```text
🔴 [红警 · 硬结构失效] NVDA 多头持仓 #88 (1H 监控)
━━━━━━━━━━━━━━━━━━━━━━
🚨 触发规则：INV-LONG-001 (收盘有效跌破 MHL 结构防线)
📉 客观图表证据：
• 初始失效位：130.40 | 动态阶梯 MHL：131.80
• 最新闭合 1H 柱 (14:30 ET) 以强实体阴线收于 131.25，击穿 MHL 且无下影回收
📖 知识库溯源：[CARD-14-01 p.31-32] [CARD-22-10 p.102-103]

💡 提示：原做多结构假设已被市场证伪，请结合您的持仓成本自主决策是否离场或减仓（系统不自动下单）。
```

---

## 4. 详细处理逻辑规格（`F07-P01` ～ `F07-P07`）

### `F07-P01` / `F07-P02` / `F07-P03` / `F07-P04` 事务发件箱消费与差异化超时重发策略
1. **`F07-P01`（原子防重入队）**：上游功能（`F06`/`F08`/`F09`/`F10`）在各自业务事务内执行 `INSERT INTO notification_outbox (...) ON CONFLICT (dedup_key) DO NOTHING`，跨进程与重启 100% 物理防重复。
2. **`F07-P02`（并发抢占与静音穿透）**：消费协程执行 `SELECT ... FROM notification_outbox WHERE status='PENDING' AND next_retry_at_utc <= NOW() ORDER BY channel_priority ASC, outbox_id ASC LIMIT 5 FOR UPDATE SKIP LOCKED`，抢占后立即置 `status='SENDING', locked_until_utc=NOW() + 45s`；检查 `/mute` 时段，**`P2-RED` 与 `P4-CRIT` 强制穿透响铃**，静音抑制的 `P1` 直接置 `SUPPRESSED_MUTED`（不补发过期单）。
3. **`F07-P03`（安全 HTML 排版、字符截断与重发标记）**：
   - 时间统一转为 `APP_TIMEZONE` 或标明 `ET`；所有动态文本经 `html.escape(s, quote=False)` 送入 `ParseMode.HTML`；
   - 主图 Caption 严格 `<= 950` 字符，超长自动拆续接纯文本消息；
   - 若为 `P2`/`P4` 且 `retry_count >= 1`，标题行自动拼接 `（重发 #{retry_count}）`。
4. **`F07-P04`（官方 API 差异化异常与超时处理判定表）**：

| 异常分类 | 具体表现 | `P1`（开仓建议） / `P3`（简报）<br>(`AT_MOST_ONCE`) | `P2`（持仓结构失效预警） / `P4`（致命故障）<br>(`AT_LEAST_ONCE` · 宁重勿漏) |
| :--- | :--- | :--- | :--- |
| **明确未发出** | DNS 失败 / 连接被拒 / `RetryAfter(N)` 明确限流 | 安全退避重回 `PENDING`（`RetryAfter` 按 `N+1s`；P1 超 30m 过期放弃） | 安全退避重回 `PENDING` 持续重试（上限 3 次，退避 `5s/15s/45s`） |
| **发出后响应超时** (`ReadTimeout` / `TimedOut`) | 对端可能已收到但回包丢失（`AMBIGUOUS_TIMEOUT`） | **置 `AMBIGUOUS_TIMEOUT` 停止重发**，绝不向手机推双份开仓建议防误导下单 | **`retry_count += 1`，标题附加 `（重发 #n）` 后置回 `PENDING` 重试（上限 3 次）**，宁可重发绝不漏掉持仓高危风险！ |
| **发送成功** | 收到 Telegram `message_id` | 置 `SENT`，回填 `tg_message_id` 至 `TBL-15` 与业务表 | 置 `SENT`，回填 `tg_message_id` 至 `TBL-15` 与 `TBL-11` |
| **达到最大重试** | `retry_count >= 3` 仍失败 | 置 `FAILED_EXPIRED` 记 `ERR-F07-003` | 置 `FAILED_EXPIRED` 记 `ERR-F07-003` 并触发恢复后补发 `P4` |

### `F07-P05` ～ `F07-P06` 鉴权、回调幂等与上下文回复捕获
1. **鉴权装饰器**：所有 CommandHandler、CallbackQueryHandler、MessageHandler 顶层统一套 `@admin_only`，校验 `update.effective_chat.id == int(config.TG_ADMIN_CHAT_ID)`；非法请求记 `ERR-F07-002` 并立即 `return`。
2. **回调幂等处理**：
   - 收到 `CallbackQuery` 必须在 `3 秒` 内先调用 `await query.answer()`；
   - 解析 `{domain}:{id}:{action}` 并校验数据库当前终态：
     - 例：当 `TBL-09.user_feedback` 已为 `ENTERED` 时再点 `rec:id:ENT` → 仅弹窗提示“已处于结构监控中，无需重复点击”，不重复发 `EV-009`；
   - 处理成功后调用 `edit_message_reply_markup` 将已选按钮文字改写为勾选锁定态（如 `✅ 已入场(监控中)`），防止误触。
3. **用户回复捕获（Reply Handler）**：
   - 当用户点击 `[✅ 我已入场]` 后，Bot 回复一条提示消息（记录 `reply_prompt_msg_id -> ("CUSTOM_PRICE", rec_id)` 映射，有效期 24 小时）：`"已开启持仓结构监控。如需记录实际成交价，请直接回复本条消息输入数字（如 132.45）"`；
   - 当用户点击 `[❌ 误判标注]` 或 `[❌ 误报标注]` 后，同理提示回复一句误判/误报原因，捕获文本直接落库 `TBL-09.user_feedback_note` 与 `TBL-13` 复盘草稿。

### `F07-P07` 主动指令路由与并发防重
- 对 `/analyze <SYM>`：校验正则合法性后，先查同标的 `60s` 内是否已有在途手动分析任务防连点；通过后发布 `EV-013` 并立刻回显受理确认。

---

## 5. 错误处理与错误码总表

| 错误码 | 触发场景 | 日志级别 | 自动恢复 / 降级动作 | 是否推送告警 | 数据一致性保障 |
| :--- | :--- | :---: | :--- | :---: | :--- |
| `ERR-F07-001` | 收到未注册的推送事件类型 | `WARNING` | 忽略并记日志 | 否 | 无影响 |
| `ERR-F07-002` | 非白名单 `chat_id` 向 Bot 发送指令或回调 | `WARNING` | 静默丢弃零响应，记安全审计日志 | 连续 10 次发 P4 | 零越权风险 |
| `ERR-F07-003` | Telegram Bot API 发送超时或连续 3 次网络异常 | `ERROR` | 压入补偿重发队列（最多保留 30m；过期 P1 放弃重发避免滞后误导，P2 红警持续重试） | 恢复后补发 P4 | 回填 `tg_message_id` 前不标已送达 |
| `ERR-F07-004` | `callback_data` 格式损坏或引用不存在的 `rec_id`/`pos_id` | `WARNING` | `query.answer("该记录不存在或已过期")` | 否 | 不改库 |
| `ERR-F07-005` | 用户回复自定义成交价无法解析为正浮点数 | `INFO` | 回复提示正确数字格式，保持原参考价不变 | 否 | 原记录无污染 |

---

## 6. 非功能指标与安全要求
- **发送时效 SLA**：收到 `EV-008` 或 `EV-010 (RED)` 后 `<= 3 s` 内完成推送；只读查询指令（`/macro`, `/positions`, `/health`）响应 `<= 500 ms`。
- **HTML 注入防护**：所有动态字符串必经 `html.escape(s, quote=False)` 才允许送入 `ParseMode.HTML`。

---

## 7. 单元测试与集成测试观点矩阵

| 用例ID | 分类 | 测试场景描述 | 预期结果 |
| :---: | :---: | :--- | :--- |
| `TC-F07-N01` | 正常系 | 消费 `EV-008 (APPROVE_FULL)` 渲染 P1 卡片并调用 Mock Bot 发送 | 先发 4 图相册再发带 4 按钮卡片，Caption `<= 950` 字，所有 `callback_data <= 64B`，回填 `tg_message_id` |
| `TC-F07-N02` | 正常系 | 管理员点击 `[✅ 我已入场]` 后回复 `"132.45"` | 发布 `EV-009(ENTERED)`，随后捕获回复解析 `132.45` 传递至 `F08` 更新实际入场价 |
| `TC-F07-N03` | 正常系 | `/mute 4h` 期间先后到达 `EV-008 (P1)`、`EV-010 (YELLOW)`、`EV-010 (RED)` | P1 与黄警被静默抑制，**红警 `EV-010 (RED)` 强制穿透响铃发送** |
| `TC-F07-A01` | 异常系 | 陌生人 `chat_id=999999` 发送 `/positions` 或伪造 `rec:1:ENT` 回调 | 静默拦截，零消息回复、零数据库改动、记录 `ERR-F07-002` |
| `TC-F07-A02` | 异常系 | 管理员 1 秒内双击 `[✅ 我已入场]` 两次 | 仅第 1 次发布 `EV-009`，第 2 次幂等提示“已在监控中” |
| `TC-F07-B01` | 边界值 | 含 `<script>`、`&`、`^VIX` 且总长 `1,300` 字符的超长反证与摘要 | HTML 完整转义无报错，主 Caption 精准截断 `<= 950` 字符并自动发出续接文本 |
| `TC-F07-B02` | 边界值 | 分别对 `P1`（开仓建议）与 `P2`（红警结构失效）注入 `ReadTimeout` 响应超时 | `P1` 置 `AMBIGUOUS_TIMEOUT` 停止重发防双推；**`P2` 自动重试且标题附带 `（重发 #1）` 标记直至送达** |
| `TC-F07-B03` | 边界值 | 两路并发携带相同 `dedup_key` 写入 `TBL-15` | `UNIQUE(dedup_key)` 仅落库 1 条，`FOR UPDATE SKIP LOCKED` 仅发送 1 次 |
