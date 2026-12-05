# 业务流程设计书（全系统泳道图集 · V2.2.1 生产加固版）

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `SPEC-001` |
| **文档名称** | 美股 Al Brooks PA + Telegram 实时宏观交易分析机器人 业务流程设计书 |
| **适用版本** | **V2.2.1 生产加固版**（纯美股正股 + 核心 ETF / `1W·1D→1H` 下钻 / 公开频道免账号采集优先 / Alpaca+Finnhub 官方主源 / PostgreSQL 16+ 并发防锁 / 事务发件箱与 P2 带重发标记重试 / 双轨 MFE-MAE） |
| **上游索引** | [00_README_SPEC_INDEX.md](./00_README_SPEC_INDEX.md) |
| **下游详细设计** | [detail/DD_F01](./detail/DD_F01_macro_ingest_board.md) ～ [detail/DD_F10](./detail/DD_F10_platform_foundation.md) |
| **包含泳道图数** | 共 **11 张**（全局总控 `BF-00` + 分功能 `BF-01` ～ `BF-10`） |
| **最终更新日期** | 2026-11-23 |

---

## 0. 全局端到端总控业务流程（`BF-00`）

本泳道图展示系统从公开免账号/只读电报与官方美股行情接入、两段式扫描与知识装包、隔离上下文推理与硬校验、经 PostgreSQL 事务发件箱可靠推送、用户确认入场后的结构失效持续监控，直至双轨 MFE/MAE 复盘反哺知识库的完整闭环。

```mermaid
flowchart TD
    subgraph L1["泳道1: 交易员 (最终决策者)"]
        U1["BF00-U1: 维护自选股池/频道白名单"]
        U2["BF00-U2: 审阅开仓建议卡片与多尺度图"]
        U3["BF00-U3: 自行券商下单与设SL/TP\n点击 我已入场/跳过/误判 (或/log补录)"]
        U4["BF00-U4: 接收结构失效预警(含超时重发标记)\n自主决定平仓或继续持有"]
        U5["BF00-U5: 审阅周度归因提案\n批准修订知识库或校验器"]
    end

    subgraph L2["泳道2: 外部数据源与通知通道"]
        E1["BF00-E1: 第三方财经电报频道\n(公开频道Web-RSS优先 / 私有Telethon只读)"]
        E2["BF00-E2: 官方美股行情与财报源\n(Alpaca/Polygon + Finnhub主源, yfinance兜底)"]
        E3["BF00-E3: 官方 Telegram Bot API\n(图文推送与回调)"]
    end

    subgraph L3["泳道3: 本地免费确定性引擎 (Python 24/7)"]
        P1["BF00-P1: F01 三级过滤与去重"]
        P2["BF00-P2: F02 多周期同步/双源质检/财报日历"]
        P3["BF00-P3: F03 Stage1大周期扫与Stage2 1H下钻绘图"]
        P4["BF00-P4: F04 知识库0-Token路由与正反配对装包"]
        P5["BF00-P5: F05 Layer-3硬校验器与熔断控制"]
        P6["BF00-P6: F07 发件箱消费/排版/差异化重试/回调"]
        P7["BF00-P7: F08 持仓0-Token结构失效持续监控"]
        P8["BF00-P8: F09 双轨反推MFE-MAE与周度归因统计"]
    end

    subgraph L4["泳道4: 高阶多模态与宏观推理层 (Antigravity/LLM)"]
        A1["BF00-A1: F01 宏观事件抽取与状态板合成"]
        A2["BF00-A2: F05 节点B纯PA洁净室看图推理"]
        A3["BF00-A3: F06 节点C宏观融合/大盘共振/魔鬼代言人"]
    end

    subgraph L5["泳道5: 持久化与知识库层 (PostgreSQL 16+ / Parquet / KB)"]
        D1[("TBL-02~05: 宏观状态板与静音窗")]
        D2[("FS-01 & TBL-07: Parquet K线与财报")]
        D3[("FS-04: 112原子卡与210原书图")]
        D4[("TBL-08~11 & TBL-15: Trace/建议/持仓/发件箱")]
        D5[("TBL-12~13: 双轨MFE-MAE与复盘提案")]
    end

    U1 --> D2
    E1 --> P1
    P1 -- "新有效快讯" --> A1
    A1 --> D1
    A1 -- "4-5级突发 EV-003" --> P3
    A1 -- "4-5级突发 EV-003" --> P7

    E2 --> P2
    P2 --> D2
    P2 -- "K线闭合 EV-004" --> P3
    P2 -- "K线闭合 EV-004" --> P7
    P2 -- "K线闭合 EV-004" --> P8

    P3 -- "命中战区 EV-006" --> P4
    D3 --> P4
    P4 -- "正反知识包" --> A2
    A2 --> P5
    P5 -- "未过校验(第1轮)" --> A2
    P5 -- "通过并深度冻结 EV-007" --> A3
    D1 --> A3
    A3 -- "最终裁定 EV-008" --> D4
    A3 -- "APPROVE/WAIT" --> P6
    P6 --> E3
    E3 --> U2
    U2 --> U3
    U3 -- "按钮回调 EV-009" --> E3
    E3 --> P6
    P6 -- "绑定持仓档案" --> P7
    P7 --> D4
    P7 -- "黄/橙/红预警 EV-010" --> P6
    P6 -- "P2 预警卡片" --> E3
    E3 --> U4
    U4 -- "已平仓/误报" --> P6

    D4 --> P8
    P8 --> D5
    P8 -- "周度报告 EV-012" --> P6
    U5 --> D3
```

---

## 1. 功能 `F01` 业务流程：Telegram 财经采集、三级去重与美股宏观状态板（`BF-01`）

### 1.1 功能泳道图（`BF-01`）

```mermaid
flowchart TD
    subgraph L1["泳道1: Telegram 财经频道分级采集服务 (F01 Ingestor)"]
        B01["BF01-01: 公开频道走 Web-RSS(0账号0封号)\n私有频道启动解析ID并回补近60分钟"]
        B02["BF01-02: 定时轮询(30-60s)或只读监听NewMessage\n统一封装 EV-001 过滤空文本"]
        B03["BF01-03: 遇FloodWait按秒数+2s休眠\n断线按5-15-45-120s指数退避"]
    end

    subgraph L2["泳道2: 0-Token 三级预筛器 (F01 Prefilter)"]
        B04["BF01-04: Level1 规范化文本\n去URL/落款/全角转半角"]
        B05{"BF01-05: 命中广告正则\n或长度小于18字?"}
        B06["BF01-06: Level2 计算SHA256与\n64位SimHash+数值实体签名"]
        B07{"BF01-07: 4小时滑窗内\n汉明距离<=6或实体重合?"}
        B08{"BF01-08: Level3 令牌桶\n超过20条/分钟上限?"}
        B09["BF01-09: 优先级分流\n硬宏观词/Tier1直通 其余降级"]
    end

    subgraph L3["泳道3: 结构化抽取与状态板引擎 (F01 Extractor & Board)"]
        B10["BF01-10: XML防注入沙箱包装\n调用快模型输出MacroEvent"]
        B11{"BF01-11: is_market_relevant\n且涉及us_equity?"}
        B12["BF01-12: 写风险静音窗\n(预告数据前30m至后15m)"]
        B13{"BF01-13: impact_score >= 3?"}
        B14["BF01-14: 增量合成美股宏观状态板\n更新net_bias与主线叙事"]
        B15{"BF01-15: impact_score >= 4?"}
        B16["BF01-16: 广播高冲击事件 EV-003\n触发盘中重评与持仓冲击检查"]
        B17["BF01-17: 每10分钟定时扫描TTL\n剔除过期事件并按需刷新状态板"]
    end

    subgraph L4["泳道4: 持久化层 (PostgreSQL 16+)"]
        D01[("TBL-02: tg_raw_messages\n记录PASSED/DROPPED/MERGED")]
        D02[("TBL-03: macro_events\n累加corroboration_count")]
        D03[("TBL-04/05: 状态板快照与静音窗")]
    end

    B01 --> B02
    B02 -- "网络/限流异常" --> B03
    B03 --> B02
    B02 -- "EV-001" --> B04
    B04 --> B05
    B05 -- "是(广告/灌水)" --> D01
    B05 -- "否" --> B06
    B06 --> B07
    B07 -- "是(跨台转发)" --> D02
    B07 -- "否(全新快讯)" --> D01
    D01 --> B08
    B08 -- "超限" --> B09
    B08 -- "未超限" --> B10
    B09 -- "高优放行" --> B10
    B09 -- "低优丢弃落盘" --> D01
    B10 --> B11
    B11 -- "否" --> D02
    B11 -- "是" --> D02
    D02 --> B12
    B12 --> D03
    B12 --> B13
    B13 -- "是" --> B14
    B14 --> D03
    B14 -- "EV-002" --> B15
    B13 -- "否(1-2级)" --> D03
    B15 -- "是(4-5级)" --> B16
    B17 --> D02
    B17 --> D03
```

