# 法规类 20 题检索评测结果（补充法规 + 跨集合：67/70）

## 语料与补充

原始语料：`data/complex_documents/regulatory` 的 136 份 PDF（均在 `attachments/`），独立索引 `data/eval/complex-pdf-pilot-regulatory-v1/`，6,227 块、355.43 秒、0 失败、0 低质量。

补充语料：从官方站点抓取 9 份文本，放在 `data/complex_documents/regulatory/supplement/`，独立索引 `data/eval/complex-pdf-pilot-regulatory-supplement-v1/`，357 块、29.23 秒、0 失败。

- 6 部法规：受益所有人识别办法、客户尽职调查办法、数据安全管理办法、银行卡清算机构管理办法、反洗钱法、非银行支付机构实施细则。
- 3 份案例：朱要文市场禁入决定书、天健所审计处罚决定书、奇信股份行政处罚决定书。后两份是按主题匹配的代表性案例，**未确认与题目原始 `csrc_0271/0262` 完全一致**；`csrc_0377` 与题目朱要文/金洲慈航案例一致。

## 标注与口径

- 标注：`complex-pdf-regulatory-visual-labels-v4.json`，70 个选项中 **67 个**可测量；剩余 3 个未测量：`reg_a_012 C`、`reg_a_017 C/D`。
- PDF 选项按“来源 + 物理页”匹配；补充文本按“来源 + 分块 part”匹配。
- 评测分三组：PDF 21 个、补充文本 35 个、跨集合 11 个（同时依赖 PDF 与补充文本）。

## 1. PDF 语料上的 21 个选项

| 输入 | 命中 | 查询数 | 耗时 |
| --- | ---: | ---: | ---: |
| 完整题干 | 3/21 | 20 | 514 ms |
| 题干 + 全部选项 | 6/21 | 20 | 568 ms |
| 逐选项 | 16/21 | 23 | 4,243 ms |
| 逐事实 | 21/21 | 23 | 3,042 ms |

## 2. 补充文本上的 35 个选项

| 输入 | 命中 | 查询数 | 耗时 |
| --- | ---: | ---: | ---: |
| 完整题干 | 5/35 | 20 | 360 ms |
| 题干 + 全部选项 | 10/35 | 20 | 558 ms |
| 逐选项 | 28/35 | 40 | 771 ms |
| 逐事实（精确 part） | 31/35 | 60 | 718 ms |
| 逐事实（事实锚点） | 35/35 | 60 | — |

4 个 part 级未命中（`reg_a_005 A/D`、`reg_a_010 A/B`）都在其他 part 找到同一锚点，事实级为 35/35。

## 3. 跨集合的 11 个选项

`reg_a_006 A/B`、`reg_a_011 A`、`reg_a_015 B`、`reg_a_016 C/D`、`reg_a_018 A/B`、`reg_a_019 B/D`、`reg_a_020 C`。

| 输入 | 命中 | 查询数 |
| --- | ---: | ---: |
| 完整题干 | 4/11 | 22（两个集合各 11） |
| 题干 + 全部选项 | 4/11 | 22 |
| 逐选项 | 5/11 | 16 |
| 逐事实 | **11/11** | 21 |

其中 `reg_a_016 C` 为 contradicted（处罚以实际审计业务收入为基数，不是“名义业务收入”），`reg_a_019 B/D` 使用朱要文市场禁入决定书，`reg_a_006` 同时使用受益所有人办法第三十九条和定期报告董事会审议条款。

## 合计（67/70）

| 输入 | 命中 |
| --- | ---: |
| 题干 | 12/67 |
| 题干+选项 | 20/67 |
| 逐选项 | 49/67 |
| 逐事实（精确页/part） | 63/67 |
| 逐事实（事实锚点） | 67/67 |

## 未测量的 3 个选项

- `reg_a_012 C`：现有《上市公司治理准则》第十条只能证明“具备条件不分红须说明原因”，不能直接推断“不具备条件时不披露原因”，保留未测量。
- `reg_a_017 C`：行政处罚时效是否存在“连续/继续状态”需要结合具体发现时点；现有案例不足以证明题干的反向命题，保留未测量。
- `reg_a_017 D`：“现金分红必须在年度审计报告出具前完成支付”在现有治理/披露文件中未找到对应要求，但也不足以据此判错，保留未测量。

## 限制

- 补充法规来自官方网页抓取；抽取可能遗漏附件/修订说明。
- `csrc_0271/0262` 是代表性案例，不确认与题目原始引用一致；`reg_a_016/017` 的结论依赖这些代理案例。
- 67/70 标注未独立复核；补充文本的 part 不是正式页码，引用时不能当作页码。
- 查询改写（`reg_a_014 A`、`reg_a_019 A`、`reg_a_020 D`、`reg_a_002 C`、跨集合若干事实）属于开发集调参；不能据此声称任意法规查询都能命中。
- 未评价最终答案正确率；未与其他模型或分块配置对比。

## 验证记录

```text
.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-launch.py
exit_code=0; scanned 136; indexed 136; failed 0; errors 0; chunks 6227; indexing_seconds 355.43

.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-twenty-eval.py
exit_code=0; measured_options 21; per_fact 21/21

.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-supplement-launch.py
exit_code=0; scanned 9; indexed 9; failed 0; errors 0; chunks 357; indexing_seconds 29.23

.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-supplement-labels-build.py
exit_code=0; measured 56; missing_anchors 0

.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-supplement-eval.py
exit_code=0; measured_options 35; per_fact 31/35 (part), 35/35 (fact)

.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-labels-v4-build.py
exit_code=0; measured 67

.\.venv\Scripts\python.exe -X utf8 .cache\regulatory-cross-eval.py
exit_code=0; options 11; per_fact 11/11; per_option 5/11; question 4/11; joined 4/11
```

索引、标注、分解表和评测 JSON 位于 Git 忽略的 `data/eval/`；未修改生产代码、配置、原索引或业务集合。

## 结论与下一步

- 法规类可测量选项从 21/70 提升到 **67/70**；逐事实事实覆盖 67/67，精确页/part 覆盖 63/67。
- 跨集合评测表明：同一题同时依赖 PDF 与补充文本时，按文档分别查事实仍能 11/11 命中；题干单次查询只有 4/11。
- 剩余 3 个选项是法律推理/缺失证据，不是检索失败；不建议为凑覆盖率强行标注。
- 下一步：五类（研究/财务/保险/合同/法规）汇总，统一口径为“逐事实事实覆盖 + 精确页/part 覆盖”，并明确各类已测量选项占比。
