# 财务报告未命中：检索瓶颈诊断

## 范围与方法

沿用 `financial-miss-research.md` 选出的 `fin_a_005`、`fin_a_006`、`fin_a_018` 及对应标注页，在只读副本上做受控实验，不修改生产集合、不重建索引、不改代码。源库为 `data/eval/complex-pdf-pilot-financial-reports-v2/vectors.db`（20 份财务报告，9,807 块）；模型为 BGE-small-zh-v1.5，词法重排，关键词检索关闭，与默认检索配置一致。实验前后源库 SHA-256 一致。

为缩小干扰，部分实验只取四份相关报告（比亚迪 2024、美的 2024、美的 2025、宁德时代 2025，共 3,658 块）。不同实验的排名分母不同，结论按同一实验内部比较，不跨表直接换算。

## 观察

1. **默认候选预算下，目标块基本进不了前 20。** 三题的题干查询在 3,658 块子集中，目标块（同一事实可能落在多个重叠块，取最好排名）的中位数为第 293 名；16 个事实锚点中只有 1 个进入前 20。`fin_a_005`、`fin_a_006` 在 20 条稠密候选内没有任何锚点，词法重排无法补救。
2. **单纯加大候选预算也不够。** 把候选扩到 2,000 条再重排，`fin_a_005` 的最好锚点仍排在第 91（dense）或第 64（keyword）名；`fin_a_006` 可到第 8–9 名；`fin_a_018` 可到第 1–2 名。即预算不足能解释部分题，但解释不了 `fin_a_005`。
3. **目标表块经常缺少公司名和年份。** 每页按 480/166 字符切块，页眉只落在该页第一块。财务数据表若从该页第二、三块开始，块内只有指标和数字，没有“比亚迪/美的/宁德时代”和年份。例如：
   - `annual_midea_2024_report_part1.pdf` 第 9 页第 19 块（主要会计数据表）不含公司名；
   - `annual_midea_2025_report_part1.pdf` 第 9 页第 17 块不含公司名；
   - `annual_byd_2024_report_part1.pdf` 第 10 页第 25 块同样以“事务所”开头，表前无公司名；
   - 相反，`annual_catl_2025_report_part1.pdf` 第 11 页第 25 块和比亚迪第 11 页第 26 块以页眉开头，含公司名，公司限定查询的排名明显更好（分别第 8 和第 21）。
4. **查询里带公司名反而经常伤召回。** 对同一个事实，去掉公司名、只保留年份+指标+“主要会计数据/财务指标”的 `generic` 查询，在多个锚点上显著优于带公司名的查询（四文档子集排名）：
   - 美的 2024 “归属于上市公司股东的净利润 14.29%”：1,437 → 13；
   - 美的 2024 “研发投入占营业收入比例 3.99%”：197 → 13；
   - 美的 2025 “净利润 14.03%”：2,351 → 49；
   - 美的 2024 “经营活动产生的现金流量净额 60,511,572”：102 → 3。
   这与“目标块不含公司名”一致，但只证明相关性，不能单独证明因果。
5. **分指标查询 + 文档路径过滤能恢复绝大多数锚点。** 使用现有 `search(path_prefix=...)`，对每个（公司，指标）单独发一条查询，14 个锚点中 13 个能在前 5 条命中至少一个目标块；其中 `generic` 变体命中 12/14，`metric_only` 和 `table` 各 8/14，带公司名的 `company` 只有 3/14。唯一四变体全未命中的是美的 2025 “净利润 14.03%”，该增长率的原文只出现在第 9 页主表。
6. **关键词召回是部分题的有效补充。** 开启 FTS5 后，`fin_a_006` 的题干查询在 200 条池内最好锚点可到第 6（keyword），融合后第 8；`fin_a_018` 主干稠密已能进前 5；但 `fin_a_005` 仍只能到第 64。关键词不是通用解法。
7. **给每个块加公司/年份前缀有改善但不彻底。** 用内存重嵌（不写库）对比 `《公司+年份+年度报告》第N页。` 前缀：公司限定查询的目标块中位排名在比亚迪、美的 2024、美的 2025 上分别从 79→30.5、547→235.5、89.5→30；部分锚点从上百名升到前 3。但题干多公司/多指标查询的中位排名只从 293 降到 275.5，hit@20 从 1/16 升到 3/16，且个别锚点变差。前缀不是单一充分修复。