### 1.2 业务步骤担当明细表（`BF-01`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF01-01` | Ingestor | 服务冷启动或重连成功 | 读取 `telegram_channels.yaml` 按 `access_mode` 分流：公开频道走 `PublicWeb/RSSHub`（0 账号零封号风险）；仅私有频道初始化严格只读 Telethon 缓存 `entity_id` 并回补近 `60m` 上限 `30` 条 | `FS-05`, `TBL-02` | `EV-001` 批量 | `F01-P01` | 单频道解析失败记 `ERR-F01-002` 跳过，不阻塞其余频道 |
| `BF01-02` | Ingestor | 30–60s 公开轮询 / Telethon `NewMessage` | 校验白名单与非空文本，以 `UNIQUE(channel_id, message_id)` 去重后统一封装 `EV-001` | `IF-EXT-01` | `EV-001` | `F01-P02` | 纯无文字图片默认忽略（Tier1 可选留痕） |
| `BF01-03` | Listener | `FloodWaitError` / 断线 | 严格 `sleep(seconds + 2)`；网络异常按 `5s/15s/45s/120s` 退避，连续断线 `>10m` 发 `EV-014` P4 告警 | 异常对象 | `EV-014` | `F01-P03` | Session 吊销报 `ERR-F01-001` 停止重连并发红警 |
| `BF01-04` | Prefilter | 消费 `EV-001` | 去 URL、去 Emoji、去渠道落款前缀、全角转半角、压缩空白并转小写生成规范文本 | `EV-001` | `normalized_text` | `F01-P04` | 编码异常按 UTF-8 replace 清洗 |
| `BF01-05` | Prefilter | `BF01-04` 完成 | 匹配 `ad_block_patterns` 或有效字符 `< 18`；命中则写入 `DROPPED_AD`/`DROPPED_IRRELEVANT` 结束 | `normalized_text` | `TBL-02` | `F01-P05` | 0-Token 截断，绝不进入 LLM |
| `BF01-06` | Prefilter | `BF01-05` 未命中 | 计算 `SHA256`、`64-bit SimHash`、关键数值实体签名（指标名+数值+单位） | `normalized_text` | 三重指纹 | `F01-P06` | 无数值文本仅用 `SHA256 + SimHash` |
| `BF01-07` | Prefilter | `BF01-06` 完成 | 检索 `TBL-02`/`TBL-03` 过去 `4` 小时记录：精确相等 OR `Hamming <= 6` OR 实体数值全重合 → 跨台共振合并 | `TBL-02`, `TBL-03` | `TBL-03` 更新 | `F01-P07` | 合并后 `corroboration_count += 1` 并重算加权可信度 |
| `BF01-08` | Prefilter | 判定为全新有效快讯 | 检查令牌桶（上限 `20` 条/分钟）；未超限直通抽取 | 内存令牌桶 | 放行/限流标志 | `F01-P08` | 突发风暴进入 `BF01-09` 优先级队列 |
| `BF01-09` | Prefilter | 触发限流 | 校验是否命中硬宏观关键词（CPI/PCE/NFP/FOMC/Powell/Tariff/财报/熔断等）或 `tier1_wire`；否则标 `DROPPED_RATE_LIMIT` | 关键词词典 | 放行或落盘 | `F01-P08` | 保障极端行情下预算不被灌水打穿 |
| `BF01-10` | Extractor | 放行进入抽取 | 使用 `<untrusted_telegram_data>` XML 沙箱隔离原文，调快模型按 Pydantic Schema 抽取 `ExtractedMacroEvent` | `normalized_text` | `ExtractedMacroEvent` | `F01-P09` | 超时重试 2 次；发现注入指令特征记 `ERR-F01-006` 拦截 |
| `BF01-11` | Extractor | 抽取返回 | 校验 `is_market_relevant == True` 且受影响资产包含 `us_equity` 或美股标的；写入 `TBL-03`（含 `expires_at`） | `ExtractedMacroEvent` | `TBL-03` | `F01-P10` | 非美股/无关新闻仅存归档，不刷美股状态板 |
| `BF01-12` | Board | `is_scheduled_warning=True` | 解析 `scheduled_time_utc`，写入 `TBL-05` 风险静音窗 `[T-30m, T+15m]` | `TBL-03` | `TBL-05` | `F01-P11` | 若时间解析失败则不写盲窗，记 `WARN` 日志 |
| `BF01-13` | Board | 美股有效事件入库 | 判断 `impact_score >= 3`；低于 3 级不触发状态板重合成 | `TBL-03` | 分支标志 | `F01-P12` | 省 Token，避免噪音反复重写主线叙事 |
| `BF01-14` | Board | `impact_score >= 3` | 取旧 `MacroStateBoard` + 活跃 Top 8 事件 + 新事件，增量合成新状态板写入 `TBL-04` 并广播 `EV-002` | `TBL-03`, `TBL-04` | `TBL-04`, `EV-002` | `F01-P12` | 合成失败保留旧快照并发 `ERR-F01-007` |
| `BF01-15` | Board | `BF01-14` 完成 | 判定 `impact_score in (4, 5)` | `TBL-03` | 分支标志 | `F01-P13` | `1~3` 级不打断盘中巡检节奏 |
| `BF01-16` | Board | `impact_score >= 4` | 立即发布 `EV-003 (HighImpactMacroEvent)`，穿透冷却触发 `F03` 紧急复评与 `F08` 持仓风险检查 | `TBL-03` | `EV-003` | `F01-P13` | 幂等键 `macro_event_id` 防止重复广播 |
| `BF01-17` | Board | 每 10 分钟定时触发 | 0-Token 清理 `expires_at <= now_utc` 的过期条目；若活跃事件集变动或超 `2h` 未刷新则重合成状态板 | `TBL-03`, `TBL-04` | `TBL-04`, `EV-002` | `F01-P14` | 活跃集为空时 `net_bias` 自动回落 `NEUTRAL` |

---

## 2. 功能 `F02` 业务流程：美股正股多周期行情同步、大盘基准与财报日历（`BF-02`）

### 2.1 功能泳道图（`BF-02`）

```mermaid
flowchart TD
    subgraph L1["泳道1: 时钟与美东交易日历调度器 (F02 Calendar)"]
        B01["BF02-01: 校验当前美东时间(ET)\n判定常规盘/休市/半日市/夏冬令时"]
        B02{"BF02-02: 触发源类型?"}
        B03["BF02-03: 整点/收盘后延迟+3秒\n进入闭合确认窗口"]
    end

    subgraph L2["泳道2: 官方主源行情与财报适配器 (F02 Provider)"]
        B04["BF02-04: Alpaca/Polygon 官方主源分页拉取\n1W(5y)/1D(5y)/1H(1y) (yfinance仅兜底)"]
        B05["BF02-05: 增量拉取最新5根K线\n优先同步大盘基准 SPY/QQQ/VIX"]
        B06["BF02-06: Finnhub/Nasdaq 主源拉取财报\n(yfinance兜底) 计算 days_to_earnings"]
        B07["BF02-07: 主源异常/429限流\n退避重试并按 Alpaca->Polygon->yfinance 降级"]
    end

    subgraph L3["泳道3: 数据质量守卫与双源校验引擎 (F02 Guard)"]
        B08["BF02-08: 强制过滤未闭合尾柱\n校验OHLC合法性 + 关键标的双源>0.3%交叉质检"]
        B09{"BF02-09: 最新闭合时间戳\n匹配预期闭合点?"}
        B10{"BF02-10: 检测相邻K线\n存在交易时段缺洞?"}
        B11["BF02-11: 自动回补缺洞区间\n检测拆股复权>0.5%跳变自动重拉"]
        B12["BF02-12: 原子落盘更新Parquet\n发布 EV-004 / EV-005"]
    end

    subgraph L4["泳道4: 持久化层 (Parquet & PostgreSQL 16+)"]
        D01[("FS-01: data/candles/{sym}/{tf}.parquet")]
        D02[("TBL-06: instruments_state")]
        D03[("TBL-07: earnings_calendar")]
    end

    B01 --> B02
    B02 -- "首次建仓/新股入池" --> B04
    B02 -- "1H/1D收盘或手动请求" --> B03
    B02 -- "每日盘前财报同步" --> B06
    B03 --> B05
    B04 --> B08
    B05 --> B08
    B05 -- "拉取失败" --> B07
    B07 --> B05
    B08 --> B09
    B09 -- "未落库(最多重试3次每次2s)" --> B05
    B09 -- "时间戳精确对齐" --> B10
    B10 -- "有缺洞" --> B11
    B11 --> B12
    B10 -- "连续完整" --> B12
    B12 --> D01
    B12 --> D02
    B06 --> D03
    B06 -- "EV-005" --> D02
```

### 2.2 业务步骤担当明细表（`BF-02`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF02-01` | Calendar | 调度心跳 / 手动命令 | 以 `F10 Clock` UTC 转为 `America/New_York`，查 NYSE/NASDAQ 休市与半日市日历（如感恩节次日 `13:00 ET` 收盘） | `Clock`, 节假日表 | 市场状态对象 | `F02-P01` | 非交易日仅放行手动 `/analyze` 与历史补洞 |
| `BF02-02` | Calendar | 状态就绪 | 分流：冷启动建库 / `1H`·`1D` 常规收盘增量 / 每日美东 `08:00` 财报日历刷新 | 调度信号 / `EV-013` | 同步任务指令 | `F02-P02` | 冷却与并发锁防同标的重复拉取 |
| `BF02-03` | Calendar | 常规盘 `1H`/`1D` 收盘点 | 延迟 `+3s`（消除上游数据源落库毛刺）后发起增量同步 | 预期闭合时刻 `T_exp` | 拉取请求 | `F02-P03` | 半日市自动将 `1D` 收盘锚定为 `13:00 ET` |
| `BF02-04` | Provider | 标的 Parquet 不存在或强制重建 | 按批次分页拉取 `1W`(5年)、`1D`(5年)、`1H`(1年) 复权 OHLCV | `IF-EXT-03`, `FS-05` | 原始 DataFrame | `F02-P04` | 免费源 `1H` 上限受限时自动分段拉满最大可用深度并记录告警 |
| `BF02-05` | Provider | 增量同步触发 | 优先拉取大盘基准 `SPY`、`QQQ`、`^VIX`，再并发受限拉取自选股池最新 `5` 根闭合 K 线 | `IF-EXT-03`, `FS-05` | 增量 DataFrame | `F02-P05` | 单股失败跳过并记 `ERR-F02-001`，绝不拖死全池 |
| `BF02-06` | Provider | 每日盘前 `08:00 ET` 或新股入池 | 优先通过 `Finnhub / Nasdaq` 官方源（`yfinance` 兜底）获取个股下一次财报日及 `BMO`/`AMC` 时段，计算工作日倒计时 `days_to_earnings` 写入 `TBL-07` | `IF-EXT-03` | `TBL-07`, `EV-005` | `F02-P08` | 指数 ETF（如 `SPY/QQQ`）标记 `is_etf=True` 豁免财报窗 |
| `BF02-07` | Provider | 超时/HTTP 429/5xx | 按 `2s -> 6s -> 15s` 退避重试；主源连续失败 3 次按 `Alpaca -> Polygon -> yfinance` 顺序降级，全部不可用发 `EV-014` | 异常对象 | 重试或降级 | `F02-P05` | 全部源不可用标 `STALE` 阻止下游用脏数据发信号 |
| `BF02-08` | Guard | 收到 DataFrame | 严格过滤 `bar_close_utc > now_utc` 未闭合尾柱；校验 OHLC 合法性；对 `SPY/QQQ` 及命中候选股执行双源收盘/极值 `>0.3%` 交叉质检 | 原始 DataFrame | 洁净 DataFrame | `F02-P06`, `F02-P10` | 倒挂或双源分歧 `>0.3%` 标 `STALE` 并报 `ERR-F02-003`/`ERR-F02-007` |
| `BF02-09` | Guard | 洁净 DataFrame 就绪 | 核验最新 K 线闭合时间是否等于 `T_exp`；未到位则每 `2s` 重试，最多 `3` 次 | `T_exp`, DataFrame | 对齐确认 | `F02-P06` | 3 次仍滞后记 `ERR-F02-002` 并终止本轮触发 |
| `BF02-10` | Guard | 时间戳已对齐 | 比对内存/本地 Parquet 最新时间与增量首行，在常规交易日历内检测是否缺漏 K 线 | `FS-01`, 增量数据 | 缺洞区间列表 | `F02-P07` | 节假日/休市间隙不判为缺洞 |
| `BF02-11` | Guard | 检出缺洞 | 自动发起定向区间补拉；若检测到历史收盘因拆股/分红跳变 `> 0.5%`，触发全量重拉复权校准 | 缺洞区间 | 完整 DataFrame | `F02-P07` | 补洞失败记 `ERR-F02-004` 并阻断该股本轮分析 |
| `BF02-12` | Guard | 数据完整无缺 | 写临时文件后原子 `os.replace` 更新 `FS-01`，刷新 `TBL-06` 时间戳并发布 `EV-004` | 完整 DataFrame | `FS-01`, `TBL-06`, `EV-004` | `F02-P09` | 磁盘写入失败保留原文件不破坏历史库 |

