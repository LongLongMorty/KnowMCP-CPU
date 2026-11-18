# 查询预算消融 + Reader 判定计划

状态：**已确认，待执行**。本阶段不修改 `regression-v1` 的 labels/questions；实现从 Phase 1 开始。

已确认的环境：开发环境接 DeepSeek 官方 API（`deepseek-v4.1-flash`），客户环境完整部署同版本满血模型。API 作为开发主环境，本地满血版作为最终验收环境。

## 1. 目标

1. 量化“每多一次检索”对证据覆盖和答案判定的边际收益。
2. 找出预算-效果的 Pareto 点，给出可执行的 agent 查询预算。
3. 用 reader 把逐选项证据转成 `supported / contradicted / insufficient`，再生成最终答案。
4. 保持可复现：查询、证据包、reader 输入输出全部落盘。

## 2. 现状与约束

- 95 道有已测量选项的题；309 个可测量选项；全部 `split=A`，**没有独立测试集**。
- 仓库没有内置答案 LLM；reader 通过 OpenAI-compatible 接口外接。开发接官方 API，客户接本地满血 DeepSeek V4.1 Flash。
- 现有 agent 基线：推荐策略 642 次查询（按模式相加），选项覆盖 232/309，全选项题数 48/95；单次调用 77/309、11/95。
- 已知噪声：合同 OCR-only 封面、法规代理案例/未测量选项、保险题设重复。
- 冻结集不可变；预算消融只读 `data/eval/regression-v1/`。

## 3. 变量设计

### 3.1 查询预算

按“每题最多查询次数”分档：

| 档位 | 上限/题 | 预期策略 |
| --- | ---: | --- |
| B1 | 1 | 单次 `question+options` |
| B2 | 4 | 一次/选项 |
| B3 | 8 | 选项 + 文档限定 |
| B4 | 16 | 选项 + 事实/文档 |
| B5 | 32 | 全量并集/重试 |

计数口径：

- **逻辑查询数**：agent 发出的查询请求数。
- **实际检索数**：缓存未命中的检索次数；同时报告延迟。
- 查询顺序固定：选项 A→D；每项 `global → docs → facts`；到上限即停。缓存命中不增加实际检索数。

### 3.2 策略

| 策略 | 查询内容 |
| --- | --- |
| P0 `single` | 题干 + 全部选项 |
| P1 `option` | 题干 + 单选项，全局 |
| P2 `option_docs` | 题干 + 选项，按 `doc_ids` path prefix |
| P3 `option_facts` | 分解 facts 的 clause/metric，按实体 prefix；无 facts 回退 P2 |
| P4 `adaptive` | 按选项证据缺口升级：P1→P2→P3，证据够了就停 |

约束：查询**所有选项**，不只查询已测量选项；不能把 labels 当作查询提示。

### 3.3 K 与 Reader

- 主实验 K=5；敏感性 K=3、10（只跑表现最好的两个策略）。
- Reader 方案：
  - **R0 确定性**：BGE 相似度 + 数字一致性 + 否定词惩罚；输出二分类“有支持/无支持”。无需模型服务，作为跨环境不变量。
  - **R1 DeepSeek V4.1 Flash**：开发期用官方 API，客户环境用同版本本地满血模型；OpenAI-compatible 接口，输出三分类 JSON。**主结果**。
  - **R2 NLI 模型**：可选，仅在需要独立第二判据时使用；不作为主路径。

## 4. 评测设计

### 4.1 数据与切分

当前 95 题全部是 A 组，不能直接当独立测试集。开工前冻结一份分层切分：

- 按 `类别 × answer_format` 分层，60% dev / 40% test，固定 seed `20261114`。
- dev 只用于 reader prompt/阈值调整；test 只在 reader 冻结后跑一次。
- 另用 5-fold CV 检查 R0 阈值稳定性。
- 切分文件：`data/eval/complex-pdf-reader-split.json`，记录 SHA-256；运行后不得再改。

### 4.2 答案键

只对“所有选项都已测量”的题构造答案键：

- `multi`：答案 = 所有 `supported` 选项集合。
- `mcq`：恰好 1 个 supported、其余 contradicted → 答案 = 该选项；恰好 1 个 contradicted、其余 supported → 答案 = 该选项（否定题）。
- `tf`：`A=正确` / `B=错误`，答案 = supported 选项。
- 含 `insufficient`、缺证据或多个 supported 的题：**不算答案级**，只进入选项级统计。

