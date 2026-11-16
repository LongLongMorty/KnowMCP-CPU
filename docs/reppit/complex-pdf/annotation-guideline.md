# blind-v2 标注规范（v1）

## 1. 目标

为 blind-v2 的 40 题 / 140 选项建立可复核、可仲裁的页级证据标注。标注只依据文档，不看模型输出，不看另一位标注人的结果。

## 2. 题目要求

- 五类各 8 题：4 multi（4 选项）、2 mcq（4 选项）、2 tf（2 选项）。
- 每题必须有唯一答案键：
  - multi：supported 集合即答案；
  - mcq：恰好 1 个 supported，其余 contradicted；
  - tf：A=正确/B=错误，恰好 1 个 supported。
- 不得出现：
  - 重复选项；
  - 一个题多个正确项但格式为 mcq/tf；
  - 依赖外部知识才能判断；
  - 证据页为空且无法人工核对的 OCR 题。
- 每类至少 2 个硬例：跨页、表格/计算、多文档、否定/缺失证据、OCR、条款冲突。

## 3. 选项状态

### supported

- 证据明确支持陈述。
- 关键数字、主体、时间、条件一致。
- 允许简单同义改写；不要求逐字复述。
- 计算题：证据数字能完成计算，且结果与选项一致。

### contradicted

- 证据明确反驳陈述。
- 典型情况：数字不同、主体不同、时间不同、否定关系相反、条件相反。
- 不能因为“证据没提到”就判 contradicted；那属于 insufficient。

### insufficient

- 证据缺失、只相关但不充分、无法判断。
- 不能猜测；不能用外部知识补全。
- 如果证据只覆盖陈述的一部分，判 insufficient。

## 4. 证据记录

每个选项必须记录：

```json
{
  "status": "supported|contradicted|insufficient",
  "evidence": [
    {"source": "文件名.pdf", "page": 12}
  ],
  "quote": "支持或反驳的原文片段（≤200字）",
  "note": "一句话说明数字/主体/否定关系"
}
```

- PDF 用 `page`（1-based）；补充法规 txt 用 `page` 表示 part。
- 一个选项可以有多个证据页，但至少 1 条直接证据。
- quote 必须是原文子串；计算题写算式。
- 禁止把标签页、题面、模型输出当证据。

## 5. 多选/单选/判断

- multi：逐选项独立判断；答案 = 所有 supported。
- mcq：必须只有 1 个 supported；若有 2 个，题目作废或改选项。
- tf：把题干陈述当整体判断；A=正确、B=错误。
- 否定题（“以下哪项不正确”）仍逐选项判断，答案规则由格式决定；出题时尽量避免歧义。

## 6. 计算题

- 必须能从证据数字直接算出。
- 记录算式和中间值。
- 四舍五入规则在题面写清；未写清则选项应避免临界差异。
- 多产品/多文档计算，证据页必须覆盖所有输入。

## 7. 独立标注流程

1. 5 题 pilot：A/B 独立标注，C 仲裁，校准口径。
2. 正式标注：A/B 独立完成 40 题，不交流。
3. 计算 Kappa：
   - 选项级三分类 Kappa；
   - 答案级一致率。
4. Kappa < 0.70：先修规范/重做 pilot，不进入冻结。
5. 分歧全部由 C 仲裁，记录仲裁理由。
6. 冻结后不再改标签；如需修改，升 blind-v3。

## 8. 复核清单

- [ ] 40 题、140 选项、五类各 8 题。
- [ ] 每类 4 multi / 2 mcq / 2 tf。
- [ ] 无重复选项、无歧义答案。
- [ ] 每个选项有 source/page/quote。
- [ ] 所有选项可测量。
- [ ] Kappa ≥0.70；分歧 100% 仲裁。
- [ ] 与 test/parity/blind-v1 无题干复用。
- [ ] 冻结前没有任何 reader 运行记录。

## 9. 冻结与版本

- blind-v2 只冻结一次；冻结后只读。
- 修改题目/标签/证据必须新建 blind-v3。
- 运行前用 lock 校验 SHA-256；不允许跑多次挑结果。

## 10. pilot 审计后补充（必须遵守）

1. **page 必须是 PDF 文件页/索引 metadata 的 page，不是报告印刷页码。**
   - 例如报告印刷“13”通常是 PDF 第14页；以 nnual_cmb_2025_report_part1.pdf 的 PDF 页为准。
   - 补充法规 txt 的 page 填 part（分块编号），不是 1。
2. **status 只能是 supported/contradicted/insufficient。**
   - 不能填 1、空字符串或其他值。
3. **quote 必须是所引 page 的原文子串。**
   - 表格事实：引用 PDF 中可抽取的原始行文本；不要自造 | ... | ... | 表格。
   - 不要用省略号拼接多个不连续片段。
   - 如果无法给出原文子串，改题或标 insufficient，不要勉强标。
4. **独立性检查通过前不算双人标注。**
   - B 文件的 nnotator 必须是 B，不能是 A。
   - 若 A/B 文本高度相似（quote/note 几乎一致），视为同一来源，不计 Kappa。
   - 同一 typo/同一格式错误同时出现，会触发独立性审计。
5. **pilot 未通过前不要进入 40 题。**

## 11. 表格题证据规范（补充）

很多财务/保险/合同题的事实来自表格，**不能要求必须写成连续散文 quote**。改为双轨证据：

### 散文/条款

`json
{"evidence_type":"prose","source":"...","page":14,"quote":"原文子串"}
`

### 表格

`json
{
  "evidence_type":"table",
  "source":"annual_cmb_2025_report_part1.pdf",
  "page":14,
  "table_name":"主要会计数据和财务指标",
  "row":"归属于本行股东的净利润",
  "column":"2025年",
  "value":"150,181百万元",
  "raw_text":"可选：PDF 中可抽取的原始行文本",
  "note":"单位换算/列名对应关系"
}
`

- 
ow、column、alue 必须在所引 page 可核对；
- 
aw_text 可选；有则必须是原文子串，便于程序校验；
- 表格 OCR 页加 "ocr_table": true；
- 计算题加 "formula":"..."，写清输入和结果。

### 审计规则

- prose：quote 必须精确子串；
- table：row/column/value 必须出现在所引 page；有 raw_text 则校验 raw_text；
- 不允许用 | ... | ... | 自造表格；
- 表格证据不因“quote 不是连续句子”而判失败，但必须能定位到行/列/值。

### pilot 处理

- r01、f01 等表格题按 table 证据补正；
- g01 的法规题仍用 prose，但 page 必须是 part57；
- B 仍需独立重做，不能复用 A 的 quote/note。
