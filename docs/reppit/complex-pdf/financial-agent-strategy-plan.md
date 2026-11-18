# 财务报告检索：Agent 检索策略验证计划

依据 `financial-recall-diagnosis.md`，采用“按公司×指标拆分 + 文档路径限定”的 Agent 检索策略。本轮不改生产代码、默认配置、分块或模型；只验证该策略在三道财务题上的端到端检索效果，并固化为可复用的查询模板。

## 目标

- 在不重建索引的前提下，使 `fin_a_005`、`fin_a_006`、`fin_a_018` 的每个事实锚点都能通过现有 `search`/`read_context` 能力在前 5 条内找到目标表块。
- 给出可直接写进 Agent 提示词的查询模板、过滤表达式和回退顺序。
- 记录查询次数、耗时与失败锚点，避免把“多查询并集”误当成单次排序质量。

## 非目标

- 不改 `src/`、`.env`、生产集合，不重建索引。
- 不评价最终答案正确率，只评价证据块是否可检索。
- 不覆盖保险、合同、法规类，也不推广到全部 100 题。

## 策略定义

对题干中的每个（公司，年份，指标）：

1. 查询模板按顺序尝试：
   - `generic`：`{year}年年度报告 主要会计数据 财务指标 {metric}`
   - `metric_only`：`{metric}`
   - `table`：`{year}年 {metric} 2024年 2023年 同比`
   - `company`：`{company} {year}年年度报告 主要会计数据 {metric}`
2. 每次查询限定报告范围：`filter=path^=annual_{company}_{year}_report`（REST）或 `path_prefix=annual_{company}_{year}_report`（服务层）。
3. 单次 `limit=5`；同一锚点按片段 ID 去重；不做跨查询分数比较，只检查前 5 条是否出现目标块。
4. 前 5 条未命中时，允许对已命中同页的片段调用 `read_context(before=1, after=1)` 扩读；扩读结果单独标记，不计入“首次查询命中”。

## 执行步骤

### 步骤 1：写评测脚本（不提交）

文件：`.cache/financial-agent-strategy-eval.py`（Git 忽略）

- 复用 `data/eval/complex-pdf-pilot-financial-reports-v2/vectors.db` 的只读副本 `data/eval/complex-pdf-financial-diagnose-work.db`。
- 三题、14 个锚点沿用现有映射；模拟 Agent：每个锚点按上述顺序查询，命中即停，记录使用的模板、排名、页、块 ID、耗时。
- 输出 `data/eval/complex-pdf-financial-agent-strategy.json`；不覆盖已有文件。
- 校验源库 SHA-256 前后一致。

验证：脚本退出码 0；输出每锚点的 `hit`、`variant`、`rank`、`query_count`。

### 步骤 2：运行并核对

```text
.\.venv\Scripts\python.exe -X utf8 .cache\financial-agent-strategy-eval.py
```

预期：

- 至少 13/14 个锚点首次查询进前 5（诊断实验中同条件为 13/14）。
- `midea_2025` 净利润 `14.03%` 允许失败，并在结果中标注该增长率的唯一原文页。
- 报告每题的查询次数与总耗时；查询次数增加必须如实记录，不能与单次查询等成本比较。

### 步骤 3：固化策略文档

文件：`docs/reppit/complex-pdf/financial-agent-strategy.md`

内容：

- 查询模板与尝试顺序、过滤表达式、`limit`、去重和扩读规则。
- 三题逐锚点结果表：是否命中、模板、排名、页。
- 失败锚点与原因；查询次数/耗时；与单次题干查询的对比。
- 适用边界：仅对本批财务报告验证；公司名不在块正文时优先用 generic + path 过滤；不要把该策略当作默认检索参数修改。

### 步骤 4：可选增量

若步骤 2 的结果与诊断不一致，先停下来复核索引版本和查询模板，不继续修改代码。

## 影响文件

- 新增：`.cache/financial-agent-strategy-eval.py`（忽略）
- 新增：`data/eval/complex-pdf-financial-agent-strategy.json`（忽略）
- 新增：`docs/reppit/complex-pdf/financial-agent-strategy.md`
- 不修改：`src/`、`.env`、现有集合与索引。

## 验收

- 脚本退出码 0，源库 SHA-256 不变。
- 14 个锚点的命中/未命中与查询模板逐条可复核。
- 文档中的命令、输出和失败项与实际运行一致。

## 执行状态（2026-11-14）

- 步骤 1–3 已完成，结果见 `financial-agent-strategy.md`。
- 实际为 16 条锚点记录（14 个不同事实，比亚迪营业收入/经营现金流各重复一次）：命中 15/16，`generic` 14 条，`company` 1 条；唯一失败为美的 2025 净利润 14.03%。
- 单次完整题干查询基线 0/16；分指标策略 22 次查询、约 812 ms（暖机后进程内）。
- 复现命令：`.\.venv\Scripts\python.exe -X utf8 .cache\financial-agent-strategy-eval.py`；输出 `data/eval/complex-pdf-financial-agent-strategy.json`。
- 源库 SHA-256 前后一致；未改动 `src/`、`.env`、集合或索引。