---

## 3. 功能 `F03` 业务流程：两段式多周期几何扫描、`1H` 下钻与多尺度绘图（`BF-03`）

### 3.1 功能泳道图（`BF-03`）

```mermaid
flowchart TD
    subgraph L1["泳道1: 触发网关与前置拦截 (F03 Trigger Gate)"]
        B01["BF03-01: 接收 EV-004(收盘) / EV-003(突发)\n/ EV-013(手动分析)"]
        B02{"BF03-02: 检查冷却锁\n与幂等键?"}
        B03{"BF03-03: 财报窗口拦截\nSTK-NEV-001(-3至+1交易日)?"}
    end

    subgraph L2["泳道2: Stage 1 大周期几何扫描 (1W + 1D)"]
        B04["BF03-04: 读取 1W/1D Parquet\n及大盘 SPY/QQQ/VIX 快照"]
        B05["BF03-05: 运行 Layer-1 引擎\n双档ZigZag/通道/缺口/50%PB/MHL-MLH"]
        B06{"BF03-06: 命中绝对禁区?\nBarbwire / TTR空间不足 / TR中轴"}
        B07{"BF03-07: 是否进入大周期\n高价值机会战区(Candidate Zone)?"}
        B08["BF03-08: 标记候选战区与允许方向\n提取1D关键锚点价位集"]
    end

    subgraph L3["泳道3: Stage 2 1H 精细下钻引擎 (1H Drill-Down)"]
        B09["BF03-09: 读取 1H Parquet(160根)\n运行1H Layer-1(H1-H3/L1-L3/信号K)"]
        B10["BF03-10: 投影1D锚点至1H空间\n通道上下沿/50%PB/1D EMA20/缺口/昨OCHL"]
        B11{"BF03-11: 1H存在候选入场结构\n且不逆1D强窄通道?"}
    end

    subgraph L4["泳道4: 多尺度绘图与任务包落盘 (F03 Renderer)"]
        B12["BF03-12: 无头渲染四尺度高清PNG\n1W Macro + 1D Context/Micro + 1H Drill"]
        B13["BF03-13: 落盘任务包与Trace初始记录\n发布 EV-006 (scan.candidate_ready)"]
        B14["BF03-14: 记录0-Token筛除原因\n更新TBL-06结束本轮(NO_TRADE)"]
    end

    subgraph L5["泳道5: 持久化层 (Parquet / PNG / SQLite)"]
        D01[("FS-01 & TBL-07: 行情与财报")]
        D02[("FS-02 & FS-03: 图表PNG与PendingJob")]
        D03[("TBL-06 & TBL-08: 扫描状态与Trace")]
    end

    B01 --> B02
    B02 -- "冷却期内(非突发/非手动)" --> B14
    B02 -- "放行" --> B03
    D01 --> B03
    B03 -- "命中财报窗(非手动强制)" --> B14
    B03 -- "安全" --> B04
    D01 --> B04
    B04 --> B05
    B05 --> B06
    B06 -- "是(0-Token硬拦截)" --> B14
    B06 -- "否" --> B07
    B07 -- "无战区" --> B14
    B07 -- "命中战区" --> B08
    B08 --> B09
    D01 --> B09
    B09 --> B10
    B10 --> B11
    B11 -- "尚未成型(保持候选池盯1H)" --> B14
    B11 -- "触发精细结构" --> B12
    B12 --> D02
    B12 --> B13
    B13 --> D03
    B14 --> D03
```

### 3.2 业务步骤担当明细表（`BF-03`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF03-01` | Trigger Gate | 消费 `EV-004`/`EV-003`/`EV-013` | 识别触发模式：`1D` 收盘扫全池、`1H` 收盘仅扫 `CANDIDATE_ACTIVE` 股池、`EV-003` 扫关联股、`EV-013` 扫单股 | 事件载荷 | 扫描任务列表 | `F03-P01` | 休市期间非手动事件直接静默丢弃 |
| `BF03-02` | Trigger Gate | 任务入列 | 检查 `(symbol, tf, bar_close_utc)` 幂等锁与同标的冷却锁（`1H` 默认 `60m`）；`EV-003` 与 `EV-013` 允许穿透冷却 | `TBL-06` | 放行/跳过 | `F03-P01` | 命中重复或冷却记录 `SKIP_COOLDOWN` |
| `BF03-03` | Trigger Gate | 通过冷却检查 | 查 `TBL-07`：`days_to_earnings in [-1, 3]` 时触发 `STK-NEV-001` 0-Token 短路拦截新开仓扫描 | `TBL-07` | 拦截/放行 | `F03-P02` | ETF 无财报直接放行；手动 `/analyze` 标红警示仍可看图 |
| `BF03-04` | Stage 1 | 前置通过 | 从 `FS-01` 切片读取 `1W`(120根) + `1D`(200根) 及大盘 `SPY/QQQ/VIX` 当日上下文 | `FS-01` | 多周期切片 | `F03-P03` | K 线不足 `60` 根报 `ERR-F03-001` 跳过 |
| `BF03-05` | Stage 1 | 切片就绪 | 执行确定性 Layer-1 引擎：ATR20/EMA20、因果双档 ZigZag (`1.5/3.0 ATR`)、四型通道拟合、缺口分类、50%/61.8% PB、Endless PB、MHL/MLH、Stairs、Final Flag、候选形态 | 多周期切片 | `Stage1Snapshot` | `F03-P04` | ATR 为 0 或含 NaN 报 `ERR-F03-002` 中止 |
| `BF03-06` | Stage 1 | 快照生成 | 检查绝对禁单硬标志：`is_barbwire`、`TTR_NO_TRADE`、`TR` 中轴 `[0.35, 0.65]`（无外侧 MTR 豁免） | `Stage1Snapshot` | 短路/放行 | `F03-P05` | 命中直接 0-Token 终止，严禁强行下钻 `1H` |
| `BF03-07` | Stage 1 | 非禁区 | 评估是否命中四大战区：通道沿/50%PB/EMA20 回调、大结构 MTR 二次测试、TR 上下 1/3 极值假破、有效 BO+缺口不补 | `Stage1Snapshot` | 战区判定结果 | `F03-P05` | 未命中则重置候选状态为 `IDLE` |
| `BF03-08` | Stage 1 | 命中高价值战区 | 写入 `TBL-06` 候选战区状态（供盘中 `1H` 持续巡检），冻结允许方向与 `1D` 投影锚点列表（通道线/50%PB/EMA20/缺口/昨 OCHL） | `Stage1Snapshot` | `HTFAnchors` | `F03-P06` | 若 `1D` 为强单边，显式锁定 `forbidden_directions` |
| `BF03-09` | Stage 2 | 战区已锁定 | 读取 `1H` 最近 `160` 根闭合 K 线运行 Layer-1（含 `H1-H3/L1-L3`、`ii/ioi/iii`、`MAG-20`、开盘 `K1/K7/K12/K18` 锚定） | `FS-01` | `Stage2Snapshot` | `F03-P07` | `1H` 数据落后于最新交易小时报 `ERR-F03-004` |
| `BF03-10` | Stage 2 | `1H` 快照完成 | 将 `1D` 锚点精确映射到 `1H` 价格坐标，计算现价距各锚点的 ATR 距离与共振度（如 `1H EMA20 + 1D 50% PB`） | `HTFAnchors`, `Stage2Snapshot` | `MergedSnapshot` | `F03-P08` | 价格远离全部 `1D` 锚点且无 `1H` 突破时暂候 |
| `BF03-11` | Stage 2 | 锚点映射完成 | 检验 `1H` 是否走出合格候选入场结构且**未违背 `1D` 强窄通道逆势约束** | `MergedSnapshot` | 下钻放行标志 | `F03-P08` | 暂未成型则保留 `CANDIDATE_ACTIVE` 等下根 `1H` |
| `BF03-12` | Renderer | 触发下钻放行 | 无头渲染 4 张高对比 PNG：`1W Macro`、`1D Context`、`1D Micro(32根)`、`1H Drill-Down(叠1D锚点+B-15..B0+H/L计数)` | `MergedSnapshot`, OHLCV | `FS-02` (4 PNG) | `F03-P09` | 中文字体缺失自动降级英文安全字体并记 `WARN` |
| `BF03-13` | Renderer | 图表落盘完成 | 生成 `run_id`/`job_id`，写 `FS-03` 待分析包与 `TBL-08` 初始 Trace，发布 `EV-006` | `MergedSnapshot`, PNG | `FS-03`, `TBL-08`, `EV-006` | `F03-P10` | 写盘失败触发回滚并报 `ERR-F03-005` |
| `BF03-14` | Renderer | 任一短路出口 | 写入 0-Token 筛除原因码至 `TBL-06`（不生成高阶推理任务，节省 100% 算力） | 筛除码 | `TBL-06` | `F03-P05` | 统计每日 0-Token 过滤率供 `/health` 展示 |

---

## 4. 功能 `F04` 业务流程：Al Brooks 无损知识库路由与防偏见正反配对装包（`BF-04`）

### 4.1 功能泳道图（`BF-04`）

