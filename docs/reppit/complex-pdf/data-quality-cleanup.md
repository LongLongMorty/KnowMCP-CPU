# 数据质量清理（regression-v2）

## 范围

从 `regression-v1` 复制并清理为 `regression-v2`，**不修改 v1**。

- 可测量选项：**309**
- 有效选项总量：**356**（原 360，去掉 `ins_a_003` 的 4 个选项）
- 可测量题：95（`ins_a_003` 本来就没有可测量选项，所以不影响 split/parity）
- 非 excluded 选项的 status/evidence 与 v1 完全一致（diff=0）。

## 1. `ins_a_003`：排除

原题选项：

- A/B/C 文本完全相同；
- D“无法确定，因众安免赔额和复发类型未知”与题设已给出的“免赔额 0 / 形态学复发”矛盾。

处理：

- `excluded=true`；
- `quality_flags=["duplicate_option_text","ambiguous_question"]`；
- 保留原始题与标注供审计，不进入 E3/E4 统计；
- 该题不在 95 个可测量题和 split 中，所以 test/parity 不变。

## 2. 合同 OCR-only 封面：标记，保留测量

| qid | 选项 | 证据页 | 处理 |
| --- | --- | --- | --- |
| `fc_a_004` | B | `text13.pdf p1` | `ocr_only_cover` |
| `fc_a_008` | D | `text03_part1.pdf p1` | `ocr_only_cover` |
| `fc_a_015` | A | `text03_part1.pdf p1` | `ocr_only_cover` |

说明：PDF 文本层为空，但索引中有 OCR 文本；证据仍可测量，引用时必须使用 OCR 文本。已在 labels 中加 `quality_flags` 和 `review_note`。

## 3. 法规代理案例：标记，保留测量

| 来源 | 使用位置 | 状态 | 处理 |
| --- | --- | --- | --- |
| `csrc_0271_会计师事务所行政处罚_天健.txt` | `reg_a_016 C/D` | proxy | 标 `proxy_case` |
| `csrc_0262_行政处罚时效_奇信股份.txt` | 当前已测量选项未使用 | proxy unused | 记录在 `data_quality` |
| `csrc_0377_市场禁入决定书_朱要文.txt` | `reg_a_019 B/D` | verified | 标 `verified_case` |

`reg_a_016` 保留测量，但报告时按 `proxy_case` 注明来源代表性，不与已核验案例混在一起下结论。

## 4. 校验

```text
v2 measured/total 309/356
ins excluded True ['duplicate_option_text','ambiguous_question']
ocr flags fc_a_004 B, fc_a_008 D, fc_a_015 A
proxy flags reg_a_016 C/D, reg_a_019 B/D
status/evidence diffs outside ins_a_003 = 0
```

## 5. 影响

- split/parity 的 qid 与哈希不变；现有证据包仍可用。
- E3/E4 的评估应读取 `regression-v2` labels/questions。
- 机械指标仍为 309 可测量选项；`ins_a_003` 不再进入任何分母。
- 合同 OCR 与法规代理案例的结论需带 flag 报告，不能和干净样本混合宣称。

## 6. 文件

- `data/eval/regression-v2/`
- `docs/reppit/complex-pdf/regression-v2-manifest.json`
- labels 内 `data_quality`、`quality_flags`、`review_note`
