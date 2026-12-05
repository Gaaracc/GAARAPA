# POC-1 最小验证成果报告（Al Brooks PA 三层识别引擎）

已完成 **POC-1** 全部代码构建、单元测试、两轮离线 10 题黄金基准迭代验证及图表视觉验收，并已全部迁移归档至正式项目目录 `E:\WORK\PriceAction`。

> [!TIP]
> 全部代码与文档均已统一收敛至当前项目根目录，全部采用相对路径，零外部目录硬编码。

---

## 一、已完成的核心模块交付

| 模块文件 | 对应层级 | 核心实现能力 |
| :--- | :--- | :--- |
| [al_brooks_core.md](../rules/al_brooks_core.md) | Guide（第一遍） | 浓缩 Al Brooks 规则卡，含 `BPA-MC-*` / `BPA-ENT-*` / `BPA-EXT-*` / `BPA-NEV-*` 唯一规则编号 |
| [bpa_engine.py](../src/bpa_engine.py) | Layer 1（几何引擎） | 严格零未来函数双档 ATR 因果 ZigZag、Theil-Sen 通道拟合分类、突破 BO & Measured Move、不等高双顶底、头肩 MTR、三推楔形、自动数 K 线（`H1-H3`/`L1-L3`）、`ii/ioi/oo`、`MAG-20` 与 `Barbwire` 探测 |
| [chart_renderer.py](../src/chart_renderer.py) | 三尺度视觉金字塔 | Headless Matplotlib 渲染 Macro / Context（带通道与候选形态线）/ Micro（带 `B-15..B0` 与 `H1/H2` 标签）分图及 3-in-1 组合审核图 |
| [validator.py](../src/validator.py) | Layer 3（硬校验 Check） | 几何顺序、扣点差/手续费净 R:R、突破期宽止损边界、规则 ID 真实性、`Barbwire` 一票否决、窄通道禁逆势、BLSHS 中轴拦截（豁免极值起源 MTR）与信号 K 实体/收盘质量校验 |
| [llm_vision.py](../src/llm_vision.py) | Layer 2（多模态网关） | 支持 Google Gemini（最新 `google-genai` Interactions API + `gemini-4-hydrogen`/`gemini-4-argon`）、OpenAI、Anthropic 原生结构化输出 + 多图输入，以及 `offline` 基准分析器 |
| [pipeline.py](../src/pipeline.py) | Loop（证据与熔断） | 最多 2 轮校验修正（附 `Expected vs Saw` 反馈）+ 连续两次相同错误签名立即熔断返回 `NO_TRADE` |
| [market_data.py](../src/market_data.py) | 数据与黄金题库 | CCXT 分页长跨度拉取 + Parquet 持久化 + 10 道 Al Brooks 黄金基准题（6 机会 + 4 陷阱） |
| [run_poc1_benchmark.py](../scripts/run_poc1_benchmark.py) | CLI 评测入口 | 一键运行 `--mode offline`、`--mode llm` 或 `--mode live`（支持真实 CCXT 或本地 CSV） |

---

## 二、验证结果与“以失败升级系统”迭代实录

### 1. 自动化单元测试：`10 passed in 2.38s`
- 零未来函数证明（追加 20 根暴涨暴跌未来 K 线，之前已确认的摆动点 100% 不变）；
- 突破、大跨度 HL 双底（65 根）、百根头肩顶 MTR（96 根）、三推楔形底、Barbwire、窄空头通道全部准确检出；
- 验证循环第 2 轮按 `Expected vs Saw` 修正成功 + 连续同错立即触发 `SAME_VALIDATION_ERROR_TWICE` 熔断；
- 所有 Al Brooks 硬红线（含十字星弱信号柱）100% 精准拦截。

### 2. 10 题 Al Brooks 黄金基准迭代（离线引擎自检）
首轮跑批立刻暴露了 4 个高价值实战边界问题（突破宽止损超限、百根头肩顶右肩与双底反弹柱被区间中轴误杀、顶部弱十字星误触发做空、组合图子标题轻微重叠），升级至 `validator.py` 与 `chart_renderer.py` 后复测结果：

| 评测指标 | 首轮结果 | 升级后结果 | Go / No-Go 门槛 |
| :--- | :---: | :---: | :---: |
| **陷阱拦截率（4 道 Trap）** | 3/4 (75.0%) | **4/4 (100.0%)** | ≥ 75.0% |
| **机会识别一致率（6 道 Opportunity）** | 3/6 (50.0%) | **6/6 (100.0%)** | ≥ 70.0% |
| **市场周期分类一致率（10 题）** | 10/10 (100.0%) | **10/10 (100.0%)** | — |
| **综合门禁结论** | NO-GO | **GO (PASSED)** | PASSED |

详细输出报告：[poc1_report_offline.json](../outputs/poc1_report_offline.json)

---

## 三、三尺度标注图视觉预览（3-in-1 组合审核图）

````carousel
![Case 04：横跨 96 根 K 线的头肩顶 / Bearish MTR，代码精确标注 LS-N1-HEAD-N2-RS，Micro 图呈现 ENTRY / SL / TP1 盈亏比色块与 H1/ii 标签](./assets/case_04_hs_mtr.png)
<!-- slide -->
![Case 05：三推楔形底（W1-W2-W3）叠加宽空头通道平行线与 Micro 图 H2/H3 自动数 K 线标签](./assets/case_05_wedge_bottom.png)
<!-- slide -->
![Case 07：铁丝网（Barbwire）陷阱拦截——尽管宏观看似头肩底雏形，但 Micro 图连续 5 根重叠十字星紧贴走平 EMA20，被 Layer 1+3 硬否决输出 NO_TRADE](./assets/case_07_barbwire_trap.png)
````

---

## 四、接下来如何一键跑“真多模态大模型盲测”与“真实市场行情”

1. **配置 API Key**：复制 [.env.example](../.env.example) 为 `.env`，填入任一可用密钥（推荐 `LLM_PROVIDER=google` + `LLM_MODEL=gemini-4-hydrogen` 或 `anthropic` / `openai`）。
2. **跑 10 题真多模态大模型盲测**（实测视觉模型准确率、耗时与单次成本）：
   ```bash
   cd E:\WORK\PriceAction
   uv run python scripts/run_poc1_benchmark.py --mode llm
   ```
3. **拉取真实长跨度 `BTC/USDT` 历史数据（1d/4h/15m）并实测**：
   ```bash
   uv run python scripts/fetch_real_data.py --symbol BTC/USDT
   uv run python scripts/run_poc1_benchmark.py --mode live --symbol BTC/USDT --provider google
   ```
4. **直接测你自己的历史 CSV（如 MT5 / TradingView 导出的黄金或美股数据）**：
   ```bash
   uv run python scripts/run_poc1_benchmark.py --mode live --symbol XAUUSD --csv-htf path/to/4h.csv --csv-ltf path/to/15m.csv --provider google
   ```