```mermaid
flowchart TD
    subgraph L1["泳道1: 上游调用方 (F03 扫描器 / F08 持仓监控器)"]
        B01["BF04-01: 构造场景指纹 ContextFingerprint\n(operating_mode/cycle/patterns/flags)"]
    end

    subgraph L2["泳道2: 0-Token 确定性路由器 (F04 Router)"]
        B02["BF04-02: 加载并校验 knowledge/manifest.yaml\n按 operating_mode 做模式硬过滤"]
        B03["BF04-03: 计算候选卡相关性得分\n形态+3 / 特征标志+2 / 周期+2"]
        B04["BF04-04: 按得分降序初选 Top 卡片\n分离 ENTRY_PLAYBOOK 与 TRAP/DISCRIMINATOR"]
        B05{"BF04-05: 存在机会卡且\n反向陷阱/甄别卡数量 < 1?"}
        B06["BF04-06: 强制正反配对注入\n先读 pair_with_traps 再按周期兜底补齐"]
        B07["BF04-07: 视觉对照图筛选\n优先正反同形对照 严格限制 <= 2组"]
        B08["BF04-08: 上下文预算裁切门禁\n固定1宪法+4~6卡(上限7)+<=2组图\n截断严禁删掉强制陷阱卡"]
    end

    subgraph L3["泳道3: 知识资产与 Trace 层 (FS-04 / TBL-08)"]
        D01[("FS-04: manifest.yaml / 112卡片 / 210图例")]
        B09["BF04-09: 读取完整卡片正文与原图注\n组装 KnowledgeBundle 与溯源表"]
        D02[("TBL-08 & FS-03: 写入 selected_card_ids\n与 source_pages 溯源")]
    end

    B01 --> B02
    D01 --> B02
    B02 --> B03
    B03 --> B04
    B04 --> B05
    B05 -- "是(触发防偏见红线)" --> B06
    B05 -- "否(已满足配对)" --> B07
    B06 --> B07
    B07 --> B08
    B08 --> B09
    D01 --> B09
    B09 --> D02
```

### 4.2 业务步骤担当明细表（`BF-04`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF04-01` | 上游调用方 | `EV-006` 生成或 `F08` 检出结构异动 | 封装 `ContextFingerprint`：指定模式 `STAGE1_HTF` / `STAGE2_1H_DRILLDOWN` / `POST_ENTRY_WATCH`、`market_cycle`、`candidate_patterns`、`active_flags` 及持仓上下文 | `MergedSnapshot` 或 `PositionRecord` | `ContextFingerprint` | `F04-P01` | 缺少必填字段直接抛出 `ERR-F04-001` |
| `BF04-02` | Router | 收到指纹 | 读取启动时缓存（带文件 mtime 热重载）的 `manifest.yaml`；仅保留 `applicable_stages` 匹配当前模式的卡片（`POST_ENTRY_WATCH` 仅留失效/甄别卡） | `FS-04` | 合法候选池 | `F04-P02` | `manifest.yaml` 损坏阻断推理并发 `ERR-F04-002` |
| `BF04-03` | Router | 候选池就绪 | 0-Token 纯确定性打分：每命中 1 项 `candidate_patterns` `+3`，每命中 1 项 `active_flags` `+2`，命中 `trigger_cycles` `+2`；`POST_ENTRY_WATCH` 命中 `origin_card_ids` 关联失效卡额外 `+5` | 候选池, 指纹 | 带分卡片列表 | `F04-P03` | 全员 0 分时按当前周期加载默认基准卡与周期陷阱卡 |
| `BF04-04` | Router | 打分完成 | 按 `(score DESC, role_priority, card_id ASC)` 稳定排序，区分机会类 (`ENTRY_PLAYBOOK`) 与反证类 (`TRAP_WARNING`/`DISCRIMINATOR`) | 带分卡片列表 | 初选集合 | `F04-P03` | 确保结果 100% 可复现（零随机性） |
| `BF04-05` | Router | 初选完成 | 检查防确认偏见硬红线：凡包含任意 `ENTRY_PLAYBOOK` 卡，必须至少配对 `1~2` 张反证卡 | 初选集合 | 合规/缺口标志 | `F04-P04` | 绝不允许输出“全机会卡、零陷阱卡”的偏见包 |
| `BF04-06` | Router | 检测到反证缺口 | 优先从入选机会卡的 `pair_with_traps` 列表拉取最高关联陷阱卡；若为空则按当前 `market_cycle` 查兜底陷阱映射表强制补入 | `manifest.yaml` | 配平后的卡片集合 | `F04-P04` | 兜底也缺失报 `ERR-F04-004` 拒绝装包 |
| `BF04-07` | Router | 卡片集合配平 | 收集入选卡片 `visual_cases`，优先选包含「正例 vs 反例」同形对比的案例，严格裁剪至 `<= 2` 组（最多 `3` 张原图） | `FS-04` | 视觉案例路径集 | `F04-P05` | 缺失某张 PNG 自动跳过并记 `ERR-F04-005` 告警 |
| `BF04-08` | Router | 图文候选齐备 | 执行预算上限门禁：常驻宪法 `1` 份 + 原子卡片 `4~6` 张（硬顶 `7` 张）+ 对照图 `<= 2` 组；超限时从低分机会卡尾部截断，**锁定受保护的配对陷阱卡绝不删除** | 卡片与图集 | 最终索引清单 | `F04-P06` | `STAGE2` 模式额外校验同时含大周期锚点卡与信号 K 卡 |
| `BF04-09` | 知识层 | 清单锁定 | 读取完整 Markdown 原文与 `.md` 图注组装 `KnowledgeBundle`，并将 `selected_card_ids`、`match_reasons`、`source_pages` 写入 `TBL-08` 和 `FS-03` | `FS-04` | `KnowledgeBundle`, `TBL-08` | `F04-P07` | 卡片文件物理丢失报 `ERR-F04-003` 中止本单 |

---

## 5. 功能 `F05` 业务流程：节点 B 纯 PA 洁净室视觉分析与 Layer-3 硬校验熔断循环（`BF-05`）

### 5.1 功能泳道图（`BF-05`）

```mermaid
flowchart TD
    subgraph L1["泳道1: 洁净室防火墙与循环控制器 (F05 Pipeline)"]
        B01["BF05-01: 消费 EV-006 与 KnowledgeBundle\n执行上下文污染静态断言"]
        B02["BF05-02: 初始化循环状态\nattempt=1, max=2, seen_signatures={}"]
        B03["BF05-03: 深度冻结 PurePASetup\n计算SHA256防篡改校验和"]
        B04{"BF05-04: 错误签名已出现过\n或达到 max_attempts(2)?"}
        B05["BF05-05: 构造 Expected vs Saw\n定向修正反馈与 dead_ends"]
        B06["BF05-06: 触发熔断或诚实观望\n输出 NO_TRADE 并写入完整Trace"]
    end

    subgraph L2["泳道2: 节点B 纯PA多模态视觉分析员 (Antigravity/LLM)"]
        B07["BF05-07: 输入四尺度实时图 + 原书对照图\n+ 纯PA知识包 (零电报/新闻)"]
        B08["BF05-08: 先证伪再立论推理\n先逐条排查TRAP卡再评估ENTRY卡"]
        B09["BF05-09: 输出强类型 PurePASetup\n(含入场区/失效位/引用card_id/页码/2条技术反证)"]
    end

    subgraph L3["泳道3: Layer-3 确定性硬校验引擎 (F05 Validator)"]
        B10{"BF05-10: has_valid_setup == True?"}
        B11["BF05-11: 执行全量硬校验规则\nVAL-001~010 + BPA-NEV-001~008 + STK-NEV-001~002"]
        B12{"BF05-12: 全部硬校验通过\nissues == []?"}
    end

    subgraph L4["泳道4: 持久化与下游交接 (SQLite / EventBus)"]
        D01[("TBL-08: analysis_runs\n记录每轮Setup/校验日志/Token")]
        D02[("TBL-14: llm_usage_ledger")]
        E01["发布 EV-007 (pa.setup_frozen)\n移交节点C(F06)"]
    end

    B01 --> B02
    B02 --> B07
    B07 --> B08
    B08 --> B09
    B09 --> D02
    B09 --> B10
    B10 -- "False(诚实无机会)" --> B06
    B10 -- "True(申报开仓)" --> B11
    B11 --> D01
    B11 --> B12
    B12 -- "通过" --> B03
    B03 --> D01
    B03 --> E01
    B12 -- "驳回" --> B04
    B04 -- "否(仅第1轮且新错)" --> B05
    B05 --> B07
    B04 -- "是(同错熔断/耗尽)" --> B06
    B06 --> D01
```

### 5.2 业务步骤担当明细表（`BF-05`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF05-01` | Pipeline | 消费 `EV-006` + `KnowledgeBundle` | **上下文防火墙断言**：扫描入参对象树与 Prompt 文本，断言绝不含 `MacroStateBoard`、`macro_events`、`tg_raw_messages` 键名或文本片段 | `EV-006`, `KnowledgeBundle` | 洁净输入载荷 | `F05-P01` | 违背隔离立即抛出 `ERR-F05-001` 中止，严禁带污看图 |
| `BF05-02` | Pipeline | 防火墙通过 | 初始化循环参数：`attempt=1`, `max_attempts=2`, `seen_signatures=set()`, `dead_ends=[]` | — | 循环上下文 | `F05-P02` | 若使用外部 API，先向 `F10` 检查日预算未满 100% |
| `BF05-07` | 节点 B | 每轮循环启动 | 装配多模态请求：系统指令 + 知识包 + 压缩结构 JSON + 实时多尺度 PNG + ≤2 组原书正反对照 PNG（第 2 轮附加 `repair_feedback` 与 `dead_ends`） | 洁净载荷, `FS-02`, `FS-04` | 多模态推理请求 | `F05-P03` | 外部 API 遇 429/5xx 退避重试 2 次或切备选模型 |
| `BF05-08` | 节点 B | 视觉模型处理 | 强制按「先排查 `TRAP_WARNING`/`DISCRIMINATOR` → 与原书正反图逐 K 比对差异 → 再立论」顺序推理 | 多模态请求 | 结构化思考与输出 | `F05-P03` | 禁止虚构未在卡片或规则中出现的规则 ID |
| `BF05-09` | 节点 B | 推理返回 | 按 `PurePASetupV22` Pydantic Schema 严格解析，记录 Token/延迟至 `TBL-14` | 模型输出 | `PurePASetupV22`, `TBL-14` | `F05-P03` | JSON/Schema 解析失败记 `ERR-F05-002` 按单次失败计 |
| `BF05-10` | Validator | 解析完成 | 若 `has_valid_setup == False`，直接按诚实观望正常退出（绝不强迫重跑编造机会） | `PurePASetupV22` | 退出或校验 | `F05-P04` | 记入 `TBL-08` 供命中率审计 |
| `BF05-11` | Validator | `has_valid_setup == True` | 运行全部确定性校验：`VAL-001~010`（几何、净 R:R≥2.0、ATR 宽度、入场偏离、规则/卡片 ID 真实性、显式失效条件）+ `BPA-NEV-001~008` + `STK-NEV-001~002` + `CODE-*` 护栏 | `PurePASetupV22`, `MergedSnapshot` | `ValidationResult` | `F05-P05` | 纯本地 0-Token 执行，耗时 `< 10ms` |
| `BF05-12` | Validator | 校验完成 | 判断 `len(issues) == 0` | `ValidationResult` | 通过/驳回 | `F05-P05` | 每条失败均含 `rule_id`, `location`, `expected`, `saw` |
| `BF05-03` | Pipeline | 校验全部通过 | 深度拷贝并冻结 `FrozenPurePASetup`（附不可变字段 SHA256 哈希），写入 `TBL-08` 并发布 `EV-007` | `PurePASetupV22`, `ValidationResult` | `TBL-08`, `EV-007` | `F05-P06` | 下游节点 C 必须校验该哈希，防篡改技术价位 |
| `BF05-04` | Pipeline | 校验驳回 | 生成错误签名 `tuple(sorted(rule_id:location))`；若命中 `seen_signatures`（同错）或 `attempt >= 2` 立即熔断 | `ValidationResult` | 熔断或重试 | `F05-P07` | 防止 AI 为讨好校验器反复试错编造假点位 |
| `BF05-05` | Pipeline | 第 1 轮驳回且为新错 | 记录本次失败组合至 `dead_ends`，格式化 `Expected vs Saw` 精准反馈回传节点 B 执行第 2 轮 | `ValidationResult` | `repair_feedback` | `F05-P07` | 最多允许 1 次修正 |
| `BF05-06` | Pipeline | 诚实无机会 / 熔断 | 将最终决策 `NO_TRADE`、熔断原因码（`SAME_VALIDATION_ERROR_TWICE` / `MAX_ATTEMPTS_EXHAUSTED`）与全轮日志持久化至 `TBL-08` | Trace 记录 | `TBL-08` | `F05-P08` | 流程安全闭环，不推送骚扰消息 |