### 4.3 指标

检索：

- 选项证据覆盖 / 全选项覆盖。
- 每增加 1 次查询的边际覆盖增益。
- 实际查询数、逻辑查询数、P50/P95 延迟。

Reader：

- 选项级：三分类 accuracy / macro-F1；R0 用二分类 supported-F1。
- 答案级：exact match；multi 用集合完全匹配；另报 micro/macro。
- 弃权率；在“已作答”子集上的覆盖率调整准确率。
- 引用有效率：抽样检查 citation 是否真的包含支持/反驳句。
- 泄漏检查：prompt 不含 labels/evidence page；reader 不得引用未提供证据。

统计：

- 题目级 bootstrap 95% CI（1000 次）。
- 预算/策略配对 bootstrap 差值 CI；样本小，不做强显著性结论。
- 按类别、answer_format 分层报告。

### 4.4 双环境一致性（parity）

同一 prompt、同一证据包，在官方 API 与本地满血 DeepSeek 上各跑一次：

- 校准集：40 题分层抽样，固定 seed，独立于 dev/test 调优。
- 比较：JSON 合法率、选项判定一致率、答案 exact match 差值、弃权率、P95 延迟。
- 门槛：JSON ≥99%、判定一致率 ≥90%、答案差值 ≤3pp、引用有效率 ≥90%。
- 记录：API 模型版本/日期、本地模型 hash/精度、推理框架、上下文长度、temperature/seed。
- 报告口径：`dev-api` 为开发主结果；`local-deepseek-v4.1-flash` 为验收结果；差异在门槛内写“经本地满血版验证，差异 X pp”，不写“完全一致”。

## 5. 执行阶段

### Phase 0：确认 Reader 与切分（已完成）

- 已确认 R1：官方 API `deepseek-v4.1-flash`；本地满血版同版本。
- 已冻结 60/40 dev/test 切分、40 题 parity 集、I/O schema。
- 实际切分：total 95，dev 57，test 38，parity 40，dev_tune 17。
- parity 是 dev 子集，与 test 无交集；dev_tune 只用于 prompt 迭代。
- 产物：`complex-pdf-reader-split.json`、`complex-pdf-parity-set.json`、`reader-split-manifest.json`、`reader-io-schema.md`。
- 注意：dev_tune 只有 17 题，prompt 迭代次数要克制；R0 阈值调参可用完整 dev 57 题（含 parity）。
- 待确认：API/本地端点可用性、本地模型 hash/精度/框架/上下文长度。

### Phase 0.5：数据清理与盲测锁定（已完成）

- 新建 `regression-v2`，不修改 v1。
- `ins_a_003` 因 A/B/C 重复、D 与题设矛盾而排除；有效选项 356，可测量仍 309。
- 合同 3 个 OCR-only 封面页加 `ocr_only_cover` 标记：`fc_a_004 B`、`fc_a_008 D`、`fc_a_015 A`。
- 法规代理案例加标记：`reg_a_016 C/D`（csrc_0271，proxy）；`reg_a_019 B/D`（csrc_0377，verified）。
- parity 40 锁定为 `locked_regression_not_pristine_blind`；已观察过 v2/v3，不再称“干净盲测”。
- 数据集台账已对齐：100 题 = 95 可测 + 4 零可测 + 1 排除；95 可测 = 73 可答 + 20 部分 + 2 歧义；选项 360 = 356 有效 + 4 排除，309 可测 + 47 未测。
- 产出：`data-quality-cleanup.md`、`dataset-ledger.md`/`.json`、`blind-holdout-protocol.md`、`blind-holdout-lock.json`、`regression-v2-manifest.json`、`check-blind-lock.py`。
- **后续规则：E3/E4 只在 dev_tune 调优；test 作为已观察回归；parity 只在最终候选冻结后跑一次。**
- **新盲测集：暂不补；等 E3/E4 收敛、准备验收前一次性补 8–12 题并冻结 labels/hashes，之后不得再用于调优。**

### Phase 1：预算消融（已完成）

