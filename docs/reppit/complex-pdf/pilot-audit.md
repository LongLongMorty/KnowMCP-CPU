# pilot A/B 标注审计

## 结论

**pilot 未通过，不能进入 40 题。** 不是标签对错问题，而是独立性和格式校验未通过。

## 审计结果

- 18 个选项；17 个 status 合法，1 个非法：`pilot_g01 B` 在 A/B 都填了 `1`（应为 contradicted）。
- 合法项上 A/B 一致率 100%，Kappa=1.0；答案 5/5 一致。
- 但该 Kappa **不能采用**，因为独立性审计失败：
  - B 文件 `annotator` 字段是 `"A"`。
  - 18/18 条 quote 完全相同；16/18 条 note 完全相同。
  - quote 平均相似度 1.0，note 平均相似度 0.9918。
  - A/B 出现同一个非法 status `1`。
- quote 校验：36 次检查中 28 次失败。原因：
  - 表格 quote 是自造的 `| ... | ... |`，不是 PDF 原文子串；
  - 使用省略号拼接不连续片段；
  - PDF 页码用了印刷页码（如 13）而不是 PDF 页/索引 page（14）。
- 补充法规 `pilot_g01` 的 quote 在 part57，但 A/B 都填 page=1。

## 必须修正

1. **B 重新独立标注**
   - B 自己看题目和原文，不看 A 的文件；
   - `annotator` 填 `"B"`；
   - 不复用 A 的 quote/note 措辞。
2. **status 枚举**
   - 只能是 `supported / contradicted / insufficient`，不能填 `1`。
3. **page 规范**
   - PDF 用 PDF 页/索引 metadata page，不是印刷页码；
   - 补充法规 txt 用 part 编号。
4. **quote 规范**
   - 必须是所引 page 的原文子串；
   - 表格不要自造竖线行；引用可抽取的原始行；
   - 不要用省略号拼接。
5. 重新跑审计；通过后才计算 Kappa，再进入 40 题。

## 文件

- A：`data/eval/blind-v2/pilot/pilot_annotation_A.json`
- B：`data/eval/blind-v2/pilot/pilot_annotation_B.json`
- 审计：`data/eval/blind-v2/pilot/pilot_audit.json`
- 规范补充：`docs/reppit/complex-pdf/annotation-guideline.md`

## 说明

A 的标注可以作为参考，但 B 必须真正独立重做；如果 B 是另一个 AI，也要注明，并且仍需人工仲裁。否则 blind-v2 不能宣称独立双人标注。

## v2 更正后审计（当前）

- B 的 annotator 已改为 B。
- 18/18 status 合法；证据校验失败 0（prose + table 双轨）。
- A/B 一致率 100%，Kappa=1.0；答案 5/5 一致。
- quote 平均相似度 0.9261，15/18 条完全相同；note 平均相似度 0.5803，无完全相同 note。
- 页码已改为 PDF 页/part（如 CMB p14、strict_018 part57）。

### 结论

技术审计通过。剩余风险是 quote 重叠较高（同一原文句子可能自然相同），建议 C 对 5 题做一次快速确认，确认 A/B 独立后进入 40 题。

- 审计文件：data/eval/blind-v2/pilot/pilot_audit_v2.json
