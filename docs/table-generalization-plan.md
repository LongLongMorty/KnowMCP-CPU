# 表格解析泛化验证计划

## 背景

010/089/020/028 已经用于调参，属于 **dev**。它们的 0.952/0.955/0.920 不能当作泛化能力。

从这一版开始：

- **held-out 表只评估，不调参**；
- 发现的问题只记录，不针对单张表加规则；
- 报告按类别给结果，不只报一个平均 F1；
- 没把握时 **abstain**，而不是输出错网格。

## 集合划分

| 集合 | 表 | 用途 |
|---|---|---|
| dev | 010（合并日程）、089（合成网格）、020（预算）、028（课程表） | 调参、回归 |
| held-out batch 1 | 024（多级表头）、026（合并 Units 列） | 只评估 |
| held-out planned | 006/007/008（原生财报）、003/005（扫描）、084（UI）、030/033（表单） | 后续扩 |

`held_out.json` 在 `data/multimodal_table_recognition/generalization/` 下，记录 id、文件、类别、gold 路径、OCR scale；`frozen=true`。

## 类别与验收线

| 类别 | 目标 triplet F1 | 目标 coverage | 不达标时的动作 |
|---|---:|---:|---|
| 原生数字 PDF 财报 | ≥ 0.90 | ≥ 0.95 | 回退 `find_tables` / 文本层 |
| 干净图片表 | ≥ 0.85 | ≥ 0.90 | 降置信度，进复核 |
| 多级表头 | ≥ 0.80 | ≥ 0.85 | 只输出表头 + 原始行 |
| 合并单元格 | ≥ 0.80 | ≥ 0.85 | 标 `needs_review` |
| 扫描件 | ≥ 0.75 | ≥ 0.80 | OCR 置信度低则 abstain |
| UI / 不规则 | ≥ 0.60 | ≥ 0.70 | 默认 `needs_review` |

## 运行

```bash
python scripts/table_generalization_report.py
python scripts/table_generalization_report.py --json
```

manifest：`data/multimodal_table_recognition/generalization/held_out.json`；
gold：`data/multimodal_table_recognition/generalization_gold/`。

## 当前 held-out 基线（未调参）

| 表 | 类别 | gold | pred | strict F1 | cell F1 |
|---|---|---|---|---|---|
| 024 | multi_level_header | 9×7 | 9×8 | 0.000 | 0.102 |
| 026 | merged_column | 16×8 | 5×8 | 0.000 | 0.146 |

结论：**当前解析器在 clean held-out 表上不可用**。024 多识别了一列、表头/列路径全错；026 的行被压成 5 行（gold 16），合并 Units 列也没恢复。

这比 dev 的 0.920 更能说明真实水平。

## 纯 CPU 的局限

- 没有 VLM / table transformer，只有 OCR + 几何启发式；
- 多级表头、合并列、跨行文本、低质量扫描是硬边界；
- 正确产品口径是“自动解析 + 置信度 + 人工复核”，不是“什么表都能解析”。

## 下一步

1. **confidence / abstention**：`parse_grid` 返回置信度（策略一致性、单元格填充率、线/块覆盖率）；低于阈值 `table_grid=None` + `needs_review`。
2. **策略选择靠证据**：规则/线框/box 三者交叉验证，不一致时降置信度，而不是硬选。
3. **消融**：逐个关闭表特定启发式（`_drop_unit_row`、`_drop_year_row`、时间列 merge、长标签表头），看 held-out 增量；只保留有泛化收益的。
4. **扩 held-out**：先到 10 张，每类至少 2 张；再决定是否值得投入 CPU 表格模型。