- 在 dev 57 题上完成 P0–P4 × B1–B5；1,197 条题级记录，956 条唯一查询规格。
- 结果：P3 B8 130/184、28/57；P3 B16 141/184、30/57；P3 B32 142/184、31/57。
- 分类策略：研究 P1 B4（24/31）、财务 P3 B8（14/27）、保险 P3 B8（43/44）、合同 P3 B16（27/42）、法规 P3 B16（32/40）；合计 140/184、30/57、533 逻辑查询。
- P2 文档限定不足；P4 自适应因停止信号过早明显低于 P3，暂停使用。
- 产出：`data/eval/complex-pdf-budget-ablation.json`、`query-budget-ablation.md`。
- **检查点：已选定分类策略；Phase 2 对选中配置导出证据包并跑 R0。**

### Phase 2：R0 确定性 Reader（已完成）

- 已导出选中配置证据包：57 题、208 选项、2,473 条证据；覆盖 140/184、30/57（与 Phase 1 一致）。
- R0 选中 `numeric_soft`、threshold 0.30；5-fold CV 选型。
- 选项级 accuracy 62.5%、macro-F1 57.9%；答案级 7/44（15.9%），已作答准确率 21.2%，弃权 11。
- BGE 语义探针最佳仅 5/44，未超过 R0；说明相似度不能替代 claim verification。
- 结论：R0 只作不变量/下界，不作验收 reader；进入 R1。
- 产出：`data/eval/complex-pdf-reader-evidence.json`、`data/eval/complex-pdf-reader-r0.json`、`reader-r0.md`。
- **检查点：已确认 R0 太弱；Phase 3 用 DeepSeek 做语义判定。**

### Phase 3：R1 Reader（API 侧 v3 已完成，本地 parity 待跑）

- reader-v3 = 文档身份 + 抽取/计算 prompt + `thinking=enabled`、`max_tokens=4000`。
- test v3：选项 accuracy 74.4%、macro-F1 82.0%；答案 exact 19/29（65.5%）、micro-F1 84.9%；引用有效 193/197（98.0%）。
- parity v3：选项 72.7%/80.8%，答案 exact 14/30、micro-F1 82.1%。
- dev_tune v3：选项 80.4%/86.1%，答案 exact 9/14、micro-F1 92.1%。
- 对比 v2：test exact 48.3%→65.5%，micro-F1 79.2%→84.9%。
- 已试 `thinking=disabled`：更快但 parity 退化，弃用。
- 主要剩余问题：法规最弱（66.7%/73.2%，answer 3/7）；检索缺口和 insufficient 仍存在。
- 产出：`complex-pdf-reader-judgments-{dev_tune,parity,test}-v3-think.json`、`complex-pdf-reader-eval-v3.json`、`reader-v3.md`。
- 待办：客户本地满血版跑 parity 40，按门槛比较 API/本地；或继续 E3/E4。

### Phase 3.5：E3 + E4（已完成 dev_tune）

- E3 只对 `insufficient` 选项补查 1–2 次，合并证据后重判；不改 prompt。
- E3：选项 80.4%→87.5%、macro-F1 86.1%→90.1%；答案 exact 9/14→10/14、micro-F1 92.1%→93.8%；12 个单元、24 次检索。
- E4 对 E3 后仍 insufficient 的选项做 page ±1 邻页扩展；6 次 reader、无额外 API 检索。
- E3+E4 dev_tune：选项 80.4%→89.3%、macro-F1 86.1%→90.8%；答案 exact 9/14→11/14、micro-F1 92.1%→95.4%。
- E3+E4 test 回归：选项 74.4%→86.4%、macro-F1 82.0%→89.5%；答案 exact 19/29→23/29、micro-F1 84.9%→92.0%；弃权 4→1。
- 产出：`e3-retry.md`、`e4-neighbor.md`、`e3e4-test.md`、E3/E4 evidence/judgments。
- 下一步：冻结 E3+E4 策略；准备验收前补 8–12 道全新盲测题并冻结；parity 留到最后只跑一次。

### Phase 3.6：检索层 keyword + neighbor 试验（未采纳）

- 新增 `reader-evidence.py --keyword-hybrid --neighbor-pages 1`：FTS5 等权 RRF + top2 命中页 ±1 页扩展。
- dev_tune 严格证据覆盖：45/58（77.6%）→49/58（84.5%）；全选项覆盖 9/17→12/17。
- reader-v3 baseline：选项 80.4%/86.1%→82.1%/87.1%，答案 9/14→11/14。
- E3/E4 后：选项 87.5%/90.4%，答案 11/14，micro-F1 95.4%；低于原 E3+E4 的 89.3%/90.8%。
- 结论：关键词提升召回但引入噪声，邻页预扩展与 E4 重叠；暂不采纳，默认保持 dense + E3/E4。
- 产出：`retrieval-keyword-neighbor.md`；脚本开关保留用于后续加权 RRF/按查询类型开关实验。

