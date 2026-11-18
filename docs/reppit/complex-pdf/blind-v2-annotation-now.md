# 现在要做什么：pilot 双人独立标注

## 当前检查点

blind-v2 的 40 题草稿已就绪，但**先不要标 40 题**。现在只做 5 题 pilot，校准 A/B 口径，算 Kappa。

## 给 A/B 的文件

只给以下三个：

1. `docs/reppit/complex-pdf/annotation-guideline.md`
2. `data/eval/blind-v2/pilot/pilot_questions.json`
3. 各自的空白模板：
   - `data/eval/blind-v2/pilot/pilot_annotation_A.json`
   - `data/eval/blind-v2/pilot/pilot_annotation_B.json`

不要给：

- `data/eval/blind-v2/internal/pilot_labels_draft.json`（内部草稿答案）
- 任何模型输出、reader 结果、对方标注
- 40 题答案/证据页

## A/B 怎么做

1. 读标注规范。
2. 对 pilot 5 题逐选项读原始文档。
3. 在各自模板里填：
   - `status`: supported / contradicted / insufficient
   - `evidence`: source + page
   - `quote`: 原文子串
   - `note`: 数字/主体/否定关系
4. 不交流、不看对方文件。
5. 完成后把 A/B 两个 JSON 交回。

## 谁做什么

- A：独立标注 5 题、18 选项。
- B：独立标注同一批，不看 A。
- C（你/同事）：只看分歧，仲裁；不参与首轮标注。
- 工程：计算选项级 Kappa、答案一致率、分歧清单。

## 通过标准

- Kappa ≥0.70：进入 40 题正式标注。
- Kappa <0.70：先修规范/重做 pilot，不进入 blind-v2 定稿。
- 所有分歧 100% 仲裁并记录理由。

## 现在不要做

- 不要跑 reader。
- 不要冻结 blind-v2。
- 不要根据 pilot 结果改 prompt/检索；pilot 只校准标注。
- 不要把内部 draft labels 给 A/B。

## 交回后

把 `pilot_annotation_A.json`、`pilot_annotation_B.json` 给我，我产出：

- Kappa 与答案一致率
- 逐选项分歧清单
- 需要改写的 pilot 题目/选项
- 是否进入 40 题正式标注的结论
