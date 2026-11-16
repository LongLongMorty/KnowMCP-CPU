# Reader 改进点分析（基于 test / parity / dev_tune）

## 0. E1/E2 已完成

- E1 文档身份 + E2 prompt v3 已落地为 reader-v3（`thinking=enabled`、`max_tokens=4000`）。
- test：选项 macro-F1 79.4%→82.0%，答案 exact 48.3%→65.5%，micro-F1 79.2%→84.9%；引用 98.0%。
- 详见 `reader-v3.md`。以下剩余误差基于 v3 之前/v3 之后综合分析，E3/E4 仍未做。

## 1. 误差拆解

### v3（当前）test 125 选项

| 类型 | 数量 |
| --- | ---: |
| 正确且有标注证据页 | 76 |
| 正确但无标注证据页 | 17 |
| 检索未命中 + insufficient | 15 |
| 证据已命中 + insufficient | 11 |
| 证据已命中 + 判错 | 6 |
| 检索未命中 + 判错 | 0 |

- 错误 32 个：**检索侧 15（47%）**，**reader 侧 17（53%）**。
- v3 答案级 29 题：正确 19、弃权 4、漏选 4、混合 2；10 个错误。
- 分类错误数：研究 4/21、财务 6/23、保险 8/26、合同 5/28、法规 9/27。

### v2（历史对照）test 125 选项

| 类型 | 数量 | 占比 |
| --- | ---: | ---: |
| 正确且有标注证据页 | 72 | 57.6% |
| 正确但无标注证据页 | 16 | 12.8% |
| 检索未命中 + reader insufficient | 14 | 11.2% |
| 证据已命中 + reader insufficient | 16 | 12.8% |
| 证据已命中 + reader 判错 | 5 | 4.0% |
| 检索未命中 + reader 判错 | 2 | 1.6% |

- 错误 37 个：**检索侧 16（43%）**，**reader 侧 21（57%）**。
- 没有发生 10k 字符截断导致的证据页丢失（truncated 0）。
- 26/37 个错误选项在标注页 ±1 页内有同源证据；其中真正属于检索 miss 的 16 个里，5 个可由相邻页扩展恢复。

答案级 29 题：

| 类型 | 数量 |
| --- | ---: |
| 正确 | 14 |
| 弃权 | 6 |
| 漏选（missing options） | 7 |
| 多选/错选混合 | 2 |

- 15 个答案错误中，约 6 个可直接归因于检索缺口，约 9 个归因于 reader 保守/判错。
- 7 个漏选题里有 4 个的 gold 选项证据已全部命中，说明不完全是检索问题。

## 2. 分类画像（v2 历史，v3 错误数见上）

- **保险**：检索覆盖 24/26，但 7 个 insufficient + 2 个判错。主要问题在 reader：产品身份、条款主体、计算题。
- **研究**：检索 13/21，4 个 retrieval miss + 1 个 reader insufficient；没有事实分解，P1 B4 对多文档题不够。
- **财务**：检索 15/23，4 个 retrieval miss + 2 个 reader insufficient；表格/跨年指标和多项计算是难点。
- **合同**：检索 20/28，但有 2 个 retrieval miss 判错 + 3 个 reader insufficient + 2 个 reader 判错；发行人/文档映射和跨页条款是主因。
- **法规**：检索 21/27，4 个 retrieval miss + 3 个 reader insufficient + 1 个判错；多法规/案例组合与法条否定关系。
- **16 个“正确但无标注证据页”**：说明标签页级命中偏保守，或 reader 用了同源其他页；检索覆盖率被低估，需要区分为“页级覆盖”和“事实级覆盖”。

## 3. 可改进点（按影响/成本排序）

### P0：Reader-guided retry（最高性价比）

对 reader 判 `insufficient` 的选项发起第二轮定向检索：

- 用选项中的主体/数字/条款词做 1–2 次查询；
- 加文档/实体 path filter；
- 合并新证据后再判一次。

依据：test 有 16 个“证据已命中但 reader insufficient”和 14 个“检索 miss + insufficient”。只对不确定选项追加查询，成本远低于全局提高预算。Phase 1 的 P4 失败是因为停止信号太弱；**用 reader verdict 作为自适应信号**更可靠。

预期：优先改善保险/合同/法规的漏选和弃权；查询增量约 30–60 次，不是全量翻倍。

### P0（已完成）：证据块加“文档身份”

当前证据只给 `source=2.pdf`、`text01_part1.pdf`，reader 很难知道它对应哪个产品/发行人/法规。

建议在证据头加：

- 保险：`2.pdf（国寿增益宝）`
- 合同：`text01_part1.pdf（广东省广晟控股集团有限公司）`
- 财务：`annual_byd_2024_report（比亚迪 2024）`
- 法规：`strict_v3_008（金融机构客户受益所有人识别管理办法）`

