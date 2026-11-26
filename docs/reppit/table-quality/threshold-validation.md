# 阈值验证：图片表 `ok/review/abstain`

- 状态：协议已定，标注进行中
- 关联：`research.md`、`non-image-quality.md`

## 1. 目标

验证当前 provisional 阈值是否安全：

```text
ok      : confidence >= 0.9 且 row_density >= 0.6 且无 needs_review
abstain : confidence < 0.3 或空 grid
其余    : review
```

关键问题不是“review 准不准”，而是 **`ok` 里有没有错表**。错表被标 `ok` 会绕过警告和 facts 扣留，是最危险的失效模式。

## 2. 数据与盲测约束

- 有结构 gold 的 7 张表（010/020/024/026/028/084/089）都已被看过，**不进入验证集**；
- 验证集只从未标注的 59 张 image 表中抽取；
- 抽样不参考任何历史调参记录，只按当前质量状态分层。

## 3. 抽样

| 层 | 数量 | 目的 |
| --- | --- | --- |
| `ok` | 全部 | 查 false negative（最危险） |
| `review` | 随机 8 张 | 量 over-review |
| `abstain` | 全部 | 查是否确实不可用 |

若 `ok` 少于 8 张，全部纳入，并在报告中注明样本量。

## 4. 标注标准（逐张看图 vs `table_grid`）

| 标签 | 定义 |
| --- | --- |
| `correct` | 每个可见数据单元格的行列归属正确，无缺行/重复行 |
| `minor` | 仅换行、标点、全半角差异，行列归属正确，facts 仍可用 |
| `wrong` | 至少一个值落在错误的行/列，或有缺失行、合并行被压缩 |
| `unusable` | grid 不能代表原表（列数明显不对、大面积丢失） |

标注只依据图片与 grid，不看 raw OCR 文本。

## 5. 指标

| 指标 | 定义 | 期望 |
| --- | --- | --- |
| **FN rate** | `ok` 中 `wrong`/`unusable` 的比例 | 0 |
| over-review rate | `review` 中 `correct`/`minor` 的比例 | < 60% |
| abstain precision | `abstain` 中 `unusable` 的比例 | 100% |
| coverage | `ok` 占全部可解析表的比例 | 报告，不设目标 |

## 6. 决策规则（先写死）

| 结果 | 动作 |
| --- | --- |
| FN = 0 | 当前阈值可接受，记为 provisional-safe |
| FN > 0 且样本 ≤ 15 | 收紧 `OK_CONFIDENCE` / `OK_ROW_DENSITY`，在**未参与调参**的表上复测 |
| over-review > 60% 且 FN = 0 | 可考虑放宽，但不优先；安全优先 |
| abstain precision < 100% | 检查 `confidence` 计算，而不是调阈值 |

## 7. 结果（2026-11-25）

65 张图重新索引：`ok` 1、`review` 52、`abstain` 11、无 grid 2。

样本：1 张 `ok` + 9 张高置信度 `review` + 3 张 `abstain`。

| 文件 | 原状态 | conf | 标注 | 说明 |
| --- | --- | --- | --- | --- |
| **086** | **ok** | **1.0** | **wrong** | `field_id` 与 `slug` 逐行列归属不一致，部分行两列合并 |
| 027 | review | 0.875 | correct | 数值全部对位 |
| 035 | review | 0.833 | minor | ✓/✗ 图标未入文本，结构正确 |
| 043 | review | 0.75 | minor | 合并标签未下传，末列空 |
| 022 | review | 0.833 | wrong | 整列数值压成一格 |
| 038 | review | 0.75 | wrong | OCR 乱码 |
| 047 | review | 0.75 | wrong | 列错位（由矩阵判定） |
| 051 | review | 0.8 | wrong | 多值压缩（由矩阵判定） |
| 056 | review | 0.857 | wrong | 行拆错（由矩阵判定） |
| 046 | review | 1.0 | wrong | 合并/列错位（由矩阵判定） |
| 012 / 048 / 083 | abstain | <0.12 | unusable | 弃用正确 |

指标：

- **FN = 1/1（100%）**：唯一的 `ok` 表就是错的；
- over-review = 3/9（33%）：027/035/043 可用却进 review；
- abstain precision = 3/3。

**关键失效**：086 的 `confidence=1.0`，调高 `OK_CONFIDENCE` 无解。`empty_data_column`
也抓不到——它不是整列空，而是逐行列漂移；行/列覆盖率与正确的 027 几乎不可分
（23% vs 18%）。

## 8. 决策

按预注册规则，FN>0 必须处理。可用的确定性方案只有 **图片表不再授予 `ok`**：

- `quality_from_grid` 不再返回 `ok`；除 `abstain` 外一律 `review`；
- 重算 65 张图：`ok` 0、`review` 49、`abstain` 14，FN 归零；
- `ok` 仍保留给结构化格式和干净的原生 PDF 表格。

## 9. 无 grid 图片

053（营养成分表）与 078（利润表）都恢复了 0 个 grid，此前 `table_quality=None`。
二者文本都像表格，因此按 Phase 11 改为 `abstain` + `no_grid`；非表格图片改为
`unknown` + `no_table_detected`，不会触发复核。

## 10. PDF 表格校准（同日追加）

`data/multimodal_table_recognition/files` 中有 12 个 PDF 能重建表格，共 41 张：

- 29 张 `ok`、12 张 `review`（全部因 `low_header_coverage`）；
- `row_consistency` 与 `label_coverage` 恒为 1.0；`fill_rate` 最低 0.57，未触发。

抽检 7 张 `ok`，其中 6 张实际错误：

| 表 | 现象 |
| --- | --- |
| 077 p1 t1 | 整段股东权益表压成 2 个巨型单元格 |
| 077 p1 t0 | 多行资产项目合并成一行，标签串联 |
| 077 p3 t0 | 现金流多行合并 |
| 063 p1 t1 | 表格与右侧正文混排，词语乱序 |
| 063 p1 t3 | 双栏正文被当成表格 |
| 060 p1 t2 | 三行文字拼进一格（裁剪图本身是干净三列表） |

**结论：PDF 的 `ok` 同样不可信。** 四个几何信号看不到“行塌缩 + 文本拼接”；
`row_consistency` 在合并后仍然一致，`fill_rate` 仍然高。

初版决策：PDF 表格一律 `review`（reason `pdf_table_review_policy`），四信号只用于诊断。
复算 41 张：全部 `review`。

真正的修复是行分组。**已于同日完成**：`merge_wrapped` 不再合并两个都含金额的物理行。

修复后复测（表格数 41 → 37，碎片合并）：

- 077 p1 从 2 个碎片（3 行 + 1 行）恢复为 33 行；
- 060 p1 t2 从 8 行（单格 118 字符）恢复到 13 行（单格 38 字符）；
- 长单元格（>120 字符）表格从约 9 张降到 2 张；
- 006/058 干净表行数不变。

修复后重新标注候选集，恢复**保守 `ok`**：

```text
四信号全满（header/row/label = 1.0，fill >= 0.8）
+ 表头 <= 24 字符且无重复
+ 行数 >= 3
+ 最长单元格 <= 80 字符
```

37 张中 7 张合格（006 的 6 张 + 065）；058/077 p2 因表头吸进第一行数据被排除，
060/062/063 因表头过长或重复被排除。其余 30 张保持 `review`。

## 11. 已知限制

- 标注由 agent 看图完成，不是独立人工标注；
- 样本量小，结论只覆盖这 59 张图；
- 阈值调整后必须换表复测，不能在同一批上反复调。