---

## 6. 功能 `F06` 业务流程：节点 C 宏观共振融合、`SPY/QQQ` 顺逆风裁定与魔鬼代言人复核（`BF-06`）

### 6.1 功能泳道图（`BF-06`）

```mermaid
flowchart TD
    subgraph L1["泳道1: 宏观融合门禁与完整性校验 (F06 Fusion Gate)"]
        B01["BF06-01: 消费 EV-007 (冻结纯PA结论)\n校验 FrozenSetup SHA256 防篡改"]
        B02["BF06-02: 读取最新美股 MacroStateBoard\n+ 活跃高权事件 + 风险静音窗 + SPY/QQQ/VIX"]
        B03{"BF06-03: 命中重大数据静音窗\nVAL-009 (公布前30m至后15m)?"}
        B04["BF06-04: 计算大盘对称约束\nSTK-NEV-003 (SPY/QQQ强单边逆风判定)"]
    end

    subgraph L2["泳道2: 节点C 宏观融合与魔鬼代言人 (独立上下文)"]
        B05["BF06-05: 独立只读上下文推理\n评估宏观共振度 ALIGNED/NEUTRAL/CONFLICT"]
        B06["BF06-06: 强制魔鬼代言人挑刺\n必须生成 >=2 条具体风险反证理由"]
        B07["BF06-07: 按四级裁定矩阵输出初步 verdict\n与建议仓位系数 (1.0x / 0.5x / 0)"]
    end

    subgraph L3["泳道3: 后置确定性门禁与去重冷却 (F06 Post-Guard)"]
        B08{"BF06-08: 校验反证条数 >= 2\n且未篡改冻结技术价位?"}
        B09["BF06-09: 应用确定性降级覆盖\n(STK-NEV-003 强逆风上限0.5x/WAIT)"]
        B10{"BF06-10: 检查同标的同方向\n活跃持仓/近期建议重叠度 > 70%?"}
        B11["BF06-11: 落盘开仓建议或VETO影子单\n发布 EV-008 (rec.finalized)"]
    end

    subgraph L4["泳道4: 持久化层 (SQLite WAL)"]
        D01[("TBL-03~05: 宏观事件/状态板/静音窗")]
        D02[("TBL-08 & TBL-09: Trace更新与建议单台账")]
        D03[("TBL-10: 活跃持仓表(去重比对)")]
    end

    B01 --> B02
    D01 --> B02
    B02 --> B03
    B03 -- "是(硬静音窗)" --> B11
    B03 -- "否" --> B04
    B04 --> B05
    B05 --> B06
    B06 --> B07
    B07 --> B08
    B08 -- "反证不足(重跑1次仍不足则降级WAIT)" --> B06
    B08 -- "合法" --> B09
    B09 --> B10
    D03 --> B10
    B10 -- "高度重复(抑制推送仅记Trace)" --> D02
    B10 -- "新独立机会或VETO影子单" --> B11
    B11 --> D02
```

### 6.2 业务步骤担当明细表（`BF-06`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF06-01` | Fusion Gate | 消费 `EV-007` | 重算冻结纯 PA 关键价位（入场区、失效位、方向、规则 ID）SHA256，与上游校验和比对 | `EV-007` | 只读冻结对象 | `F06-P01` | 校验和不匹配报 `ERR-F06-001` 立即中止 |
| `BF06-02` | Fusion Gate | 冻结校验通过 | 读取 `TBL-04` 最新美股 `MacroStateBoard`、`TBL-03` 活跃 Top 8 事件、`TBL-05` 静音窗以及 `SPY/QQQ/VIX` 当日大盘周期 | `TBL-03`~`05`, `FS-01` | 宏观融合上下文 | `F06-P02` | 状态板超过 `6h` 未更新标记 `MACRO_STALE` 并在卡片警示 |
| `BF06-03` | Fusion Gate | 宏观上下文就绪 | 确定性检查 `now_utc` 是否落入任意 `HIGH`/`EXTREME` 美股静音窗 `[start_utc, end_utc]`（前 30m ~ 后 15m） | `TBL-05` | 硬拦截或放行 | `F06-P03` | 命中则跳过 LLM 直接产出 `verdict=VETO`（`VETO_RISK_WINDOW`）记为影子单 |
| `BF06-04` | Fusion Gate | 未命中静音窗 | 按 `STK-NEV-003` 确定性判定个股方向与 `SPY/QQQ` 日线周期的顺逆风关系（强空头大盘做多 / 强多头大盘做空 → `COUNTER_MARKET_HARD`） | `SPY/QQQ` 周期, 方向 | `market_headwind_flag` | `F06-P04` | 若标的本身为 `SPY`/`QQQ` 则豁免 |
| `BF06-05` | 节点 C | 开启全新独立上下文 | 以 XML 沙箱传入宏观板与冻结纯 PA 摘要（显式禁改技术价位），判定宏观共振度 `ALIGNED`/`NEUTRAL`/`CONFLICT_MINOR`/`CONFLICT_MAJOR` | 冻结 PA + 宏观板 | 宏观共振评估 | `F06-P05` | 推理失败按保守策略降级为 `WAIT` 并记 `ERR-F06-003` |
| `BF06-06` | 节点 C | 共振评估中 | **强制魔鬼代言人**：结合纯 PA 技术反证与宏观/大盘/板块风险，产出 `>= 2` 条具体、可核验的可能导致判断失效的反面理由 | 冻结 PA + 宏观板 | `da_reasons` (list) | `F06-P05` | 拒绝空泛套话（长度 `< 12` 字或通用模板判无效） |
| `BF06-07` | 节点 C | 反证生成完成 | 对照四级裁定矩阵输出 `APPROVE_FULL(1.0x)` / `APPROVE_REDUCED(0.5x)` / `WAIT(0x)` / `VETO(0x)` 及中文综合研判 | 共振度, 反证 | `MacroReviewOutput` | `F06-P06` | 同步写入 `TBL-14` Token 审计 |
| `BF06-08` | Post-Guard | 节点 C 返回 | Python 硬检查：`len(da_reasons) >= 2` 且未修改任何冻结价位；不达标允许定向补齐 `1` 次，仍不达标降级 `WAIT` | `MacroReviewOutput` | 校验结果 | `F06-P07` | 保障反证纪律 100% 落地 |
| `BF06-09` | Post-Guard | 校验通过 | 若 `BF06-04` 标记 `COUNTER_MARKET_HARD`（`STK-NEV-003`）且模型给了 `APPROVE_FULL`，确定性代码强制降级为 `APPROVE_REDUCED(0.5x)` 或 `WAIT` | `market_headwind_flag` | 最终 `verdict` | `F06-P07` | 代码兜底确保大模型绝不绕过大盘逆风铁律 |
| `BF06-10` | Post-Guard | 最终裁定确定 | 查 `TBL-09`/`TBL-10`：若同标的同方向已有 `ACTIVE` 持仓或 24h 内未过期建议且入场区重叠度 `> 70%`，抑制重复推送 | `TBL-09`, `TBL-10` | 去重标志 | `F06-P08` | 重复信号仅追加记录到 `TBL-08`，避免刷屏 |
| `BF06-11` | Post-Guard | 非重复（含 VETO 影子单） | 写入 `TBL-09`（`VETO` 标 `is_shadow=1`，供 `F09` 统计宏观否决价值），更新 `TBL-08`，非 `VETO` 发布 `EV-008` 交付推送 | 最终裁定对象 | `TBL-08`, `TBL-09`, `EV-008` | `F06-P09` | `VETO` 单不打扰用户手机，但照常参与 5/10/20 日 MFE/MAE 追踪 |

---

## 7. 功能 `F07` 业务流程：Telegram Bot 开仓建议推送、交互反馈与运维指令（`BF-07`）

### 7.1 功能泳道图（`BF-07`）

```mermaid
flowchart TD
    subgraph L1["泳道1: 上游事务发件箱 (TBL-15 notification_outbox)"]
        B01["BF07-01: F06/F08/F09/F10 在业务事务内\n按 UNIQUE(dedup_key) 原子写入 TBL-15"]
    end

    subgraph L2["泳道2: 发件箱消费、排版与差异化投递引擎 (F07 Dispatcher)"]
        B02["BF07-02: FOR UPDATE SKIP LOCKED 抢占 PENDING\n置 SENDING(带租约) 并检查 /mute 静音穿透"]
        B03["BF07-03: 按P1~P4模板渲染HTML卡片(<=950字/64B)\n若P2/P4属超时重试则标题自动附加 (重发 #n)"]
        B04["BF07-04: 调官方Bot API发送\n成功写SENT; 未发出异常安全重试;\n发出后响应超时: P1/P3标AMBIGUOUS不重发 / P2/P4带重发标记重试"]
    end

    subgraph L3["泳道3: 交易员与官方 Bot API (User / IF-EXT-02)"]
        B05["BF07-05: 交易员查看图文卡片\n点击内联按钮或回复成交价/误判原因"]
        B06["BF07-06: 交易员发送主动指令\n/macro /analyze /positions /review /log /mute /health"]
    end

    subgraph L4["泳道4: 鉴权、回调幂等与指令路由 (F07 Handler)"]
        B07{"BF07-07: 校验 chat_id ==\nTG_ADMIN_CHAT_ID?"}
        B08["BF07-08: 解析64B回调并查幂等键\n防双击重复触发状态变更"]
        B09["BF07-09: 更新按钮锁定态与Reply提示\n发布 EV-009 (user.action_feedback)"]
        B10["BF07-10: 执行只读查询/补录(/log)或发布 EV-013\n即时回传结果"]
    end

    subgraph L5["泳道5: 持久化层 (PostgreSQL 16+)"]
        D01[("TBL-09/10/11/13/15: 建议/持仓/预警/反馈/发件箱")]
        D02[("TBL-04/08/14: 宏观/Trace/预算只读")]
    end

    B01 --> D01
    D01 --> B02
    B02 -- "静音抑制(P1/P3/黄橙警)" --> D01
    B02 -- "放行发送(含P2红警/P4致命穿透)" --> B03
    B03 --> B04
    B04 -- "P2/P4超时重试(最多3次)" --> B03
    B04 --> D01
    B04 --> B05
    B05 -- "CallbackQuery/Reply" --> B07
    B06 -- "Command" --> B07
    B07 -- "陌生人(静默丢弃记安全日志)" --> D01
    B07 -- "管理员放行(回调)" --> B08
    B07 -- "管理员放行(指令)" --> B10
    B08 --> D01
    B08 --> B09
    B09 --> D01
    B09 -- "EV-009 交F08/F09" --> D01
    B10 --> D02
    B10 -- "结果回传" --> B04
```