依据：保险多个 insufficient 的理由是“未出现产品名称/无法确认主体一致”；合同也有“未区分第一/第二份文档”。这是低成本、可能高收益的修改。

### P1（已完成）：Prompt v3：先抽取、再判定，允许计算

v2 已经比 v1 好很多（test macro 79.4% vs 60.3%），但仍保守：

- 16 个已命中证据判 insufficient；
- 保险计算题（身故保险金、现金价值）容易因 reason 限长/不允许算式而弃权。

建议：

- 先要求模型引用“最相关的一句证据”，再给 verdict；
- 计算题允许在 `reason` 写关键数字和算式，reason 放宽到 150–200 字；
- 明确“证据给出计算所需数字时，可做简单换算后判断”；
- 明确“不要因为缺少产品全名就判 insufficient；题干已限定主体”。

风险：可能增加 false supported。test 当前 precision 95.2%、recall 67.8%，有空间换 recall，但要在 dev_tune/parity 上验证，不能在 test 上调。

### P1：相邻页/上下文扩展

- 检索命中页的 ±1 页一起送入 reader，或对缺失选项用 `read_context` 扩展。
- test 的 16 个 retrieval miss 中 5 个在标注页 ±1 页有同源证据；合同/财务跨页事实尤其适合。

成本低，可与 reader-guided retry 合并：第二轮查询优先取邻页。

### P2：检索侧分类优化

- **研究**：P1 B4 覆盖 13/21。增加选项实体查询（公司/年份/指标）或 P2/P3 B8；test 上研究是检索缺口最大的类别之一。
- **财务**：P3 B8 覆盖 15/23。对表格/跨年指标加“年份 + 指标 + 公司”查询，避免整段选项查询。
- **合同**：P3 B16 覆盖 20/28。发行人名、文件编号、条款名做 path filter；跨页条款加邻页。
- **法规**：P3 B16 覆盖 21/27。补充法规/案例用文件名/法规号限定；多法规题做跨集合合并。
- **保险**：检索已 24/26，不要继续加预算；把精力放在 reader 身份/计算。

### P2：答案聚合与指标

- 7 个漏选、2 个混合；多选 exact 48.3%，micro 79.2%。建议把 **micro-F1 作为主指标**，exact 作为严格辅助。
- 对多选：可对 `insufficient` 选项做二次判定；不要直接用“全 supported”或“全 insufficient”策略。
- 对单选/判断：保持“唯一 supported / 唯一 contradicted”规则，但可用 confidence 做低置信弃权。

### P3：表格/版面与 cross-encoder

- 财务/合同的表格数字经常跨块；需要表感知分块或行级证据。
- 现有词法重排对“同主题但不同数字”区分弱；可评估 BGE cross-encoder reranker，但当前只有 embedding 模型，需新增模型。

### P3：标签审计

- 16 个“正确但无标注证据页”提示页级标签偏严；
- `ins_a_008 A/B`、`fc_a_019 C`、`reg_a_004 C` 等可能是标签/法条解释争议；
- 建议抽 10–15 个争议选项做人工复核，但不要为了提分改标签。

## 4. 建议的实验顺序

1. **E1/E2 已完成**：reader-v3（文档身份 + 抽取/计算）test exact 48.3%→65.5%，micro-F1 79.2%→84.9%。
2. **E3（下一步）**：reader-guided retry（对 insufficient 选项追加 1–2 次查询），dev_tune 跑；记录查询增量。
3. **E4**：邻页扩展，dev_tune 跑；与 E3 可合并。
4. 以上只在 dev_tune 迭代；parity 只跑最终候选一次；test 每个 reader 版本只跑一次，不用于调参。

## 5. 预期（假设，不是承诺）

- E1/E2 已实现：test 选项 macro-F1 79.4%→82.0%，答案 micro-F1 79.2%→84.9%，exact 48.3%→65.5%。
- E3/E4 目标（假设）：15 个 retrieval miss 恢复 5–7 个；11 个 reader insufficient 降到 5–7 个；答案漏选减少 2–3 个。
- 综合目标：test 选项 macro-F1 82%→84–86%；答案 micro-F1 84.9%→87–90%；exact 65.5%→70–75%。
- E3/E4 的新 reader 版本需要重新跑 test 一次；不能拿同一 test 反复调 prompt。

## 6. 数据文件

- `data/eval/complex-pdf-reader-error-analysis.json`
- `data/eval/complex-pdf-reader-eval.json`
- `data/eval/complex-pdf-reader-judgments-test.json`
- `data/eval/complex-pdf-reader-evidence-test.json`
- 分析脚本：`.cache/reader-error-analysis.py`

## 7. 当前不建议做的事

- 不要继续全局提高查询预算；合同 B32 在 dev 已无增益。
- 不要为 test 调 prompt；test 已用于 reader-v2。
- 不要用 exact match 单独判断 reader 好坏；多选 exact 会掩盖接近正确的答案。
- 不要直接把 R0 或 BGE 相似度当 reader；已证明不足。