### Phase 3.7：cross-encoder 重排（候选，不设默认）

- 模型：`BAAI/bge-reranker-base`；v2-m3 更慢且 dev_tune 更差。
- dense + CE 退化（dev_tune 76.8%/83.6%）。
- keyword + CE + E3/E4：
  - dev_tune 选项 89.3%/92.1%，答案 11/14、micro-F1 95.4%。
  - parity 选项 86.7%/87.3%，答案 20/30、micro-F1 89.4%（原 81.3%/85.5%、16/30、84.3%）。
  - test 选项 89.6%/90.7%，答案 23/29、micro-F1 92.3%（原 86.4%/89.5%、23/29、92.0%）。
- 延迟：约 3.9–4.8 秒/检索调用，lexical 的约 75–100 倍；不采纳为 CPU 默认。
- E3/E4 补查仍用 lexical，CE 仅初始证据；全链路 CE 未测。
- 产出：`cross-encoder-rerank.md`；模型在 `models/bge-reranker-base`。

### Phase 3.8：动态 page parent（未采纳）

- 不重建索引，按命中 child 所在页扩展 sibling chunks，模拟 Small-to-Big。
- dev_tune 证据覆盖不变：45/58（77.6%），全选项 9/17；证据条数 739→899。
- top2 page parent baseline：选项 78.6%/84.3%，答案 9/14；加 E3/E4 后 85.7%/86.7%。
- top1 page parent baseline：选项 75.0%/81.0%，答案 7/14。
- 均低于原 E3+E4 的 89.3%/90.8%、11/14；page 不是语义 parent，且与 E3/E4 重叠。
- 产出：`parent-child-page.md`；后续只试 section/clause/table parent。

### Phase 3.9：跨页 bridge（未采纳）

- eval-only 复制索引，生成 `pages=[N,N+1]` 的跨页 bridge chunk；不改原索引。
- 触发条件：页尾无终止标点 + 页头非章节/列表/页脚 + 行长度/数字比例约束。
- 生成 263 条 bridge（财报 0、合同 211、保险 30、研究 17、法规 5）；样本仍有释义表/目录/页眉假阳性。
- dev_tune 仅 4 条 bridge 证据、3 道题命中；严格覆盖仍 45/58（77.6%），无提升。
- bridge + E3/E4：选项 80.4%/83.3%，答案 8/14，micro-F1 88.9%；低于原 E3/E4 的 89.3%/90.8%、11/14。
- 结论：当前触发条件不可产品化；需专门跨页测试集 + 表格检测 + 页眉页脚清理。
- 产出：`cross-page-bridge.md`、`.cache/build-bridge-index.py`。

### Phase 3.10：文档身份 + 章节 breadcrumb 进 embedding（未采纳）

- eval-only 复制索引，重嵌入 `[文档]+[章节]+[页]+chunk.text`，原文不变。
- 文档身份来自既有 identities；章节由 PDF 字号/编号启发式提取，无 TOC。
- dev_tune：context+E3/E4 91.1%/91.5%、12/14；高于原 E3/E4 89.3%/90.8%。
- parity：context+E3/E4 78.9%/81.9%、15/30；低于原 81.3%/85.5%、16/30。
- identity-only dev_tune E3 82.1%/84.7%、9/14，明显低于原 E3。
- 严格覆盖下降：45/58→40/58（context）→42/58（identity-only）。
- 结论：dev 小样本提升未复现，章节抽取是噪声；不产品化，先补可靠章节元数据。
- 产出：`contextual-retrieval.md`、`.cache/build-context-index.py`。

### Phase 3.11：cross-encoder 降本（候选）

- 候选数 20→10：dev_tune 最终 89.3%/92.1%、11/14 不变；检索 4.8s→2.25s/call。
- facts-only CE：dev_tune 靠 E3 追平，但 parity 84.4%/85.3%、19/30，不采纳。
- ONNX FP32：dev_tune 89.3%/92.1%，1.82s/call。
- ONNX INT8：dev_tune 89.3%/92.1%；parity 86.7%/87.7%、21/30；1.06s/call；模型 1.06GB→266MB。
- 结论：候选 10 可默认；ONNX INT8 是纯 CPU 产品化首选；仍需 blind-v3。
- 产出：`reranker-optimization.md`，`models/bge-reranker-base/onnx/model.int8.onnx`。

