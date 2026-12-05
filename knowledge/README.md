# `knowledge/` — 无损高颗粒度 Price Action 知识数据仓（与 `.agents/skills/` 严格解耦）

> **架构分离原则**：
> - **`.agents/skills/`**：只存放**纯规则、流程与操作规程（SOP Skills）**，绝不混入具体交易知识点；
> - **`knowledge/`（本目录）**：专门存放从用户本地 228 页《[Price Action 笔记.pdf](file:///E:/WORK/PriceAction/Price%20Action%20笔记.pdf)》逐页无损沉淀出来的**高颗粒度交易知识数据资产**，供看图时由 `pa-knowledge-router` 按需精准调用。

## 目录规划

- `knowledge/core_constitution.md` — 极简常驻宪法（每次看图必载的全局纪律与概率速查）
- `knowledge/manifest.yaml` — 全量原子卡片与视觉案例的 0-Token 路由元数据索引
- `knowledge/cards/` — **60–80 张零降损原子知识卡片**（严格按 `pa-note-distiller` 规程逐批拆分：`CARD-<章号>-<序号>_<短名>.md`）
- `knowledge/cases/` — **原书精选高清视觉案例库**（从 PDF 提取的实盘正反对照图 PNG + 同名逐 K 标注 `.md`）
- `knowledge/code_compilation_backlog.md` — 可编译为 Python 确定性代码（Layer-1 几何特征 / Layer-3 硬校验 / 持仓失效监控）的量化细则清单

## 当前状态
- 目录架构已就绪，严格遵循 `pa-note-distiller` **「一次只精研 1 个章节、逐章交付抽检」** 规程，从 **第 1 章（`08A–08D`，p.3–8）** 启动逐页无损精研建卡。
