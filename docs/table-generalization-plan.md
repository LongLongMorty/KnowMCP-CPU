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

| 表 | 类别 | gold | pred | confidence | row_density | review | strict F1 | cell F1 |
|---|---|---|---|---|---|---|---|---|
| 024 | multi_level_header | 9×7 | 9×8 | 0.17 | 0.89 | True | 0.000 | 0.102 |
| 026 | merged_column | 16×8 | 5×8 | 0.88 | 0.31 | False | 0.000 | 0.146 |

结论：**当前解析器在 clean held-out 表上不可用**。024 多识别了一列、表头/列路径全错；026 的行被压成 5 行（gold 16），合并 Units 列也没恢复。

这比 dev 的 0.920 更能说明真实水平。

## confidence / abstention（第一版）

`parse_grid` 现在返回：

- `confidence`：OCR 覆盖率、表头填充率、策略维度一致性三者的**最小值**；
- `strategy`：`shaded` / `rule` / `box`；
- `needs_review`：`confidence < 0.75`。

结果：

- 024：confidence 0.17 → **正确 abstain**；
- 026：confidence 0.88 → **false positive**（F1 0）。原因是 rule 和 box 都犯了同一个“行合并”错误，维度一致性看不出问题。

dev 上：010 0.86（parsed）、020 1.00（parsed）、089 0.30（review）、028 0.42（review）。

**局限**：当前信号只能识别“表头缺失/策略分歧”，识别不了“行被合并”这类共同错误。

## 行密度实验（负结果）

`row_density = min(网格行数, OCR 文本带数) / max(...)`，只作为诊断字段，不进入 confidence：

| 表 | grid 行 | row_density | strict F1 | 判断 |
|---|---:|---:|---:|---|
| 010 | 9 | 0.36 | 0.952 | 好 |
| 020 | 7 | 0.41 | 0.920 | 好 |
| 028 | 9 | 0.53 | 0.390 | 差 |
| 089 | 19 | 0.79 | 0.955 | 好（合成） |
| 024 | 9 | 0.89 | 0.000 | 差（列/表头错） |
| 026 | 5 | 0.31 | 0.000 | 差（行合并） |

**没有阈值能分开好/坏**：

- 010/020 的卡片有多行文本，row_density 天然低；
- 024 的失败是列/表头，不是行合并，row_density 反而高；
- 026 的行合并 row_density 低，但 010/020 也低。

决定：**不把 row_density 接入 confidence**，只保留为诊断字段。要可靠 abstain，需要 CPU 表格结构模型，或接受“图片表默认进复核队列”的产品口径。

## 纯 CPU 的局限

- 没有 VLM / table transformer，只有 OCR + 几何启发式；
- 多级表头、合并列、跨行文本、低质量扫描是硬边界；
- 正确产品口径是“自动解析 + 置信度 + 人工复核”，不是“什么表都能解析”。

## profiles 与 general 基线

- `general`（默认）：只保留通用策略；
- `budget`：020 的表特定规则；`schedule`：010 的表特定规则。

| 表 | general | profile |
|---|---:|---:|
| 010 | 0.198 | 0.952（schedule） |
| 020 | 0.000 | 0.920（budget） |
| 028 | 0.390 | 0.390 |
| 089 | 0.955 | 0.955 |
| 024/026（held-out） | 0.000 | 0.000 |

**010/020 的高分只在 profile 下成立，不能当作泛化。**

## 2026-11-24 grid 恢复更新

- 020：`_drop_unit_row()` 不再误删“单位行 + 标题 + Revenue”整行；020 从 7×6 恢复为 8×6。
- 028：新增 `anchor` 策略，用表头列中心 + 第一列时间锚点重建；相邻重复课程合并 `rowspan`。028 从 9×5 恢复为 11×6。
- 010/089 仍分别走 `box`/`shaded`，指标不变。
- 当前 `structure_gold` 实测（TEDS-like 为 APTED 自定义树，不是标准 TEDS）：

| 表 | strategy | pred | TEDS-like | TEDS-Struct-like | Cell F1 |
|---|---|---|---:|---:|---:|
| 010 | box | 9×7 | 0.904 | 0.981 | 1.000 |
| 020 | box | 8×6 | 0.888 | 0.898 | 0.920 |
| 028 | anchor | 11×6 | 1.000 | 1.000 | 1.000 |
| 089 | shaded | 19×7 | 0.982 | 1.000 | 0.955 |

**held-out 泛化性**：024/026 仍失败。024 为 9×8（gold 9×7），Cell F1 0.102、TEDS-like 0.817、`needs_review=True`；026 为 5×8（gold 16×8），Cell F1 0、TEDS-like 0.340、`needs_review=False`（false positive）。本次 anchor/单位行修复只覆盖时间表和单位行，不解决多级表头/合并列。

## 下一步

1. ~~**confidence / abstention 第一版**~~：已完成；024 正确 abstain，026 是 false positive。
2. ~~**行密度信号**~~：实验为负（好/坏表重叠），不接入 confidence，只保留诊断字段。
3. ~~**策略选择靠证据**~~：已接入 anchor；仅当 rule/box 维度一致性 `<0.7` 且 anchor 同时增加行列时启用，010/089 不回归。
4. ~~**消融**~~：已完成；020/010 规则已 gated 到 `budget`/`schedule` profile，general 基线已报告。
5. **产品口径**：图片表默认 `needs_review`，除非日后再加 CPU 表格结构模型；原生 PDF 走 `find_tables`，不依赖这套启发式。
6. **扩 held-out**：先到 10 张，每类至少 2 张。