## 数据流与判断

- PDF 文本由 `src/knowmcp/parsers/document.py` 逐页提取；分块在页内按字符窗口切分，页眉与表格正文可能落在不同块。
- 默认 `search` 先取 `limit × candidate_multiplier`（5×4=20）条稠密候选，再做词法重排（`src/knowmcp/services/retrieval.py:148`）。目标块不在前 20 时，重排没有机会。
- 目标事实确实已入库：此前 `financial-page-audit.py` 显示 29/29 标注页都有块入库；本次也逐一在索引中找到了锚点数字。
- 支持“实体/年份上下文丢失 + 题干多实体多指标”是主要瓶颈的证据较充分；**表格线性化（行列语义丢失）尚未做受控实验**，不能据此判定它是独立根因。模型能力也不是本次可排除的因素：本机只有 BGE-small，未在同一批块上对比其他模型。

## 局限

- 仅 3 题、14 个锚点，且题目与标注用于开发分析，不是独立留出集；不能外推到其余 17 道财务题或保险/合同/法规类。
- 排名实验使用四文档子集，分母小于生产库；`min(rank)` 允许同一事实的任一副本命中，不等价于标注页命中。
- 查询变体由人工选择，`generic` 不含公司名是诊断手段，不代表最终 agent 应固定这样提问。
- 未测跨题共享索引的生产配置变化，未改默认参数，未验证回答正确率。

## 验证记录

```text
.\.venv\Scripts\python.exe -X utf8 .cache\financial-recall-diagnose.py
exit_code=0; chunks=9807; source sha256 unchanged

.\.venv\Scripts\python.exe -X utf8 .cache\financial-context-prefix-probe.py
exit_code=0; chunks=3658; embed_seconds=183.01

.\.venv\Scripts\python.exe -X utf8 .cache\financial-rerank-budget-probe.py
exit_code=0; chunks=3658
fin_a_005 pool20 dense=None rrf=None | pool2000 dense_rr=91 keyword_rr=64 rrf_rr=122
fin_a_006 pool20 dense=None rrf=14 | pool2000 dense_rr=30 keyword_rr=8 rrf_rr=9
fin_a_018 pool20 dense=5 rrf=5 | pool2000 dense_rr=1 keyword_rr=10 rrf_rr=2

.\.venv\Scripts\python.exe -X utf8 .cache\financial-query-variant-probe.py
exit_code=0; chunks=3658; 14 anchors x 6 variants

.\.venv\Scripts\python.exe -X utf8 .cache\financial-filter-query-probe.py
exit_code=0; hit_anchors baseline=0 round_robin=2 union=2 / 16

.\.venv\Scripts\python.exe -X utf8 .cache\financial-per-metric-probe.py
exit_code=0; per-metric + path filter: 13/14 anchors any hit;
generic 12/14, metric_only 8/14, table 8/14, company 3/14;
all-miss: midea_2025 净利润 14.03%
```

结果明细（含逐条片段和排名）保存在 Git 忽略的 `data/eval/complex-pdf-financial-*.json`；源 PDF、原索引与生产集合未修改。

## 可选的后续方向

1. **不改代码：Agent 检索策略**——按“公司 × 指标”拆分问题，用 `filter`/`path_prefix` 限定报告，优先短指标查询；必要时 `read_context` 扩读同页。已在 `financial-agent-strategy.md` 中完成三题验证：16 条锚点记录命中 15 条，唯一失败为美的 2025 净利润 14.03%。
2. **改索引：表感知分块/序列化**——每块保留公司、年份、报告名、页码和表头；表格按行组切分而不是纯字符窗口。针对根因，但需重建集合并重新验证全部 100 题。
3. **改检索：关键词+RRF 与候选预算**——开启 FTS5、调大候选倍数、调整重排权重。改动小，能改善 `fin_a_006` 类问题，但 `fin_a_005` 仍不足。
4. **换模型：Qwen3-Embedding**——需先获取 GGUF 模型并重建索引；历史报告显示真实语料 top-1 更高，但本批表格数据未验证。