### 7.2 业务步骤担当明细表（`BF-07`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF07-01` | 上游发件箱 | 上游业务事务提交 | `F06`/`F08`/`F09`/`F10` 在同一数据库事务内以 `INSERT ... ON CONFLICT(dedup_key) DO NOTHING` 写入 `TBL-15`（`P1`–`P4`），物理杜绝跨进程与重启重复入队 | 业务载荷 | `TBL-15` (`PENDING`) | `F07-P01` | 幂等键冲突自动忽略，零报错零重复 |
| `BF07-02` | Dispatcher | 轮询/事件唤醒 `TBL-15` | 执行 `SELECT ... FOR UPDATE SKIP LOCKED` 抢占 `PENDING` 任务并写入租约 `locked_until`；检查 `/mute` 时段（**`P2` 持仓红警与 `P4` 致命故障强制穿透静音**） | `TBL-15` | 抢占任务 / 静音跳过 | `F07-P02` | 静音期抑制的 `P1` 标 `SUPPRESSED_MUTED`，结束后不补发过期单 |
| `BF07-03` | Dispatcher | 抢占并放行发送 | 按 `P1`–`P4` 模板渲染安全 HTML 卡片（Caption `<= 950` 字、`callback_data <= 64B`）；**当 `P2`/`P4` 的 `retry_count >= 1`（含响应超时重发）时，标题自动前置 `（重发 #n）` 醒目标记** | `TBL-15`, `FS-02` | 媒体组/消息对象 | `F07-P03` | 超出 950 字部分自动拆分第二条续接纯文本消息 |
| `BF07-04` | Dispatcher | 排版完成 | 调官方 Bot API 发送，成功回填 `tg_message_id` 置 `SENT`；区分网络未发出（DNS/429 → 安全退避重试）与发出后读响应超时（`AMBIGUOUS_TIMEOUT`）：**`P1/P3` 置 `AMBIGUOUS_TIMEOUT` 停止重发防刷屏；`P2/P4` 宁可重发绝不漏发，携带 `（重发 #n）` 标记继续重试（上限 3 次）** | 消息对象 | `IF-EXT-02`, `TBL-15` | `F07-P04` | 达到重试上限标记 `FAILED_EXPIRED` 并记 `ERR-F07-003` |
| `BF07-05` | User | 用户手机交互 | 点击 `[✅ 我已入场]`/`[⏭️ 跳过]`/`[❌ 误判标注]`/`[🔍 完整 Trace]`/`[🏁 我已平仓]`/`[👀 继续持有]`/`[❌ 误报标注]`/`[补记已入场]`，或回复卡片输入成交价/误判原因 | Bot 卡片 | `CallbackQuery` / `Reply` | `F07-P05` | 回复消息通过 `reply_to_message_id` 自动关联原单 |
| `BF07-06` | User | 用户主动查询 | 输入 `/macro`、`/analyze <SYM>`、`/positions`、`/review [7d\|30d]`、`/log <rec_id> entered <price>`、`/mute <时长>`、`/health`、`/watchlist` | 文本指令 | `Update` | `F07-P07` | 参数格式错误返回清晰中文用法示例 |
| `BF07-07` | Handler | 收到任意入站 Update | **严格身份白名单校验**：`effective_chat.id == TG_ADMIN_CHAT_ID` | `Update`, `FS-05` | 放行/拦截 | `F07-P05` | 非白名单静默忽略零响应，记录 `ERR-F07-002` 安全审计日志 |
| `BF07-08` | Handler | 管理员点击按钮 | 立即 `answer_callback_query()` 消除转圈；校验回调负载格式与 `TBL-09`/`10` 当前状态，拦截重复双击 | `CallbackQuery`, `TBL-09`/`10` | 状态变更决策 | `F07-P06` | 已入场再次点击仅提示“该单已在结构监控中” |
| `BF07-09` | Handler | 合法有效交互 | 更新原卡片按钮状态（如已点击项标勾锁定），若是 `[❌ 误判标注]` 或 `[✅ 我已入场]` 弹出引导回复提示，发布 `EV-009` | 交互动作 | `EV-009`, `TBL-09`/`13` | `F07-P06` | `[🔍 完整 Trace]` 直接查 `TBL-08` 现场回传不发 `EV-009` |
| `BF07-10` | Handler | 管理员发送指令 | 只读指令直接查库拼装文本秒回；`/log` 执行漏点补录并按需补绑 `F08`；`/analyze` 发布 `EV-013` 并先回受理提示 | 指令参数 | `EV-013` / `EV-009` 或回复 | `F07-P07` | `/analyze` 支持对池外合法美股临时按需拉取分析 |

---

## 8. 功能 `F08` 业务流程：已入场持仓 0-Token 结构失效持续监控与三级预警（`BF-08`）

### 8.1 功能泳道图（`BF-08`）

```mermaid
flowchart TD
    subgraph L1["泳道1: 持仓生命周期管理 (F08 Position Store)"]
        B01["BF08-01: 消费 EV-009 (用户点击 我已入场)\n绑定持仓结构档案写入 TBL-10 (ACTIVE)"]
        B02["BF08-02: 接收用户回复自定义成交价\n更新 actual_entry_price (绝不改初始结构失效位)"]
        B03["BF08-03: 消费 EV-009 (用户点击 我已平仓)\n置位 CLOSED 并停止该持仓监控"]
    end

    subgraph L2["泳道2: 双通道触发与基线更新 (F08 Monitor Engine)"]
        B04["BF08-04: 接收双通道触发\n通道A: EV-004(1H/1D收盘) / 通道B: EV-003(4-5级宏观) & EV-005(财报)"]
        B05["BF08-05: 0-Token计算最新结构快照\n更新动态阶梯防线 Major HL / Major LH"]
        B06["BF08-06: 逐条评估12条失效判据\nINV-LONG-001~006 / INV-SHORT-001~006"]
        B07{"BF08-07: 是否触发任一\n黄/橙/红结构失效条件?"}
    end

    subgraph L3["泳道3: 洗盘甄别与预警防抖 (F08 Alert Gate)"]
        B08{"BF08-08: 需高阶视觉甄别?\n(如首次洗盘回测 vs 真正破位)"}
        B09["BF08-09: 调 F04 (POST_ENTRY_WATCH)\n装包失效与洗盘甄别卡复核确认"]
        B10{"BF08-10: 防抖去重检查\n同持仓同规则同级别未重复发送?"}
        B11["BF08-11: 渲染最新1D/1H失效标注图\n(标出初始失效位/MHL-MLH/破坏K线)"]
        B12["BF08-12: 写 TBL-11 并发布 EV-010\n推送P2预警卡片 (附card_id与页码[p.XX])"]
    end

    subgraph L4["泳道4: 持久化层 (SQLite / Parquet / PNG)"]
        D01[("TBL-10: tracked_positions")]
        D02[("FS-01 & TBL-03/07: K线/宏观/财报")]
        D03[("TBL-11 & FS-02: 预警记录与最新图")]
    end

    B01 --> D01
    B02 --> D01
    B03 --> D01
    B04 --> D01
    D02 --> B05
    D01 --> B05
    B05 --> D01
    B05 --> B06
    B06 --> B07
    B07 -- "否(顺势健康保持静默)" --> D01
    B07 -- "是" --> B08
    B08 -- "硬红警/财报/突发宏观直通" --> B10
    B08 -- "复杂形态异动(可选)" --> B09
    B09 -- "确认属正常洗盘" --> D01
    B09 -- "确认结构受损" --> B10
    B10 -- "同级别已发过(降噪抑制)" --> D01
    B10 -- "新预警或级别升级(黄->橙->红)" --> B11
    B11 --> D03
    B11 --> B12
    B12 --> D03
```