### Phase 4：验收准备（API 侧已完成）

- blind-v2：40 题/140 选项，五类各 8 题；A/B 独立标注 Kappa=1.0，C 抽检通过，冻结后只跑一次。
- blind-v2 API：baseline 选项 94.3%/96.4%、答案 34/40；E3+E4 选项 95.7%/97.2%、答案 35/40、micro-F1 96.8%。
- parity 40 最终 API 回归：E3+E4 选项 81.3%/85.5%，答案 16/30、micro-F1 84.3%。
- test 38 回归：E3+E4 选项 86.4%/89.5%，答案 23/29、micro-F1 92.0%。
- 本地满血版 blind-v2 + parity 尚未跑；本地通过后才算最终验收。
- 产出：`acceptance-v1.md`、`blind-v1/`、`blind-v1-manifest.json`、`blind-v1-run.json`、`parity-final-run.json`。
- 未完成：客户本地满血版 blind/parity；本地通过后才算最终验收。

### Phase 5：敏感性与报告（0.5 天）

- K=3/10 只跑最佳两个策略的 B3/B5。
- 计算 Pareto 前沿；给出推荐预算。
- 写 `query-budget-reader-report.md`，冻结结果。
- 不修改 labels/questions；如需新标注，另开版本。

## 6. 交付物

- `docs/reppit/complex-pdf/query-budget-reader-plan.md`（本文件）
- `data/eval/complex-pdf-reader-split.json`
- `data/eval/complex-pdf-parity-set.json`
- `.cache/budget-ablation.py`
- `.cache/reader-r0.py`
- `.cache/reader-deepseek.py`（API / 本地共用）
- `data/eval/complex-pdf-budget-ablation.json`
- `docs/reppit/complex-pdf/query-budget-ablation.md`
- `data/eval/complex-pdf-reader-evidence.json`
- `data/eval/complex-pdf-reader-r0.json`
- `docs/reppit/complex-pdf/reader-r0.md`
- `data/eval/complex-pdf-reader-judgments-dev_tune-v2.json`
- `data/eval/complex-pdf-reader-judgments-parity.json`
- `data/eval/complex-pdf-reader-judgments-test.json`
- `data/eval/complex-pdf-reader-eval.json`
- `docs/reppit/complex-pdf/reader-deepseek.md`
- `docs/reppit/complex-pdf/reader-v3.md`
- `docs/reppit/complex-pdf/e3-retry.md`
- `data/eval/complex-pdf-reader-evidence-e3-dev_tune.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-e3.json`
- `.cache/e3-retry.py`
- `docs/reppit/complex-pdf/e4-neighbor.md`
- `data/eval/complex-pdf-reader-evidence-e4-dev_tune.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-e4.json`
- `.cache/e4-neighbor.py`
- `docs/reppit/complex-pdf/e3e4-test.md`
- `docs/reppit/complex-pdf/acceptance-v1.md`
- `data/eval/blind-v1/`
- `docs/reppit/complex-pdf/blind-v1-manifest.json`
- `docs/reppit/complex-pdf/blind-v1-run.json`
- `data/eval/complex-pdf-reader-judgments-blind-v3.json`
- `data/eval/complex-pdf-reader-judgments-blind-e4.json`
- `data/eval/complex-pdf-reader-evidence-blind.json`
- `data/eval/complex-pdf-reader-evidence-e3-blind.json`
- `data/eval/complex-pdf-reader-evidence-e4-blind.json`
- `data/eval/complex-pdf-reader-judgments-parity-e4.json`
- `docs/reppit/complex-pdf/parity-final-run.json`
- `data/eval/complex-pdf-reader-evidence-e3-test.json`
- `data/eval/complex-pdf-reader-judgments-test-e3.json`
- `data/eval/complex-pdf-reader-evidence-e4-test.json`
- `data/eval/complex-pdf-reader-judgments-test-e4.json`
- `data/eval/complex-pdf-doc-identities.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-v3-think.json`
- `data/eval/complex-pdf-reader-judgments-parity-v3-think.json`
- `data/eval/complex-pdf-reader-judgments-test-v3-think.json`
- `data/eval/complex-pdf-reader-eval-v3.json`
- `docs/reppit/complex-pdf/reader-improvement-analysis.md`
- `data/eval/complex-pdf-reader-error-analysis.json`
- `data/eval/regression-v2/`
- `docs/reppit/complex-pdf/regression-v2-manifest.json`
- `docs/reppit/complex-pdf/data-quality-cleanup.md`
- `docs/reppit/complex-pdf/dataset-ledger.md`
- `docs/reppit/complex-pdf/dataset-ledger.json`
- `.cache/dataset-ledger.py`
- `.cache/augment-dataset-ledger.py`
- `docs/reppit/complex-pdf/blind-holdout-protocol.md`
- `data/eval/complex-pdf-blind-holdout-lock.json`
- `docs/reppit/complex-pdf/blind-holdout-lock.json`
- `.cache/check-blind-lock.py`
- `data/eval/complex-pdf-reader-judgments.json`
- `data/eval/complex-pdf-reader-parity.json`
- `docs/reppit/complex-pdf/query-budget-reader-report.md`

