# 财务报告 20 题固定评测计划

在 `financial-agent-strategy.md` 的三题验证基础上，把“按公司 × 指标拆分 + 文档路径限定”扩展到财务报告全部 20 题。本轮仍不改生产代码、默认配置、索引或集合。

## 目标

- 给出 20 题逐题、逐选项的可复核检索结果：哪些选项的证据页能被策略找到，哪些不能。
- 区分“策略失败”和“标注缺失/无法测量”，避免把未标注选项算成错误。
- 记录查询次数与耗时，和单次完整题干查询做等题对比（不等成本要注明）。

## 评测口径

1. **查询分解只用题干和选项的信息**，不读取视觉标注的页码来反推查询；分解表单独保存，供人工复核。
2. **逐选项评测**：每个选项拆成一个或多个（公司，年份，指标）事实；按 `generic → metric_only → table → company` 顺序查询，命中即停；每次用 `path_prefix=annual_{company}_{year}_report`，`limit=5`。
3. **命中判定**：只对已有视觉标注的选项，检查检索结果是否落在该选项标注的任意证据页（来源 PDF + 物理页）上；标注为“证据不足”的选项记为未测量，不判错。没有标注页的选项同样记为未测量。
4. **题目级覆盖**：
   - `measured`：至少一个选项可测量；
   - `option_coverage`：可测量选项中的命中比例；
   - `source_coverage`：题目要求的每个 `doc_id` 是否至少有一条结果来自该报告；
   - `query_count` / `elapsed_ms`。
5. **基线对照**：每题用完整题干查询一次（`limit=5`，不加路径过滤），用同一证据页判定；与分指标策略逐题对比。
6. 不评价最终答案正确率；证据页命中不等于选项判断正确，等价证据在其他页出现时单独注明。

## 已知限制

- 视觉标注未经独立复核；`fin_a_003/016/017/019` 目前没有任何证据页标注，只能给 `source_coverage`，不能给选项命中率。
- 选项证据页可能不是唯一证据；命中标注页之外的有效证据不算命中。
- 20 题全部来自开发分析，不是独立留出集；结论不能直接外推到其他类别。
- 查询分解由人工完成，仍需复核；它不是“系统自动理解问题”的证明。

## 执行步骤

### 步骤 1：建立分解表（人工复核点）

文件：`data/eval/complex-pdf-financial-twenty-decomposition.json`（Git 忽略）

- 每题记录 `qid`、`docs`（公司/年份/路径前缀）、`facts`、`options` 到事实的映射。
- 只使用题干和选项文本；每条查询标注所用指标名称。
- 同时从视觉标注中单独生成评测用的 `evidence_pages`，与分解表分开存放，避免查询构建阶段读取标注。

验证：脚本输出 20 题的 facts/options 数量表，人工抽查 3 题。

### 步骤 2：实现评测脚本

文件：`.cache/financial-twenty-strategy-eval.py`（Git 忽略）

- 复用财务报告 pilot 索引的只读副本，BGE-small、词法重排、关键词关闭，与默认一致。
- 输出 `data/eval/complex-pdf-financial-twenty-strategy.json`；不覆盖已有文件。
- 校验源库 SHA-256 前后一致。

### 步骤 3：运行与分类

- 运行脚本，输出逐题/逐选项结果。
- 把未命中分为：候选未召回、命中页但片段不含事实、标注缺失、证据在其他页。
- 对 `fin_a_005/006/018` 与已有三题结果核对，确保口径一致。

### 步骤 4：写结果文档

文件：`docs/reppit/complex-pdf/financial-twenty-eval.md`

- 协议、20 题汇总表、可测量选项覆盖率、失败清单、查询次数/耗时、基线与策略对比。
- 明确未测量题目和不能得出的结论。

## 影响文件

- 新增（忽略）：`data/eval/complex-pdf-financial-twenty-decomposition.json`、`data/eval/complex-pdf-financial-twenty-strategy.json`
- 新增（忽略）：`.cache/financial-twenty-strategy-eval.py`
- 新增：`docs/reppit/complex-pdf/financial-twenty-eval.md`
- 不修改：`src/`、`.env`、现有索引与生产集合。

## 验收

- 20 题全部有分解记录；每题能区分可测量与不可测量选项。
- 脚本退出码 0，源库 SHA-256 不变；结果可由命令复现。
- 报告中每个数字都能在输出 JSON 或标注文件中找到对应记录。

## 执行状态（2026-11-14）

- 步骤 1–4 及后续 6 题标注补齐已完成，结果见 `financial-twenty-eval.md`。
- v2 标注补齐 `fin_a_003/010/013/016/017/019`；20 题共 50 个可测量选项。
- 标注页覆盖 37/50（74.0%），完整题干基线 4/50（8.0%）；13 个标注页未命中选项均在等价页找到同一关键数字，事实覆盖 50/50；基线事实覆盖 7/50。
- 225 次逻辑查询（191 次唯一），约 9.35 秒；基线 20 次查询约 0.60 秒，不等成本。
- 分解表经过两次事后修订：`fin_a_003` 增加 2024 年事实；`fin_a_013` 改用“利润分配 每10股派息数 现金分红”措辞。已在结果文档中披露。
- 复现：`.cache\financial-labels-v2-build.py`、`.cache\financial-twenty-strategy-eval.py`、`.cache\financial-twenty-equivalence-check.py`；源库 SHA-256 前后一致。
- 未改动 `src/`、`.env`、集合或索引。
