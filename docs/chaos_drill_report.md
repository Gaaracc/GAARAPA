# 生产级故障混沌演练验收记录（V2.2.1 · W4-04）

| 审计项 | 内容 |
| :--- | :--- |
| **演练编号** | `W4-04` · Production Chaos Engineering Verification |
| **依据规格** | [02_EXECUTION_WORK_PLAN.md](./specs/02_EXECUTION_WORK_PLAN.md) (`SPEC-002` Phase 4)、`DD-F02` / `DD-F07` / `DD-F08` / `DD-F10` |
| **自动化验证套件** | [tests/integration/test_chaos_drills.py](../tests/integration/test_chaos_drills.py) & [tests/integration/test_e2e_pipeline.py](../tests/integration/test_e2e_pipeline.py) |
| **演练结论** | **GO（6 / 6 全部通过，零未捕获异常，零越权下单，零生产库污染）** |
| **验收日期** | 2026-11-26 |

---

## 1. 6 项混沌演练结果总览

| 演练编号 | 故障注入场景 | 规格预期行为 | 实测验证结果 | 状态 |
| :---: | :--- | :--- | :--- | :---: |
| **Drill 1** | 主源 Alpaca 抛出 HTTP 429 限流、备源 Polygon 抛出 HTTP 503 | `MarketDataRouter` 按 `Alpaca → Polygon → yfinance` 自动无缝降级，成功同步闭合 K 线入本地 Parquet，`data_health='HEALTHY'` | `Alpaca(1次失败) → Polygon(1次失败) → yfinance(1次成功)`，12 根 1D 闭合 K 线原子落盘，`data_health == "HEALTHY"` | **PASS** |
| **Drill 2** | 注入主源与次源收盘价 `0.5%` 偏差（超过 `0.3%` 双源质检红线） | 立即触发 `ERR-F02-007` 熔断，`data_health='STALE'`，阻断脏数据覆盖 Parquet，并发 `EV-014` 告警 | `res.error_code == "ERR-F02-007"`、`data_health == "STALE"`、本地 Parquet 未被污染、`EV-014 (WARN)` 准确发出 | **PASS** |
| **Drill 3** | 同时对 `P1 (AT_MOST_ONCE)` 与 `P2 RED (AT_LEAST_ONCE)` 注入 `ReadTimeout` | `P1` 置 `AMBIGUOUS_TIMEOUT` 永久停发防开仓刷屏；`P2` 自动 `retry_count=1` 退避重发，卡片标题前置 `（重发 #1）` | `P1` 保持 `AMBIGUOUS_TIMEOUT` 零重发；`P2` 在退避后成功送达，标题精确包含 `（重发 #1）` | **PASS** |
| **Drill 4** | 强杀已抢占 `P1` + `P2` 租约（`SENDING`）的发件箱消费者协程 | `ServiceSupervisor` 自动捕获崩溃发 `WARN-SERVICE-RESTART` 并自动重启；租约超 45s 后 `F10-P07` 回收器将 `P2` 放回 `PENDING (retry_count=1)`、`P1` 标 `AMBIGUOUS_TIMEOUT` | 消费者崩溃后 `restart_count=1` 自动恢复 `RUNNING`；租约回收器精确重排 `P2` 并终止 `P1` | **PASS** |
| **Drill 5** | 当日外部 LLM 费用触达 `100%`（`\$5.00 / \$5.00`） | `BudgetGuard` 抛出 `ERR-F10-005` + `EV-014 (CRIT)` 阻断新外部 API 调用；但 `antigravity_native` (`\$0`) 与 **0-Token `F08` 持仓失效监控** 100% 照常运转 | `google` 外部调用被 `BudgetExceededError` 拦截；`antigravity_native` 返回 `0.0`；`F08` 在强阴线破位时正常触发 `INV-LONG-001 RED` 预警并入队 `TBL-15` | **PASS** |
| **Drill 6** | 含在途事务的 8 大常驻协程运行时触发 `SIGINT` 停机信号 | 发布 `EV-015 (ShutdownRequestedEvent)`，4 阶段优雅停机在 `<= 15s` 内排空在途任务并使全部服务心跳转 `STOPPED` | 实测 `< 0.5s` 内排空在途任务（`inflight_finished=True`），全部 9 个受管服务转 `STOPPED`，零孤儿任务 | **PASS** |

---

## 2. 补充生产安全与隔离验证

1. **物理只读回放隔离（`TC-F09-A01` / `ERR-F09-004`）**：
   - `tools/replay_run.py` 静态拒绝 `pa_app` 可写连接串，实连本地 PostgreSQL 16 `pa_readonly` 角色（`default_transaction_read_only = on`）可执行历史 `TBL-08` 重放 Diff；任意 `INSERT/UPDATE/DELETE` 均由 PostgreSQL 内核物理拒绝并抛出 `ERR-F09-004`。
2. **Seam 5 禁单物理锁**：
   - `TradingBotApplication` 显式装配 `DisabledExecutionGateway`，任何越权下单/撤单调用均抛出 `NotImplementedError`。
3. **E2E 全链路与 `/mute` 红警穿透**：
   - `test_e2e_pipeline.py` 完整跑通 `电报快讯 (EV-001) → F01 RISK_ON → F04 知识路由 → F05 洁净室 + SHA256 冻结 → F06 融合 P1 → F07 推送 → 点击入场绑定 F08 → /mute 4h 期间破位触发 INV-LONG-001 RED 穿透推送并附 UI-IMG-05 → F09 轨道 A 反推 + 5 日 MFE/MAE 与 alert_saved_r 结算 + P3 周报`。

---

## 3. 出口门禁结论

Phase 4（`W4-01` ～ `W4-04`）全部功能验收、真实 PostgreSQL 16 ACID / 只读角色验证与 6 项生产混沌演练均已达标，系统具备进入 **Phase 5（5 个美股交易日影子试运行 Dry-Run）** 的全部工程条件。
