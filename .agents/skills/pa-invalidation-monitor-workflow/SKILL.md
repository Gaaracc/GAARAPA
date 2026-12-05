---
name: pa-invalidation-monitor-workflow
description: >-
  Operational workflow for continuously tracking structural invalidation after the user confirms entry ([✅ 我已入场]) on a US equity position.
  Strictly limited to detecting and alerting Al Brooks structural breakdown, tiered alerting (Yellow/Orange/Red), and post-trade MFE/MAE learning loop attribution—never placing auto SL/TP orders or overriding user exit autonomy.
---

# 入场后结构失效持续追踪与预警规程（`pa-invalidation-monitor-workflow`）

本 Skill 专职规定**用户在 Telegram 点击 `[✅ 我已入场]` 确认持仓后，系统如何持续跟踪原开仓结构是否已经失效、如何分级推送预警、以及如何完成复盘归因闭环**。  
**铁律：所有具体结构失效判据均动态读取自 `knowledge/cards/`（`role: INVALIDATION`）；本 Skill 仅定义监控边界、触发流程、三级预警格式与复盘闭环规则。**

---

## 一、职责边界硬规矩（绝对不越界）

1. **只盯“结构有没有坏”，不替用户管止盈止损**：
   - 严禁自动执行实盘平仓、移损或分批止盈；
   - 严禁强行套用机械的“浮盈 1R 必须移保本”或“固定时间止损”替用户做离场决定；
   - 系统的唯一使命：用确定性指标 + 原笔记结构失效卡片持续审计当前图表，一旦开仓时的核心结构假设被市场证伪，第一时间把客观证据推送给用户自行决断。
2. **明确生命周期**：
   - **启动**：用户点击开仓卡片上的 `[✅ 我已入场]`（支持用户回复自定义实际成交价与备注）；
   - **终止**：用户点击 `[🏁 我已平仓]`，或连续触发红警并经用户确认归档。

---

## 二、持续监控与定向知识调用流程

### Step 1 · 绑定持仓结构档案（Position State Record）
记录以下最小必要元数据至本地 SQLite：
- `symbol`、`direction`（LONG / SHORT）、`entry_timeframe`（`1D` 或 `1H`）；
- `entry_ref_price`、**`initial_invalidation_level`**、动态更新的 **`current_major_swing_level`**；
- `origin_card_ids`（开仓时引用的原子卡片 ID）与 `origin_setup_type`。

### Step 2 · 双通道定时与事件触发
- **周期收盘触发**：每根 `1H` K 线闭合（盘中）与每根 `1D` K 线闭合（盘后），执行 0-Token 结构扫描；
- **突发事件穿透触发**：当宏观状态板收到针对该股/美股大盘的 `4–5 级反向重磅催化`，或该股距财报日进入临近警戒阈值时，立即触发非周期紧急重评。

### Step 3 · 定向调用 `pa-knowledge-router`（`POST_ENTRY_WATCH` 模式）
1. 仅在 0-Token 扫描检出结构异动（接近/跌破关键位、出现连续反向强实体、破趋势线、高潮竭尽、多次测试止损位或突发事件）时，才激活高阶看图复核；正常顺势推进保持静默、不骚扰用户。
2. 调用 `pa-knowledge-router`（`POST_ENTRY_WATCH` 模式），按 `direction` + `origin_card_ids` 定向装包 `role == INVALIDATION` 的原子卡片（含「首次洗盘回测 vs 真正结构破坏」的甄别卡片）。

### Step 4 · 分级预警推送规范（黄 / 橙 / 红三级）
经核验确认触发后，按严重程度向用户推送结构化预警卡片（必附最新 `1D / 1H` 标注图）：
- **🟡 黄警（动能退化提醒）**：原趋势动能显著衰减或进入平衡观望态，结构尚未硬破，提示提高警惕；
- **🟠 橙警（结构转弱 / 高潮衰竭警示）**：出现明确转弱信号或末期高潮衰竭证据，提示原顺势剧本承压；
- **🔴 红警（硬结构失效 / 重大事件冲击）**：原开仓结构假设已被市场明确证伪，或突发重大反向宏观/财报逼近，最高优先级立即推送。

每条预警必须包含：
1. 预警级别与触发时间周期；
2. 客观图表证据（具体 K 线收盘、突破/跌破价位）；
3. **显式溯源**：引用的失效卡片 `card_id` 与原笔记页码 `[p.XX]`；
4. 交互按钮：`[🏁 我已平仓]` `[👀 继续持有观察]` `[❌ 误报标注]`。

---

## 三、轻量化 MFE / MAE 复盘与知识库进化闭环

1. **自动追踪 MFE / MAE**：对每一条发出的开仓建议（含宏观 `VETO` 影子单与用户已入场单），自动统计建议发出后 **5 / 10 / 20 个交易日**的最大有利波动（MFE）与最大不利波动（MAE），不绑定固定 TP/SL。
2. **失效归因反哺**：当用户标注 `[❌ 误判/误报]` 或出现大幅 MAE 而系统未提前预警时，按以下 4 层归因落盘：
   - Layer 1 几何计算漏检 → 升级 `src/bpa_engine.py`；
   - 知识路由漏召回 → 补强 `knowledge/manifest.yaml` 触发标签或 `pair_with_traps`；
   - 原子卡片漏写边界例外 → 按 `pa-note-distiller` 修订对应 `knowledge/cards/CARD-*.md`；
   - Layer 3 红线缺失 → 升级 `src/validator.py` 与单元测试。
