# R0 确定性 Reader 基线（Phase 2）

## 范围

- 数据：冻结 `regression-v1` 的 **dev 57 题**（test 未使用）。
- 可测量选项：184。
- 证据：分类策略导出（研究 P1 B4；财务/保险 P3 B8；合同/法规 P3 B16）。
- R0 不使用外部模型，只用检索证据 + 字符 bigram + 数字一致性。

## 证据包

- 57 题、208 个选项、2,473 条证据；每题约 5–20 条/选项。
- 逻辑查询 533，集合调用 575。
- 证据覆盖与 Phase 1 分类策略一致：**140/184（76.1%）**，全选项题数 **30/57（52.6%）**。
- 输出：`data/eval/complex-pdf-reader-evidence.json`。

## R0 方法

- 选项与证据做字符 bigram 召回（去掉数字/标点），取证据中的最大召回。
- 数字门控：
  - `lexical`：只看召回。
  - `numeric`：所有选项数字必须出现在证据中。
  - `numeric_soft`：数字不匹配时分数乘 0.5。
- 阈值 0.10–0.90 扫描；5-fold CV 按题分折选择 variant/threshold。
- 选中：`numeric_soft`，threshold **0.30**。
- 答案规则：多选取全部 supported；单选/判断取唯一 supported，或唯一 not_supported（否定题）；否则弃权。

## 结果

### 选项级

| 指标 | 值 |
| --- | ---: |
| n | 184 |
| accuracy | 62.5% |
| precision（supported） | 68.2% |
| recall（supported） | 75.9% |
| F1（supported） | 71.8% |
| F1（not supported） | 43.9% |
| macro-F1 | 57.9% |
| TP / FP / TN / FN | 88 / 41 / 27 / 28 |
| 5-fold CV macro-F1 | 57.2% |
| 5-fold CV accuracy | 62.5% |

### 答案级

| 指标 | 值 |
| --- | ---: |
| 可答案题 | 44 |
| 作答 | 33 |
| 弃权 | 11 |
| exact match | 7/44（15.9%） |
| 已作答准确率 | 21.2% |

### 分类

| 类别 | 选项 accuracy | 选项 macro-F1 | 答案 exact | 弃权 |
| --- | ---: | ---: | ---: | ---: |
| 研究 | 64.5% | 51.6% | 1/6 | 0 |
| 财务 | 59.3% | 52.8% | 1/5 | 2 |
| 保险 | 70.5% | 68.5% | 3/11 | 2 |
| 合同 | 59.5% | 59.3% | 2/11 | 5 |
| 法规 | 57.5% | 41.3% | 0/11 | 2 |

## 语义探针

额外用 BGE-small-zh 计算选项与证据的最大余弦相似度，扫描同一阈值：

- `semantic` 最佳答案 3/44；
- `semantic_numeric` 最佳 5/44；
- `semantic_soft` 最佳 5/44。

没有超过 R0 的 7/44。相似度不是支持/反驳判定：同主题的错误数字也会高相似。

## 结论

1. **R0 明显过度预测 supported**：not-supported F1 只有 43.9%；多选经常把 4 个选项全判为 supported。
2. **答案级很弱**：7/44；多选集合完全匹配尤其吃亏；单选/判断又大量弃权。
3. **数字门控没有解决问题**：很多选项没有数字，或数字是计算结果（保险），门控会误杀。
4. **语义相似度也没有解决**：BGE 余弦最佳只有 5/44；需要真正的 claim verification（NLI/LLM）。
5. **保险最好、法规最差**：保险 70.5%/68.5%，法规 57.5%/41.3%、答案 0/11。
6. **R0 只适合做跨环境不变量和下界**，不能作为验收 reader。

## 下一步 R1

- 在 dev_tune 17 题上迭代 prompt（只做少量定性修改）；parity 40 题做 API/本地一致性；test 38 题冻结后跑一次。
- Reader 输入：题干、单选项、该选项证据（带 source/page），要求输出 `supported/contradicted/insufficient` + citations + 简短理由。
- 重点验证法规/合同：R0 在这两类最弱，R1 必须能引用原文并区分“同主题但数字/主体不符”。

## 复现

```text
.\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py
.\.venv\Scripts\python.exe -X utf8 .cache\reader-r0.py
```

输出：

- `data/eval/complex-pdf-reader-evidence.json`
- `data/eval/complex-pdf-reader-r0.json`

## 限制

- 仅 dev；test 未使用；阈值在 dev 上选择，test 结果需 Phase 3 复验。
- 证据包最多 20 条/选项、每条 800 字符；R1 请求还会按 6000 字符再截断。
- R0 是二分类，不区分 `contradicted` 与 `insufficient`。
- 覆盖基于标签页级命中，不是答案正确；OCR-only 页仍按索引文本判断。
- 未做独立人工复核。
