# 检索层试验：文档身份 + 章节面包屑进 Embedding

## 结论

方向正确，但**当前 PDF 章节抽取质量不足，dev_tune 的小幅收益没有在 parity 复现**，暂不采纳。

- 文档身份 + 启发式章节 + 页码，重嵌入后 dev_tune 最终 91.1%/91.5%（12/14），高于原 E3+E4 的 89.3%/90.8%（11/14）。
- 但 parity 只有 78.9%/81.9%（15/30），低于原 E3+E4 的 81.3%/85.5%（16/30）。
- 只加文档身份、不加章节：dev_tune E3 82.1%/84.7%（9/14），明显低于原 E3 的 87.5%/90.1%。
- 严格证据覆盖反而下降：原 45/58（77.6%）→ context 40/58（69.0%）→ identity-only 42/58（72.4%）。

结论：**不能把 dev_tune 的一次提升当成方法有效；当前章节 breadcrumb 是噪声来源，不是稳定增益。**

## 实现

`.cache/build-context-index.py`：

- 复制 pilot DB 到 `*-context/vectors.db`，不改原索引。
- 每个 chunk 的 embedding 输入：
  ```text
  [文档] 标题/发行人
  [章节] 一级 > 二级 > 三级（尽力从 PDF 字号/编号提取）
  [页] N
  chunk.text
  ```
- 存储/返回仍是原始 `chunk.text`，不把 header 拼进 Reader 证据。
- 文档身份来自 `data/eval/complex-pdf-doc-identities.json`；缺失的研报用文件名兜底。
- 章节提取：PDF 字号 + 章节编号正则 + 页眉/页脚频率过滤；无 PDF TOC。
- `reader-evidence.py` 新增 `--context`（文档身份+章节）和 `--context-id`（仅文档身份）。

## 结果

### dev_tune（17 题/56 选项）

| 配置 | 选项 acc | 选项 macro-F1 | 答案 exact | 答案 micro-F1 |
| --- | ---: | ---: | ---: | ---: |
| 原 baseline | 80.4% | 86.1% | 9/14 | 92.1% |
| **原 E3+E4（当前默认）** | **89.3%** | **90.8%** | **11/14** | **95.4%** |
| context baseline | 76.8% | 83.6% | 9/14 | 92.1% |
| context + E3 | 83.9% | 87.9% | 10/14 | 93.8% |
| context + E3/E4 | **91.1%** | **91.5%** | **12/14** | **97.0%** |
| identity-only baseline | 78.6% | 83.2% | 9/14 | 90.9% |
| identity-only + E3 | 82.1% | 84.7% | 9/14 | 90.9% |

### parity（40 题/128 选项）

| 配置 | 选项 acc | 选项 macro-F1 | 答案 exact | 答案 micro-F1 |
| --- | ---: | ---: | ---: | ---: |
| **原 E3+E4（当前默认）** | **81.3%** | **85.5%** | **16/30** | **84.3%** |
| context baseline | 70.3% | 77.4% | 12/30 | 77.6% |
| context + E3 | 76.6% | 80.5% | 14/30 | 80.0% |
| context + E3/E4 | 78.9% | 81.9% | 15/30 | 82.0% |

## 证据覆盖

| 配置 | dev_tune 覆盖 | 全选项覆盖 |
| --- | ---: | ---: |
| 原 dense | 45/58（77.6%） | 9/17 |
| context | 40/58（69.0%） | 9/17 |
| identity-only | 42/58（72.4%） | 9/17 |

## 为什么没推广

1. **PDF 没有可靠章节元数据**：当前只能靠字号/编号猜，误把页眉、表格标题、条款行当章节；错误的 breadcrumb 会把 embedding 推向错误区域。
2. **文档身份会主导检索**：同一文档所有 chunk 都带相同标题，查询里的公司/年份会抬高全文档，但不一定提升具体事实命中。
3. **证据覆盖下降**：上下文改变了 top-k 排序，却丢掉了部分已标注证据；Reader 的提升更像是 E4 在少量题上的波动，不是稳定检索收益。
4. **dev_tune 太小**：56 选项、14 个答案，1–2 个题的变化就能造成 7 个百分点波动；parity 没有复现，不能采纳。

## 下一步（如果继续）

1. 先补真正的章节元数据：PDF 大纲/书签、版式标题、或人工 section 标注；不要继续用字号猜。
2. 把 context header 作为**单独可开关**的字段，先做 retrieval-only A/B（Recall@5/10），再上 Reader。
3. 只对“多文档/多年份”子集启用文档身份，避免全局偏置。
4. 章节 header 限制到 1–2 级、最多 80 字；先验证 header 不压过正文。
5. 不要在 context header 上叠加跨页 bridge；两个变量必须分开测。

## 复现

```powershell
& .\.venv\Scripts\python.exe -X utf8 .cache\build-context-index.py --force
& .\.venv\Scripts\python.exe -X utf8 .cache\build-context-index.py --force --no-section
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --context
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --context-id
```

产物：`data/eval/complex-pdf-pilot-*-context/`、`*-context-id/` 及对应 evidence/judgments。