### 8.2 业务步骤担当明细表（`BF-08`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF08-01` | Position Store | 消费 `EV-009 (ENTERED)` | 从 `TBL-09` 复制方向、执行周期(`1D`/`1H`)、参考入场价、**初始结构失效位**、来源 `origin_card_ids` 与 `setup_type`，写入 `TBL-10 (status=ACTIVE)` | `EV-009`, `TBL-09` | `TBL-10`, `EV-011` | `F08-P01` | 同 `rec_id` 已绑定直接幂等忽略报 `ERR-F08-001` |
| `BF08-02` | Position Store | 用户回复自定义成交价 | 校验价格在参考入场价 `± 10%` 合理区间内，更新 `actual_entry_price`；**严格保持 `initial_invalidation_level` 由结构决定而不随成交价乱改** | 回复文本 | `TBL-10` | `F08-P02` | 非法数值回复格式报错 `ERR-F08-002` |
| `BF08-03` | Position Store | 消费 `EV-009 (CLOSED)` | 将 `TBL-10.status` 置为 `CLOSED`，记录 `closed_at_utc` 与用户备注，移出活跃盯盘集 | `EV-009` | `TBL-10`, `EV-011` | `F08-P03` | 已关闭持仓忽略后续一切收盘巡检 |
| `BF08-04` | Monitor Engine | `EV-004`/`EV-003`/`EV-005` | 筛选 `TBL-10` 中所有受影响的 `ACTIVE` 持仓（按标的及大盘关联） | `TBL-10`, 事件 | 待检持仓列表 | `F08-P04` | 无活跃持仓直接 0-Token 返回 |
| `BF08-05` | Monitor Engine | 持仓进入巡检 | 读取最新闭合 `1H`/`1D` K 线，运行 0-Token 结构指标，按 `CODE-13-02` / `CODE-46-01` 在创出有效新极值后阶梯更新 `current_major_swing`（MHL/MLH），**绝不自动下止损单** | `FS-01`, `TBL-10` | 更新后持仓快照 | `F08-P05` | 行情滞后跳过本次并记 `WARN` |
| `BF08-06` | Monitor Engine | 基线更新完成 | 逐条运行 12 条判据：多头 `INV-LONG-001~006` / 空头 `INV-SHORT-001~006`（含收盘破位、2-3 连反向强实体、10 根破趋势线、20 根末期高潮、20 根 Endless PB/Stairs、二次触损、4-5 级反向宏观、距财报 `<= 2` 交易日） | 快照, `TBL-03`, `TBL-07` | 命中规则列表 | `F08-P06` | 单条规则异常捕获隔离记 `ERR-F08-003`，不中断其余 11 条 |
| `BF08-07` | Monitor Engine | 判据评估完成 | 判断是否命中任意失效规则；若未命中说明原结构健康，静默不打扰 | 命中规则列表 | 触发/静默 | `F08-P06` | 同步记录顺势健康心跳供 `/positions` 展示 |
| `BF08-08` | Alert Gate | 命中失效规则 | 规则分流：明确硬红警（`INV-*-001/002/005/006`）直通预警；复杂形态类（如首次回测 vs 真正反转、高潮衰竭橙警）可选择性触发 `BF08-09` 甄别 | 命中规则列表 | 直通/复核 | `F08-P07` | 默认 0-Token 确定性模式即可独立工作 |
| `BF08-09` | Alert Gate | 需高阶视觉甄别 | 调 `F04`（`POST_ENTRY_WATCH` 模式）仅装包 `INVALIDATION` 与洗盘甄别卡，复核是否属于正常首次回测入场价 | `KnowledgeBundle`, 图表 | 确认/洗盘标注 | `F08-P07` | 若复核为正常洗盘仅记日志，不推送恐慌红警 |
| `BF08-10` | Alert Gate | 确认需发预警 | 防抖去重：同一 `(position_id, inv_rule_id)` 在同级别 `4` 小时内不重复刷屏；但若级别升级（黄→橙→红）或出现全新失效规则**立即穿透放行** | `TBL-11` | 放行/抑制 | `F08-P08` | 用户点过 `[👀 继续持有观察]` 后同条黄/橙警静默 1 周期，新红警仍强制穿透 |
| `BF08-11` | Alert Gate | 预警放行 | 渲染最新 `1D`/`1H` 失效标注图（红虚线标初始失效位与当前 MHL/MLH、箭头高亮破坏 K 线） | `FS-01`, 命中的 K 线 | `FS-02` PNG | `F08-P09` | 绘图失败降级为纯文本预警确保不错过时效 |
| `BF08-12` | Alert Gate | 标注图生成 | 写 `TBL-11`，发布 `EV-010`，附准确 `inv_rule_id`、原卡片 `card_id`、笔记页码 `[p.XX]` 及交互按钮 `[🏁 我已平仓]`/`[👀 继续持有]`/`[❌ 误报标注]` | 预警载荷 | `TBL-11`, `EV-010` | `F08-P09` | 绝对不输出自动下单或机械保本指令 |

---

## 9. 功能 `F09` 业务流程：轻量化 MFE/MAE 事后追踪、周度归因与知识库迭代闭环（`BF-09`）

### 9.1 功能泳道图（`BF-09`）

```mermaid
flowchart TD
    subgraph L1["泳道1: 双轨入场反推与 MFE/MAE 结算器 (F09 Tracker)"]
        B01["BF09-01: 1H/1D收盘后(EV-004)\n轨道A: 用1H行情自动反推建议是否触及入场区\n(INFERRED_FILLED/MISSED/FRONT_INV/EXPIRED)"]
        B02["BF09-02: 轨道B容错: 触区2h仍UNRESPONDED\n发静默提醒([补记已入场]/[确认未跟])防漏点"]
        B03["BF09-03: 每日1D收盘结算5/10/20日双轨MFE/MAE\n并关联TBL-11量化失效预警避险价值(alert_saved_r)"]
    end

    subgraph L2["泳道2: 周度归因与系统升级引擎 (F09 Postmortem)"]
        B04["BF09-04: 每周日 UTC 22:00 或 /review 触发\n双轨聚合绩效(客观反推 vs 实盘跟单 vs VETO影子单)"]
        B05["BF09-05: 筛选高MAE亏损单、人工误判/误报单\n调取 TBL-08 全链路 Trace 快照"]
        B06["BF09-06: 按四层归因生成升级提案草案\nLayer1几何 / 知识路由 / 原子卡片 / Layer3红线"]
        B07["BF09-07: 写入 TBL-13 并原子入 TBL-15 发件箱\n推送 P3 周度复盘简报给交易员"]
    end

    subgraph L3["泳道3: 交易员审批与离线重放回归门禁 (User / Replay)"]
        B08["BF09-08: 交易员审阅提案\n人工确认修订 rules/cards/validator 代码"]
        B09["BF09-09: 运行离线重放器 replay_run.py\n(只读生产库隔离)对比修订前后差异"]
        B10["BF09-10: 运行黄金题库与单测回归\n全部通过后提交版本库上线"]
    end

    subgraph L4["泳道4: 持久化与代码资产 (PostgreSQL 16+ / Git)"]
        D01[("TBL-08/09/11: Trace/建议单/预警")]
        D02[("TBL-12 & TBL-13 & TBL-15: MFE-MAE/提案/发件箱")]
        D03[("FS-04 & src/: 知识库/黄金集/代码")]
    end

    D01 --> B01
    B01 --> B02
    B01 --> B03
    B02 --> D02
    B03 --> D02
    B04 --> D02
    D01 --> B05
    B04 --> B05
    B05 --> B06
    B06 --> B07
    B07 --> D02
    B07 -- "经F07推送P3" --> B08
    B08 --> D03
    D03 --> B09
    D01 --> B09
    B09 --> B10
    B10 --> D03
```

### 9.2 业务步骤担当明细表（`BF-09`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF09-01` | Tracker | `1H`/`1D` 收盘 `EV-004` | **轨道 A（客观行情反推，零依赖手动按钮）**：用 `1H` 闭合 K 线回溯待定建议是否真实触达入场区（且未先触及 `initial_invalidation_level` 或过期），更新 `TBL-09.inferred_fill_status` 四态 | `TBL-09`, `FS-01` | `TBL-09` 更新 | `F09-P01` | 未触区直接跑飞标 `INFERRED_MISSED_RUNAWAY`，不扭曲 MFE/MAE |
| `BF09-02` | Tracker | 触区后 `2h` 仍 `UNRESPONDED` | **轨道 B（漏点容错）**：严格分离 `UNRESPONDED` 与 `SKIPPED`；若已 `INFERRED_FILLED` 且 2 小时未点按钮，经 `TBL-15` 发单行静默提醒支持补记或 `/log` 补录 | `TBL-09` | `TBL-15` 提醒 | `F09-P02` | 每单最多提醒 1 次防打扰 |
| `BF09-03` | Tracker | 每交易日 `1D` 收盘 `EV-004` | 对全部满 `5/10/20` 交易日的 `INFERRED_FILLED` 建议（含 `VETO` 影子单）精确计算复权 `MFE/MAE` 与 `reached_2r_before_1r_loss`，并关联 `TBL-11` 量化预警避险价值 `alert_saved_r` | `FS-01`, `TBL-09`, `TBL-11` | `TBL-12` | `F09-P02`, `F09-P03` | 缺数据报 `ERR-F09-001` 待补洞重算 |
| `BF09-04` | Postmortem | 每周日 UTC 22:00 / `/review` | 聚合 7d/30d 双轨统计：按 `card_id`/Rule ID、宏观共振、`VETO` 影子单、电报频道分别输出“客观反推口径”与“实盘跟单口径”绩效 | `TBL-09`, `TBL-12`, `TBL-03` | 周期绩效报告 | `F09-P04` | 连续 ≥5 单负期望（`avg MFE_R < avg MAE_R`）自动标黄预警 |
| `BF09-05` | Postmortem | 聚合完成 | 抽取所有用户标记 `FALSE_SIGNAL` / `FALSE_ALERT` 及 `MAE_R >= 1.5` 且漏预警样本，加载对应 `TBL-08` Trace 快照 | `TBL-08`, `TBL-09`, `TBL-11` | 异常复盘样本集 | `F09-P05` | 快照附件超 90 天清理时降级用表内摘要字段 |
| `BF09-06` | Postmortem | 样本集就绪 | 按四层归因分类（Layer-1 / 知识路由 / 卡片 / Layer-3 / 噪音频道）生成结构化修订提案（**严禁自动改代码/规则**） | 样本集 | `TBL-13` 草案 | `F09-P06` | 严格遵守人工审批演进原则 |
| `BF09-07` | Postmortem | 草案落库 | 同事务写入 `TBL-13` 与 `TBL-15` 发件箱，发布 `EV-012` 推送静默 `P3` 周度简报 | `TBL-13` | `TBL-15`, `EV-012` | `F09-P07` | 无新增样本时仅发简明周报 |
| `BF09-08` | User | 收到周报 | 交易员审阅 `TBL-13` 提案，决定采纳或驳回，手动/协助更新知识卡、校验器或频道权重，并将典型误判收录黄金题库 | `TBL-13` | 代码/规则变更 | `F09-P08` | 被驳回提案标记 `REJECTED` 防止下周重复提报 |
| `BF09-09` | Replay | 变更待验证 | 运行 `tools/replay_run.py --run-id <id>`（强制只读 DB 角色 + 禁发 Telegram）重放历史快照，输出修订前后 Diff | `TBL-08`, 新规则 | 离线对比报告 | `F09-P08` | 企图写生产库或发推送立即抛 `ERR-F09-004` |
| `BF09-10` | Replay | 离线对比满意 | 运行 `uv run pytest -v`、`audit_knowledge_base.py` 与美股黄金题库回归，全部通过后正式提交上线 | 测试套件 | 新版本生效 | `F09-P08` | 回归退化阻断合并 |

---

## 10. 功能 `F10` 业务流程：共通基础设施（启动校验、事件总线、预算熔断、监管与优雅停机）（`BF-10`）

### 10.1 功能泳道图（`BF-10`）