Phase 0 已冻结：

- `data/eval/complex-pdf-reader-split.json` — SHA-256 `2352c5db7a64f71850756a0ca21b70cbc786486e5c1699fba4cf70eda734d7da`
- `data/eval/complex-pdf-parity-set.json` — SHA-256 `5b33cc07933200e937689c823686e51460811261914c76f8a815efe1414c9308`
- `docs/reppit/complex-pdf/reader-split-manifest.json`
- `docs/reppit/complex-pdf/reader-io-schema.md`

## 7. 验收标准

- 消融可复现：同一 seed/缓存策略下查询数与覆盖一致。
- 无 label 泄漏：查询、prompt、reader 输入均不含 labels/evidence page。
- API 与本地满血版 parity：JSON ≥99%、判定一致率 ≥90%、答案差值 ≤3pp、引用有效率 ≥90%。
- 最终验收以本地 `local-deepseek-v4.1-flash` 的 test 结果为准；API 结果仅作开发主结果。
- Reader 输出合法 JSON ≥99%；引用抽样有效率 ≥90%。
- 报告同时给出“答案准确率”和“弃权率”，不把 coverage 当 accuracy。
- 所有结论附实际命令、输出路径和样本数。

## 8. 风险与缓解

| 风险 | 缓解 |
| --- | --- |
| API 与本地版本/精度漂移 | 固定 API 版本/日期；本地记录 hash/精度；40 题 parity 校准 |
| 本地满血版推理慢/并发低 | 只跑 test 集 + 3 个预算；限制 max_tokens；串行/缓存 |
| 官方 API 静默升级 | 记录调用日期与响应模型版本；关键结果在本地复验 |
| 95 题太小、无独立测试 | 冻结 60/40 切分 + 5-fold CV；报告 CI，不夸大 |
| dev_tune 仅 17 题 | prompt 只做少量定性迭代；阈值用完整 dev 57；不反复试 test |
| Reader 用参数知识作弊 | Prompt 限定证据；引用必须落在给定 source/page；抽检 |
| labels 噪声 | 答案键只用全测量题；含 insufficient 的题只做选项级 |
| 多选 exact match 过严 | 同时报 micro/macro 和集合部分匹配 |
| 查询预算不公平 | 查询所有选项；预算按实际调用计数；缓存命中单独报告 |

## 9. 推荐默认

- **Reader**：R0 必跑作不变量；R1 官方 API `deepseek-v4.1-flash` 作开发主结果，本地满血版作验收；R2 可选。
- **预算**：B1/B2/B3/B4/B5；主 K=5。
- **策略**：P0 对照；P1–P4 全跑；Phase 1 后选两个进入 reader。
- **切分**：冻结 60/40 dev/test 与 40 题 parity 集；test 只跑一次。
- **最终结论**：以本地 test 的答案准确率 + 弃权率 + 实际查询数为准，coverage 作为解释变量；API 结果标注为开发代理。

## 10. 已确认决策

1. Reader：R0 + R1（DeepSeek V4.1 Flash）。
2. 开发环境：DeepSeek 官方 API；客户环境：同版本完整满血部署。
3. 接受冻结 60/40 dev/test 切分与 40 题 parity 校准集。
4. 单题预算上限：B1=1、B2=4、B3=8、B4=16、B5=32。
5. 测试文档非秘密，可用于官方 API；客户文档仅本地处理。
