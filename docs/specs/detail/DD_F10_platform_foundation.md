# F10 功能详细设计书：共通基础设施（PostgreSQL 16+ 底座、EventBus、抽象时钟、预算熔断与进程监管）

| 文档管理项 | 内容 |
| :--- | :--- |
| **文档编号** | `DD-F10` |
| **功能编号 / 名称** | `F10` · `PLATFORM_FOUNDATION`（共通基础设施：PostgreSQL 16+、EventBus、抽象时钟、配置校验、预算熔断与进程监管） |
| **对应业务流程** | [01_BUSINESS_FLOW_DESIGN.md · BF-10](../01_BUSINESS_FLOW_DESIGN.md#10-功能-f10-业务流程共通基础设施启动校验事件总线预算熔断监管与优雅停机bf-10) |
| **上游参考文档** | [00_README_SPEC_INDEX.md](../00_README_SPEC_INDEX.md)、[00_technical_architecture.md](../../design/00_technical_architecture.md)、[06_dd_extensibility_and_future_roadmap.md](../../design/06_dd_extensibility_and_future_roadmap.md) |
| **目标实现源码** | `src/core/{clock,event_bus,config,supervisor,budget,logging}.py`、`src/storage/{migrations/,database.py,repositories.py}`、`src/execution/base.py`、`src/main.py` |
| **最终更新日期** | 2026-11-23 |

---

## 1. 功能边界与架构红线

### 1.1 职责范围内（In-Scope）
1. **启动期 Fail-Fast 配置治理**：统一加载与强类型校验 `.env` 与 `config/*.yaml`，任一必填项缺失、正则非法或风控上下界倒挂立即拒启，严禁带病上线。
2. **PostgreSQL 16+ 多进程零锁底座与全库 15 表 DDL（V2.2.1 升级 · Seam 4 & Seam 6）**：采用 `SQLAlchemy 2.0 Async + asyncpg` 连接池直连本地 Docker/服务版 PostgreSQL 16+（\$0 免费），原生支持 MVCC 多进程并发写入（彻底消灭后台 Daemon + Antigravity + CLI + 未来 Web 台并发写 SQLite 时的 `database is locked`）、`JSONB + GIN` 索引、`TIMESTAMPTZ` 时区安全与 `FOR UPDATE SKIP LOCKED` 发件箱队列；单元测试层通过 `TradingRepository` 保留轻量测试库隔离能力。
3. **类型化异步 `EventBus`（Seam 3）**：为每个订阅协程分配独立有界队列（`maxsize=500`）实现背压隔离，确保耗时推理协程绝不阻塞行情收盘与持仓结构失效监控。
4. **抽象统一时钟（Seam 1 `Clock`）**：全系统唯一时间真相源（生产用 `SystemClock`，测试/历史回测无缝切 `SimulatedClock`），严格 UTC。
5. **单进程 `asyncio` Supervisor、发件箱租约回收与每日成本硬熔断**：统一监管后台常驻服务崩溃自愈、优雅停机（15 秒超时保护）、每 30 秒扫描回收 `TBL-15` 超时租约及外部 LLM API 80%/100% 预算硬熔断。
6. **6 大未来扩展接缝（Zero-Overhead Seams）**：在代码骨架中轻量预埋，未来演进无需重构核心业务。

### 1.2 绝对禁止事项（Out-of-Scope / 红线）
1. **严禁业务代码散落调用 `datetime.now()`**：所有业务模块必须依赖注入 `Clock.now_utc()`。
2. **严禁配置任何实盘券商下单私钥**：MVP 阶段 `ExecutionGateway` 仅注入 `NoOpRecommendationOnlyGateway`（调用任意实盘下单方法直接抛出 `NotImplementedError`）。
3. **严禁硬杀进程导致孤儿连接或半截发件箱租约**：停机必须执行有序排空并安全释放 PostgreSQL 连接池。

---

## 2. 6 大预埋架构接缝详细契约（Seams 1 ~ 6）

| 接缝编号 | 抽象接口 / 文件 | V2.2.1 当前实现 | 未来演进解锁能力 |
| :---: | :--- | :--- | :--- |
| **Seam 1** | `Clock` (`src/core/clock.py`) | `SystemClock`（返回 UTC `datetime`） | 切换 `SimulatedClock` 实现零改业务代码全历史回测 |
| **Seam 2** | `IntelSourceAdapter` (`src/macro/sources/base.py`) | `PublicWebChannelAdapter` + `TelethonReadOnlyAdapter` | 插拔官方经济日历 API、SEC EDGAR、X/Twitter |
| **Seam 3** | `EventBus` (`src/core/event_bus.py`) | `InProcessEventBus`（`asyncio.Queue`） | 替换为 `RedisStreamsEventBus` 拆分多进程/云端集群 |
| **Seam 4** | `TradingRepository` (`src/storage/repositories.py`) | **`PostgreSQLAsyncRepository` (`SQLAlchemy 2.0 + asyncpg`)** | 平滑扩展 TimescaleDB 超表与多副本读写分离 |
| **Seam 5** | `OrderExecutionGateway` (`src/execution/base.py`) | `DisabledExecutionGateway`（强制禁单） | 仅在未来经严格验证后开启带二次授权的半自动实盘 |
| **Seam 6** | `schema_migrations` + `ext_meta_json` (`JSONB`) | 全核心表内置版本迁移与 `JSONB` 扩展列 | 平滑新增市场字段与策略指标，不破坏旧记录 |

---

## 3. 配置强校验契约（`src/core/config.py`，Fail-Fast）

### 3.1 环境变量校验（`.env`）

| 变量名 | 类型 | 必填 | 默认值 | 校验规则 |
| :--- | :--- | :---: | :--- | :--- |
| `APP_ENV` | `Literal` | 否 | `local` | `local \| docker \| test` |
| `APP_TIMEZONE` | `str` | 否 | `Asia/Shanghai` | 必须是合法 IANA 时区名（`ZoneInfo` 校验） |
| `LOG_LEVEL` | `Literal` | 否 | `INFO` | `DEBUG \| INFO \| WARNING \| ERROR` |
| `DATA_DIR` | `Path` | 否 | `./data` | 启动时自动建目录并校验可写权限 |
| `DATABASE_URL` | `str` | 是 | `postgresql+asyncpg://pa:pa@localhost:5432/trading_pa` | PostgreSQL 16+ 异步连接串（离线重放用只读账号 `DATABASE_RO_URL`） |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `int` | 否 | `5` / `10` | `asyncpg` 连接池大小与突发上限 |
| `INFERENCE_MODE` | `Literal` | 否 | `antigravity_native` | `antigravity_native`（\$0 费默认）\| `external_api` \| `offline` |
| `TG_API_ID` / `TG_API_HASH` | `int` / `str` | 启用 F01 时必填 | `None` | 启用电报监听时非空 |
| `TG_BOT_TOKEN` | `str` | 启用 F07 时必填 | `None` | 匹配 `^\d+:[A-Za-z0-9_-]{35,}$` |
| `TG_ADMIN_CHAT_ID` | `int` | 启用 F07 时必填 | `None` | 合法非零整数 |
| `LLM_DAILY_BUDGET_USD` | `float` | 否 | `5.0` | `>= 0.0`（`antigravity_native` 模式下记 `0.0`） |

### 3.2 风控阈值配置校验（`config/risk_guards.yaml`）

| 参数名 | 默认值 | 合法边界断言 |
| :--- | :---: | :--- |
| `min_swing_net_rr` | `2.0` | `>= 1.5` |
| `allow_scalp` | `false` | V2.2 固定建议 `false` |
| `min_sl_atr` / `max_sl_atr` | `0.3` / `3.8` | `0.1 <= min_sl_atr < max_sl_atr <= 6.0` |
| `spike_max_sl_atr` | `5.5` | `>= max_sl_atr` |
| `max_entry_offset_atr` | `2.2` | `0.5 <= x <= 4.0` |
| `earnings_block_days_before` / `after` | `3` / `1` | `>= 0` |
| `macro_window_minutes_before` / `after` | `30` / `15` | `>= 5` |
| `max_pa_attempts` | `2` | 严格限制 `1 <= x <= 2` |
| `signal_dedup_overlap_threshold` | `0.70` | `0.50 <= x <= 0.95` |

---

## 4. PostgreSQL 16+ 物理初始化与核心 DDL 规范（`src/storage/migrations/`）

### 4.1 连接池与会话安全配置（`asyncpg` + `SQLAlchemy 2.0`）
- 会话强制初始化参数：`timezone = 'UTC'`、`statement_timeout = '10000ms'`、`lock_timeout = '5000ms'`、`idle_in_transaction_session_timeout = '15000ms'`；
- 连接池开启 `pool_pre_ping=True` 与 `pool_recycle=1800`，断网自愈无僵死连接；
- 生产部署提供 `docker-compose.yml` 一键拉起 `postgres:16-alpine`（挂载 `./data/pgdata`，内存占用 `~50 MB`）及专属只读角色 `pa_readonly`（仅供 `tools/replay_run.py` 与未来 Web 台使用）。

### 4.2 基础设施专属表 DDL（`TBL-01` & `TBL-14`）

#### `TBL-01`: `schema_migrations`
| 物理列名 | 类型 | NOT NULL | 键约束 | 说明 |
| :--- | :--- | :---: | :---: | :--- |
| `version` | `INTEGER` | 是 | `PK` | 递增迁移版本号（`1, 2, 3...`） |
| `name` | `TEXT` | 是 | — | 迁移脚本描述名（如 `001_init_v221_core_tables`） |
| `checksum_sha256` | `TEXT` | 是 | — | SQL 文件内容校验和（防止修改历史迁移文件） |
| `applied_at_utc` | `TIMESTAMPTZ` | 是 | `DEFAULT NOW()` | 执行时间戳 UTC |

#### `TBL-14`: `llm_usage_ledger`（LLM 调用与预算审计台账）
| 物理列名 | 类型 | NOT NULL | 键约束 | 说明 |
| :--- | :--- | :---: | :---: | :--- |
| `id` | `BIGSERIAL` | 是 | `PK` | 调用流水 ID |
| `utc_date` | `DATE` | 是 | `IDX_LLM_DATE` | UTC 日期（按日极速汇总 `SUM(estimated_cost_usd)`） |
| `run_id` | `TEXT` | 否 | — | 关联分析 `run_id`（电报抽取时可空） |
| `role` | `TEXT` | 是 | — | `macro_extract \| board_synth \| vision_pa \| macro_review \| inv_check` |
| `provider` | `TEXT` | 是 | — | `antigravity_native \| google \| anthropic \| openai \| offline` |
| `model` | `TEXT` | 是 | — | 具体模型名 |
| `input_tokens` | `INTEGER` | 是 | `DEFAULT 0` | 输入 Token 数 |
| `output_tokens` | `INTEGER` | 是 | `DEFAULT 0` | 输出 Token 数 |
| `latency_ms` | `INTEGER` | 是 | `DEFAULT 0` | 调用耗时毫秒 |
| `estimated_cost_usd` | `DOUBLE PRECISION` | 是 | `DEFAULT 0.0` | 按内置单价表估算费用（`antigravity_native` 恒为 `0.0`） |
| `created_at_utc` | `TIMESTAMPTZ` | 是 | `DEFAULT NOW()` | UTC 时间戳 |

**索引**：`INDEX idx_llm_date ON llm_usage_ledger(utc_date, provider)`。

> 注：其余 13 张业务物理表（`TBL-02` ～ `TBL-13` 与 `TBL-15 notification_outbox`）的精确列、唯一防重约束与 `JSONB` GIN 索引分别由 `DD-F01` ～ `DD-F09` 定义，并统一汇总编译入 `src/storage/migrations/001_init_v221_core_tables.sql` 随版本 `001` 一次性建库。

---

## 5. 详细处理逻辑规格（`F10-P01` ～ `F10-P07`）

### `F10-P01` & `F10-P02` 启动引导与数据库版本迁移
1. 按序执行：`load_config()`（失败立退码 `2`）→ `init_structured_json_logger()` → `init_db_and_migrate()` → `verify_knowledge_manifest()`。
2. 迁移引擎检查 `TBL-01` 已应用版本，对已执行过的迁移校验 `checksum_sha256`（若有人篡改已发布迁移脚本直接报 `ERR-F10-002` 阻断启动）；按序在单事务内执行新迁移并登记版本号。

### `F10-P03` 单进程协程监管器（Supervisor）与防崩溃风暴
- 管理常驻服务清单：`["tg_listener", "macro_processor", "market_router", "pa_scanner", "analysis_pipeline", "invalidation_monitor", "tg_bot", "maintenance_scheduler"]`。
- 每个服务封装在独立监管包装协程 `_supervise(service)` 中：
  - 每 `30s` 更新一次内存健康心跳表 `heartbeats[name] = (status, last_ok_utc, restart_count)`（供 `/health` 秒查）；
  - 捕获未处理异常时记录完整堆栈 JSON 日志，维护 5 分钟滑窗崩溃时间戳列表：
    - 若滑窗内崩溃 `<= 3` 次：按 `[3s, 10s, 30s]` 退避自动重启该单服务，发 `EV-014 (WARN)`；
    - 若滑窗内崩溃 `> 3` 次：将该服务置为 `DEGRADED_STOPPED` 防止无限重启风暴，立即发布 `EV-014 (CRIT, ERR-F10-004)`，**其余服务照常运行**！

### `F10-P04` 优雅停机协议（Graceful Shutdown）
捕获 `SIGINT` / `SIGTERM` 后严格按 4 阶段收尾（总预算 `15s`）：
1. **阶段 1（`0s`）**：置位全局 `stop_event`，立刻关闭所有外部入口（停 Telethon 新消息、停行情新调度、停 Bot 轮询），发布 `EV-015`；
2. **阶段 2（`<= 10s`）**：等待在途分析任务、预警发送与 DB 写事务自然结束；
3. **阶段 3（`<= 3s`）**：超时仍未结束的挂起任务执行 `task.cancel()` 并汇总回收；
4. **阶段 4（`<= 2s`）**：优雅排空并关闭 PostgreSQL 连接池（`await engine.dispose()`）及 HTTP/MTProto 会话，返回退出码 `0`。

### `F10-P05` `InProcessEventBus` 背压隔离与丢弃策略
- 按 `event_type` 维护 `dict[str, list[SubscriberQueue]]`，每个订阅者拥有独立 `asyncio.Queue(maxsize=500)`。
- `publish(event)` 使用 `put_nowait()` 保证**发布者绝不被慢消费者阻塞**：
  - 当某订阅者队列满（`QueueFull`）时：
    - 若事件属于高优先级（`EV-003`, `EV-009`, `EV-010`, `EV-014`, `EV-015`）：弹出队列头部 1 条低优消息腾出空间强行写入，并记 `ERR-F10-003 (ERROR)`；
    - 若事件为普通低优：丢弃本次消息并记 `ERR-F10-003 (WARNING)` 告警。

### `F10-P06` 每日外部 LLM 费用硬熔断守卫（`BudgetGuard`）
仅在调用外部计费 API（`provider != "antigravity_native"`）前执行同步门禁检查：
1. 查 `TBL-14` 当日 `utc_date` 的累计 `spend = SUM(estimated_cost_usd)`，计算 `ratio = spend / LLM_DAILY_BUDGET_USD`。
2. 判定表：

| 费用比例 `ratio` | 动作决策 | 对 0-Token 核心业务影响 |
| :--- | :--- | :--- |
| `< 0.80` | 正常放行 | 无 |
| `0.80 <= ratio < 1.00` | 放行，且当日首次跨 80% 线发送 `EV-014 (WARN)` 预算提醒 | 无 |
| `>= 1.00` | **立即抛出 `BudgetExceededError (ERR-F10-005)` 阻断外部 API**；当日首次发 `EV-014 (CRIT)` | **零影响！0-Token 电报落盘、行情 Parquet 同步、已入场持仓结构失效监控与 Bot 推送 100% 持续运转**；待分析包改落盘 `FS-03` 供 Antigravity 零费接管 |

次日 `UTC 00:00` 随 `utc_date` 切换自然归零恢复。

### `F10-P07` 发件箱租约超时回收与定期存储治理
1. **每 `30s` 扫描 `TBL-15 notification_outbox` 超时租约（防止消费者崩溃卡死消息）**：
   - 扫描 `status = 'SENDING' AND locked_until_utc < NOW()` 的僵死记录：
     - 若 `delivery_semantics == 'AT_LEAST_ONCE'`（`P2` 结构失效预警 / `P4` 致命故障）且 `retry_count < 3` → **`retry_count += 1`，置回 `PENDING` 并立即调度带 `（重发 #n）` 标记重发**；
     - 若 `delivery_semantics == 'AT_MOST_ONCE'`（`P1`/`P3`）→ 置为 `AMBIGUOUS_TIMEOUT`（防进程在收到回包前崩溃导致双份开仓建议刷屏），记 `WARN` 审计；
2. **每周日 `UTC 03:00` 定期存储清理与 `pg_dump` 逻辑备份**：
   - 清理 `FS-02` 超 90 天 PNG、`FS-03` 超 30 天已完成 JSON、`TBL-02` 超 90 天原始电报、`TBL-04` 超 90 天旧快照、`TBL-15` 超 90 天已终态发件箱记录；
   - 执行 PostgreSQL `ANALYZE` 更新统计信息，并触发每周增量/全量 `pg_dump` 压缩备份至 `data/backups/`（保留近 4 周）。

---

## 6. 错误处理与错误码总表

| 错误码 | 触发场景 | 日志级别 | 自动恢复 / 降级动作 | 是否推送告警 | 数据一致性保障 |
| :--- | :--- | :---: | :--- | :---: | :--- |
| `ERR-F10-001` | 启动 `.env` 或 `config/*.yaml` Pydantic 校验失败 | `CRITICAL` | Fail-Fast 打印精确出错字段并退出码 `2` | 否（尚未起 Bot） | 绝不带错配置启动 |
| `ERR-F10-002` | PostgreSQL 无法连接、锁超时或迁移校验和冲突 | `CRITICAL` | 迁移冲突直接退出；运行期临时断连 `pool_pre_ping` 自动重连并退避重试 3 次 | 是（P4 红警） | 事务原子回滚 |
| `ERR-F10-003` | `EventBus` 某订阅者队列达到 500 上限触发背压 | `ERROR` | 保高优事件、丢低优积压，记慢消费告警 | 是（P4 警告） | 不阻塞全局事件循环 |
| `ERR-F10-004` | 某后台服务 5 分钟内连续崩溃超过 3 次 | `CRITICAL` | 熔断停止该单服务，维持其余核心服务在线 | 是（P4 红警） | 防止 CPU/接口风暴 |
| `ERR-F10-005` | 外部 LLM 费用触及 `LLM_DAILY_BUDGET_USD` 100% | `WARNING` | 硬拦截外部计费 API，降级至本地 `FS-03` + 0-Token 守护 | 是（P4 红警） | 绝不产生超额账单 |

---

## 7. 非功能指标与安全要求
- **日志规范**：统一输出单行 JSON 日志至 `data/logs/app.jsonl`（按 20MB 滚动保留 10 份），必含字段 `ts_utc, level, service, event_id, run_id, err_code, msg`；日志过滤器自动脱敏 `TG_BOT_TOKEN`、`TG_API_HASH`、`*_API_KEY`（替换为 `***REDACTED***`）。
- **单进程常驻资源占用**：稳态内存 `<= 350 MB`，空闲 CPU `< 2%`。

---

## 8. 单元测试与集成测试观点矩阵

| 用例ID | 分类 | 测试场景描述 | 预期结果 |
| :---: | :---: | :--- | :--- |
| `TC-F10-N01` | 正常系 | 使用 `SimulatedClock` 注入时间驱动跨日业务与预算重置测试 | 所有模块时间戳严格跟随模拟时钟，零泄露系统真实时间 |
| `TC-F10-N02` | 正常系 | 向 `EventBus` 并发发布 200 条事件，其中 1 个订阅者刻意 sleep 2s | 慢订阅者自身排队，另一个快订阅者（模拟持仓失效监控）在 `< 20 ms` 内全部消费完成 |
| `TC-F10-N03` | 正常系 | 触发 `SIGINT` 优雅停机流程 | 15 秒内完成在途任务收尾并成功执行 `wal_checkpoint(TRUNCATE)` |
| `TC-F10-A01` | 异常系 | `risk_guards.yaml` 中配置 `max_pa_attempts: 5` 或 `min_sl_atr > max_sl_atr` | 启动阶段 `F10-P01` 立即报错 `ERR-F10-001` 拒绝启动 |
| `TC-F10-A02` | 异常系 | 模拟某子服务连续抛出未捕获异常 4 次 | 前 3 次自动退避重启；第 4 次熔断置 `DEGRADED_STOPPED` 并发 `EV-014 (CRIT)`，其余服务不受影响 |
| `TC-F10-B01` | 边界值 | `TBL-14` 当日费用分别达到预算 `79.9%`、`80.0%`、`100.0%` | `79.9%` 静默放行；`80.0%` 放行并触发 1 次 `WARN`；`100.0%` 抛 `ERR-F10-005` 拦截外部 API 且保留 0-Token 服务正常 |
| `TC-F10-B02` | 边界值 | 日志消息中混入真实 `TG_BOT_TOKEN` 字符串 | 日志脱敏中间件自动替换为 `***REDACTED***`，磁盘文件零明文密钥 |