```mermaid
flowchart TD
    subgraph L1["泳道1: 进程监管器 (F10 Supervisor)"]
        B01["BF10-01: 启动加载 .env 与 config/*.yaml\n执行 Pydantic Fail-Fast 全量校验"]
        B02["BF10-02: 初始化 Clock / PostgreSQL 连接池 /\n表迁移 / EventBus / LLM预算守卫"]
        B03["BF10-03: asyncio.TaskGroup 拉起各常驻服务\n持续心跳巡检与崩溃计数"]
        B04{"BF10-04: 单服务异常退出\n5分钟内崩溃 <= 3次?"}
        B05["BF10-05: 捕获 SIGINT/SIGTERM\n发布 EV-015 启动15秒优雅停机"]
    end

    subgraph L2["泳道2: 事件总线与预算守卫 (F10 EventBus & Budget)"]
        B06["BF10-06: 接收上游 publish(event)\n按独立 subscriber Queue(500) 投递"]
        B07{"BF10-07: 目标队列已满\n或超出每日LLM预算?"}
        B08["BF10-08: 预算80%发WARN / 100%硬熔断\n阻断非高优LLM调用 (保留0-Token监控)"]
    end

    subgraph L3["泳道3: 数据治理、发件箱回收与维护 (F10 Maintenance)"]
        B09["BF10-09: 每30s回收TBL-15超时租约\n每日归零预算 / 每周清理90天过期附件与表"]
        B10["BF10-10: 停机收尾等待在途DB事务完成\n优雅排空并关闭 PostgreSQL 连接池"]
    end

    subgraph L4["泳道4: 持久化与告警通道 (PostgreSQL 16+ / Bot)"]
        D01[("TBL-01/14/15: 迁移/费用/发件箱")]
        D02[("FS-02/FS-03/TBL-02: 过期归档清理")]
        E01["写TBL-15并发布EV-014(P4告警)"]
    end

    B01 -- "配置非法(立即退出非0码)" --> E01
    B01 -- "配置合法" --> B02
    B02 --> D01
    B02 --> B03
    B03 --> B04
    B04 -- "是(自动重启单服务)" --> B03
    B04 -- "否(连续崩溃熔断)" --> E01
    B06 --> B07
    B07 -- "正常投递" --> D01
    B07 -- "队列满/预算超限" --> B08
    B08 --> E01
    B09 --> D02
    B09 --> D01
    B05 --> B10
    B10 --> D01
```

### 10.2 业务步骤担当明细表（`BF-10`）

| 步骤ID | 所属泳道 | 触发条件 | 详细业务动作 | 输入物/表 | 输出物/事件 | 详细处理ID | 异常/例外分支 |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `BF10-01` | Supervisor | 进程启动 `python -m src.main` | 解析 `.env` 与 `config/*.yaml`，Pydantic 强校验全部必填密钥、白名单格式、风控上下界，严禁带病启动 | `FS-05` | `AppConfig` | `F10-P01` | 任一必填配置缺失/越界抛出 `ERR-F10-001` 立刻退出 |
| `BF10-02` | Supervisor | 配置校验通过 | 实例化 `SystemClock`（Seam 1），建立 PostgreSQL 16+ `asyncpg` 连接池，按 `TBL-01` 幂等迁移建表，校验 `knowledge/manifest.yaml` | `AppConfig`, `TBL-01` | 运行时底座 | `F10-P02` | DB 连通失败或迁移冲突报 `ERR-F10-002` 中止 |
| `BF10-03` | Supervisor | 底座就绪 | 按依赖顺序拉起常驻协程（Listener/Macro/Market/Scanner/Pipeline/Monitor/Bot/Maintenance），记录各协程最近心跳时间戳 | 服务实例表 | 运行态集群 | `F10-P03` | 单服务异常绝不拖死全进程事件循环 |
| `BF10-04` | Supervisor | 捕获子协程未处理异常 | 统计 5 分钟滑窗崩溃次数：`<= 3` 次指数退避重启并记 `ERROR`；`> 3` 次置 `DEGRADED` 并推送 `EV-014` P4 紧急告警 | 异常栈 | 重启或 `EV-014` | `F10-P03` | 避免死循环打爆 CPU 或接口封禁 |
| `BF10-05` | Supervisor | `SIGINT` / `SIGTERM` | 立即停止入口监听器，发布 `EV-015` 通知在途任务优雅收尾，最长宽限 `15s` | OS 信号 | `EV-015` | `F10-P04` | 超时 `15s` 强制取消剩余挂起协程防进程僵死 |
| `BF10-06` | EventBus | 任意模块调用 `publish()` | 向该事件类型全部订阅者的独立 `asyncio.Queue(maxsize=500)` 非阻塞投递，注入 `correlation_id` 与结构化日志 | `BaseEvent` | 队列消息 | `F10-P05` | 单消费者慢（如等待 LLM）绝不阻塞行情收盘与持仓失效监控 |
| `BF10-07` | EventBus & Budget | 入队或调用外部 LLM 前 | 检查目标队列是否已满；对外部 LLM API 调用实时查询 `TBL-14` 当日 UTC 累计费用对比 `LLM_DAILY_BUDGET_USD` | 队列状态, `TBL-14` | 放行/拦截 | `F10-P06` | Antigravity 原生 \$0 模式预算消耗记 `0.0`，不触发费用熔断 |
| `BF10-08` | EventBus & Budget | 预算触及 80% / 100% 或队列满 | 80% 发 `EV-014 (WARN)`；100% 抛出 `BudgetExceededError` 阻断新外部 API 调用，但**保持 0-Token 电报落盘与持仓结构失效监控 100% 正常运转** | 阈值状态 | `EV-014`, 熔断标志 | `F10-P06` | 队列满按优先级丢弃低优旧消息并记 `ERR-F10-003` |
| `BF10-09` | Maintenance | 每 30s / 每日 / 每周日 UTC 03:00 | 每 30s 回收 `TBL-15` 超时租约（P2/P4 自动放回重试队列并累加 `retry_count`）；每周清理超 90 天 `FS-02` PNG 与 `TBL-02`/`TBL-15` 归档，执行 `ANALYZE` | `TBL-02`, `TBL-15`, `FS-02` | 租约恢复/释放 | `F10-P07` | 清理仅删明细附件，永久保留 `TBL-09~13` 核心复盘台账 |
| `BF10-10` | Maintenance | 停机收尾阶段 | 确认全部在途 DB 事务提交完毕，优雅排空并关闭 PostgreSQL 连接池与外部网络会话 | 连接池 | 零脏连接退出 | `F10-P04` | 确保重启后零孤儿事务与死锁 |

---

## 11. 跨功能交接契约矩阵（Hand-off Contract）

| 上游功能 | 下游功能 | 交接媒介 | 交接完整性校验（下游入口断言） | 失败/中断后的幂等重入策略 |
| :---: | :---: | :--- | :--- | :--- |
| `F01` | `F03`, `F08` | `EV-003` + `TBL-03/04/05` | `impact_score in (4,5)` 且 `expires_at > now_utc` | 以 `macro_event_id` 去重，重连补洞不重复触发已处理事件 |
| `F02` | `F03`, `F08`, `F09` | `EV-004` + `FS-01` Parquet | `bar_close_utc <= now_utc` 且 `Parquet` 尾行时间戳严格匹配 | 以 `(symbol, timeframe, bar_close_utc)` 幂等锁防止重复扫描 |
| `F03` | `F04`, `F05` | `EV-006` + `FS-02` PNG + `FS-03` JSON | 4 张 PNG 文件物理存在且大小 `> 10KB`；快照无 NaN | 以 `(symbol, drill_tf, bar_close_utc)` 去重 |
| `F04` | `F05`, `F08` | `KnowledgeBundle` 对象 | 含 `1` 份宪法 + `1~7` 张完整卡片；含机会卡时必含 `>=1` 张陷阱/甄别卡 | 确定性纯函数，任意时刻输入同指纹产出 100% 一致知识包 |
| `F05` | `F06` | `EV-007` + `TBL-08` | `validation.passed == True` 且 `FrozenSetup` SHA256 验签一致 | `run_id` 主键唯一，绝不重复推进同一已冻结分析 |
| `F06` | `F07`, `F09` | `TBL-15` 发件箱 + `TBL-09` | `len(da_reasons) >= 2` 且 `verdict` 为合法四级枚举 | `TBL-15` 以 `UNIQUE(dedup_key)` 物理防重；P1 响应超时不盲目重发 |
| `F07` | `F08`, `F09` | `EV-009` | `chat_id == TG_ADMIN_CHAT_ID` 且 `callback_query_id` 未处理 | 持仓表以 `UNIQUE(rec_id)` 约束物理防止重复绑定 |
| `F08` | `F07`, `F09` | `TBL-15` 发件箱 + `TBL-11` | `severity in (YELLOW, ORANGE, RED)` 且附真实 `inv_rule_id` 与页码 | `TBL-11` 与 `TBL-15` 物理唯一约束去重；**P2 超时带 `（重发 #n）` 重试绝不漏发** |

---

## 12. 全系统定时调度与事件触发总表

| 调度/触发任务 | 所属功能 | 触发时刻 / 频率（美东 ET 与 UTC） | 休市日行为 | 超时/漏跑补救策略 |
| :--- | :---: | :--- | :--- | :--- |
| 电报频道实时监听 | `F01` | 24/7 常驻推送（含启动回补 60m） | 照常运行（节假日亦可能突发地缘/政策） | 断线退避重连 + 启动按 `last_message_id` 回补 |
| 宏观状态板 TTL 衰减 | `F01` | 每 `10` 分钟（UTC 整分） | 照常运行 | 下个 10 分钟窗口自然追平 |
| 美股财报日历刷新 | `F02` | 每交易日 `08:00 ET`（夏令 UTC 12:00 / 冬令 13:00） | 休市跳过 | 失败后 `08:30 ET` / `09:00 ET` 自动重试 2 次 |
| 美股 `1H` K 线收盘同步 | `F02` → `F03`/`F08` | 常规盘 `10:30, 11:30, 12:30, 13:30, 14:30, 15:30, 16:00 ET` 各 `+3s` | 休市静默；半日市 `13:00 ET` 截止 | 未落库每 `2s` 重试最多 `3` 次；缺洞自动补拉 |
| 美股 `1D` 收盘全池扫描 | `F02` → `F03`/`F08`/`F09` | 每交易日 `16:00 ET + 15s`（半日市 `13:00 ET + 15s`） | 休市静默 | 若启动错失当日盘后，重启检测到 `1D` 新闭合自动补扫 |
| 每日 MFE/MAE 结算 | `F09` | 每交易日 `1D` 同步完成后（约 `16:05 ET`） | 休市静默 | 支持按历史缺失记录自动追补全部未结交易日 |
| 周度复盘归因报告 | `F09` → `F07` | 每周日 `UTC 22:00`（美东周日傍晚） | 照常运行 | 支持随时 `/review` 手动即时触发 |
| 日预算计数重置 | `F10` | 每日 `UTC 00:00:05` | 照常运行 | 直接按 SQL `WHERE date(created_at) = current_utc_date` 实时算，无状态依赖 |
| 过期附件与日志清理 | `F10` | 每周日 `UTC 03:00` | 照常运行 | 幂等扫描文件修改时间，中断下次继续 |
