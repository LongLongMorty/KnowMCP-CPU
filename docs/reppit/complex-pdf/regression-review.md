# 复杂 PDF 五类回归集：复核与冻结

> regression-v2 已完成数据清理：ins_a_003 排除、合同 OCR 封面与法规代理案例加标记。见 data-quality-cleanup.md；v1 保留为历史。

## 范围

对五类标注做机械一致性复核与抽样语义检查，并冻结为 `regression-v1`：

| 类别 | 标注文件 | 可测量 / 总数 |
| --- | --- | ---: |
| 研究 | `complex-pdf-research-visual-labels-v2.json` | 52 / 70 |
| 财务报告 | `complex-pdf-financial_reports-visual-labels-v2.json` | 50 / 50 |
| 保险 | `complex-pdf-insurance-visual-labels-v5.json` | 70 / 80 |
| 合同 | `complex-pdf-financial_contracts-visual-labels-v2.json` | 70 / 70 |
| 法规 | `complex-pdf-regulatory-visual-labels-v4.json` | 67 / 70 |
| 合计 | — | 309 / 360 |

## 机械复核

脚本：`.cache/regression-review.py`。逐条检查了 309 个可测量选项的证据：

- 证据来源文件存在；PDF 页码在范围内且页面有文本；补充文本的 part 存在。
- **0 个证据页/part 缺失**。
- 3 个合同选项的证据页 `text03_part1.pdf p1`、`text13.pdf p1` 的 PDF 文本层为空（封面为图像），但索引中已有 OCR 文本；属于 OCR 支撑，不是缺失。
- 2 个重复选项：`ins_a_003` 的 A/B/C 文本完全相同（题目本身是单选题，已知问题；该题仍保持未测量）。
- 标签与题目的 SHA-256 已写入冻结清单。

## 抽样语义检查

按类别抽取 20 个选项，对照证据页/part 的原文检查“选项/状态/备注”是否一致：

- 研究：`res_a_001 A`、`res_a_006 A`、`res_a_013 A`。
- 财务：`fin_a_003 A`、`fin_a_013 A`、`fin_a_019 D`。
- 保险：`ins_a_001 B`、`ins_a_012 A/C`、`ins_a_013 A`。
- 合同：`fc_a_010 A`、`fc_a_012 B`、`fc_a_014 C`、`fc_a_017 C`。
- 法规：`reg_a_002 C`、`reg_a_005 A`、`reg_a_010 A`、`reg_a_016 C`、`reg_a_019 D`。

结果：抽样选项的状态与原文基本一致，未发现需要改标签的矛盾。注意事项：

- 保险 `2.pdf p6` 的“效力中止”条款在同一页的第 2 个分块；初次抽查脚本只取了第一个分块，显示成风险保障费条款，复核后确认条款存在。证据页级判断不受影响。
- 合同封面事实常是 OCR 文本；页码级判断依赖索引文本，而不是 PDF 文本层。
- 法规补充文本的证据是分块 `part`，不是正式页码；引用时不能当作页码。

这不是独立人工复核：复核者与标注者是同一模型，且只做了 20 个抽样；其余 289 个选项只做了机械证据检查。

## 冻结内容

冻结目录（Git 忽略）：`data/eval/regression-v1/`

- `labels/`：五类标注 v2/v5/v4。
- `questions/`：五类题目 JSON。
- `decompositions/`：财务/保险/合同/法规的逐事实分解。
- `results/`：五类主评测与补充评测结果 JSON。
- `manifest.json`：23 个文件的 SHA-256、字节数、类别计数、已知问题、复现命令。

提交到仓库的清单：`docs/reppit/complex-pdf/regression-manifest.json`（与冻结目录内的 manifest 相同）。

## 已知问题（冻结时保留）

1. `ins_a_003` A/B/C 选项文本完全相同；该题 4 个选项均未测量。
2. 合同 `text03_part1.pdf p1`、`text13.pdf p1` 无文本层，证据依赖 OCR。
3. 法规 `csrc_0271/0262` 是代表性案例，不确认与题目原始引用一致；`csrc_0377` 与朱要文/金洲慈航案例一致。
4. 法规 3 个选项未测量：`reg_a_012 C`、`reg_a_017 C/D`。
5. 若干查询改写（合同 4 类、法规若干事实）属于开发集调参。
6. 标注未经独立人工复核；事实覆盖使用人工锚点/关键字符串。

## 使用规则

- 冻结后**不要直接修改** `data/eval/regression-v1/` 内的文件；需要变更时新建 `regression-v2/` 并更新 manifest。
- 复现命令：

```text
.\.venv\Scripts\python.exe -X utf8 .cache\regression-review.py
.\.venv\Scripts\python.exe -X utf8 .cache\research-option-eval.py
.\.venv\Scripts\python.exe -X utf8 .cache\financial-twenty-strategy-eval.py
.\.venv\Scripts\python.exe -X utf8 .cache\insurance-twenty-eval.py
.\.venv\Scripts\python.exe -X utf8 .cache\contracts-twenty-eval.py
.\.venv\Scripts\python.exe -X utf8 .cache\contracts-fact-check-v2.py
.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-twenty-eval.py
.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-supplement-eval.py
.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-cross-eval.py
```

注意：部分脚本拒绝覆盖已有输出；复跑前需指定新输出路径或先移走旧结果，避免把旧 JSON 当成新结果。
