# 保险类 20 题检索评测计划

财务报告 20 题已完成（事实覆盖 50/50，标注页覆盖 37/50）。下一类建议做保险：16 份 PDF、20 题、已有 v3 视觉标注（80 个选项中 23 个 supported/contradicted）。本轮仍不改生产代码、默认配置或业务集合，只建独立离线索引并评测。

## 目标

- 回答“财务报告上的分指标 + 文档限定策略是否能迁移到保险条款类文档”。
- 用现有标注先做首轮评测，同时暴露标注缺口；不把未标注选项判错。
- 记录建库、查询、覆盖率和失败项，作为后续合同/法规类的模板。

## 非目标

- 不补齐全部 80 个保险选项的标注（首轮只测 23 个已标注项；缺标注单列）。
- 不评价最终答案正确率。
- 不改分块、模型或检索默认值。

## 方法与口径

1. **独立索引**：`data/eval/complex-pdf-pilot-insurance-v1/`，对 `data/complex_documents/insurance` 的 16 份 PDF 建库；BGE-small、默认 480/166 分块、OCR 开启、词法重排、关键词关闭。记录扫描/索引/失败/块数/耗时，源目录只读。
2. **题目与来源映射**：保险题 `doc_ids` 是 `1`–`16`，对应 `1.pdf`–`16.pdf`；用 `path_prefix` 限定到具体文件。产品名从题干/选项提取，和文件编号的对应关系记录在分解表中。
3. **四种输入**（同一索引、`limit=5`）：
   - `question`：完整题干；
   - `joined`：题干 + 全部选项；
   - `per_option`：每个选项单独查询，取前 5 条并存；
   - `per_fact`：把选项拆成（产品，条款/金额/条件）事实，每个事实加产品名和条款关键词查询，命中即停。
4. **命中判定**：只对 23 个 supported/contradicted 且有证据页的选项，检查结果是否落在该选项的证据页（来源文件 + 物理页）；多产品选项要求每个有标注的产品都命中。其余 57 个选项记为未测量。
5. 记录每题/每选项的查询次数、耗时、来源覆盖；与 `joined`、`per_option` 比较时注明候选预算不同，不等成本。

## 执行步骤

### 步骤 1：保险 pilot 索引

文件：`.cache/insurance-pilot-launch.py`（Git 忽略）

- 复用财务/研究 pilot 的离线启动方式，独立目录，不登记同步、不接生产集合。
- 输出 stats：scanned/indexed/failed/errors/chunks/elapsed；校验源 PDF 未被修改。

### 步骤 2：分解表

文件：`data/eval/complex-pdf-insurance-twenty-decomposition.json`（Git 忽略）

- 每题记录 `doc_ids`、产品→文件编号、选项→事实（产品，条款/指标，可选关键词）。
- 只使用题干与选项文本；不读取标注页码。
- 输出每题 facts/options 数量，人工抽查 3 题。

### 步骤 3：评测脚本

文件：`.cache/insurance-twenty-eval.py`（Git 忽略）

- 读取 v3 标注，只把 supported/contradicted 且有证据页的选项计入 measured。
- 运行四种输入；`per_fact` 使用 `path_prefix` 限定文件。
- 输出 `data/eval/complex-pdf-insurance-twenty-eval.json`（不覆盖已有文件）。

### 步骤 4：结果文档

文件：`docs/reppit/complex-pdf/insurance-eval.md`

- 建库统计、四种输入的标注页覆盖、查询次数/耗时、失败清单、未测量选项。
- 与财务报告结果对比时只谈差异线索，不外推。
- 明确：首轮 23 个已测量选项，样本小；补标注前不能给 20 题总体结论。

## 风险与停止条件

- 若建库失败或 OCR 不可用，先修环境再评测，不跳过失败文件当作成功。
- 若 `per_fact` 在保险类明显不适用（条款问题不是数值事实），停止强行套用，改为记录并讨论“条款级检索”方案，不据此改默认配置。
- 保险 PDF 是扫描件/无文本层的比例未知；建库后先看块数和 low_quality_files，再决定是否继续。

## 验收

- 索引成功、失败文件与 OCR 状态有记录；源 PDF 未修改。
- 23 个已测量选项逐项可复核；57 个未测量单独列出。
- 脚本退出码 0，结果可由命令复现。

## 执行状态（2026-11-14）

- 首轮、8 题标注及剩余清晰选项补齐已完成，结果见 `insurance-eval.md`。
- 建库：16/16、1,084 块、61.81 秒、0 失败、0 low_quality。
- v5 标注后 70/80 个可测量选项：完整题干 28/70，题干+选项 27/70，逐选项 50/70，逐事实 69/70；查询数 20/20/102/116，耗时约 409/582/2694/2307 ms。
- 未测量的 10 个选项：`ins_a_003` 4 个（A/B/C 重复 + 补偿口径）、`ins_a_017 B/C`（条件未给全）、`ins_a_020` 4 个（家财险不列水管爆裂）。
- `ins_a_012 C` 是唯一逐事实未命中：否定性证据的页级口径问题。
- 复现：`.cache\insurance-launch.py`、`.cache\insurance-labels-v5-build.py`、`.cache\insurance-decomposition-v3-update.py`、`.cache\insurance-twenty-eval.py`；pilot 库 SHA-256 前后一致。
- 未改动 `src/`、`.env`、生产集合或原索引。
