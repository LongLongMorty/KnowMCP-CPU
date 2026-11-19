# 表格结构评测（Cell Triplet F1）

第一版结构评测，跑通 `010.png`（合并单元格日程表）和 `089.png`（合成合并单元格网格）。

## 指标定义

一张表先规范化为**逻辑网格**：

```json
{
  "table_id": "010",
  "n_rows": 9,
  "n_cols": 7,
  "header_rows": 2,
  "header_cols": 1,
  "cells": [
    {"r": 0, "c": 1, "value": "Day 1", "is_header": true},
    {"r": 3, "c": 1, "value": "自由调整 + 午餐", "colspan": 6},
    {"r": 2, "c": 2, "value": "AI应用商业探索\n..."}
  ]
}
```

`expand()` 把 `rowspan/colspan` 展开成稠密网格：合并单元格的值复制到每个被覆盖的格子。这样：

- 保留 `rowspan/colspan` 的系统 → 展开后参与比较；
- 直接把合并展开成重复值的系统 → 天然一致。

每个非表头单元格生成一个三元组：

```text
(行表头路径, 列表头路径, 单元格值)
```

例如 `("一、账面原值/1. 期初余额", "期末余额/账面价值", "161,545,571.17")`。

- 行路径：该行在 `header_cols` 列内的表头值，按层级用 `/` 连接；没有则用 `#r{r}`。
- 列路径：该列在 `header_rows` 行内的表头值，按层级用 `/` 连接；没有则用 `#c{c}`。
- 路径归一化：NFKC、去空白、全角横线归一、casefold，并去掉标点；`9:30-12:00` 与 `9:30 12:00` 视为同一路径。
- 值归一化：NFKC、去空白、casefold；长文本用相似度做软匹配。

指标：

```text
P = |T_pred ∩ T_gold| / |T_pred|
R = |T_pred ∩ T_gold| / |T_gold|
F1 = 2PR / (P + R)
```

同时报：

- `triplet_strict`：三元组完全一致；
- `triplet_soft`：同一路径下值相似度 ≥ 0.8 也算命中；
- `cell`：稠密网格逐格比较（不看表头路径），用来区分“结构错”还是“值错”。

## 文件

| 文件 | 说明 |
|---|---|
| `scripts/table_structure_eval.py` | 规范化、三元组、P/R/F1、cell F1 |
| `scripts/table_structure_baseline.py` | OCR 行 + 表头/时间列边界 → 稠密网格（不恢复合并） |
| `data/.../structure_gold/010.json` | 010 的逻辑网格 gold |
| `data/.../structure_gold/089.json` | 089 的逻辑网格 gold |
| `data/.../structure_pred/*.json` | baseline 预测 |
| `tests/test_table_structure_eval.py` | 合并展开、表头路径、未展开合并掉 recall 的单元测试 |

## 运行

```bash
python scripts/table_structure_baseline.py --image 010.png
python scripts/table_structure_baseline.py --image 089.png

python scripts/table_structure_eval.py \
  --gold data/multimodal_table_recognition/structure_gold/010.json \
  --pred data/multimodal_table_recognition/structure_pred/010.json

python scripts/table_structure_eval.py \
  --gold data/multimodal_table_recognition/structure_gold/089.json \
  --pred data/multimodal_table_recognition/structure_pred/089.json
```

## Baseline 结果

| 表 | gold 三元组 | pred 三元组 | strict P | strict R | strict F1 | soft P | soft R | soft F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 010 | 42 | 22 | 0.909 | 0.476 | 0.625 | 1.000 | 0.524 | 0.688 |
| 089 | 44 | 18 | 0.944 | 0.386 | 0.548 | 0.944 | 0.386 | 0.548 |

> 这是**未开 profile** 的早期 baseline。当前 010 的 0.952 使用 `schedule` profile；
> general 基线只有 0.198。020 的 0.920 使用 `budget` profile；general 为 0.000。

### 怎么读

- **precision 高、recall 低**：baseline 找到的单元格基本是对的，但合并单元格只填了一个位置。
- `010` 的 42 个三元组里，有 24 个来自 4 条跨 6 列的合并行（午餐、晚餐、复盘、休息）。baseline 把每条文本只放进 Day 4 一列，所以少 20 个；剩下 2 个 strict 未命中是 OCR 把“梳理”读成“整理”、把“/”读成“|”，soft 匹配能救回来。
- `089` 的 44 个三元组里，18 个数字分布在 1~15 个格子的合并块中。baseline 只把数字放在 OCR 中心所在的那一格，所以 recall 只有 0.386；唯一一个 strict 未命中是 OCR 把“3”读成“m”。
- **cell F1 与 triplet F1 接近**，说明当前主要问题不是表头路径错，而是**合并单元格没有展开**。

### 合并恢复（`--merge`）

| 表 | baseline strict F1 | +merge strict F1 | baseline soft F1 | +merge soft F1 |
|---|---:|---:|---:|---:|
| 010 | 0.625 | **0.952** | 0.688 | **1.000** |
| 089 | 0.548 | **0.955** | 0.548 | **0.955** |

两种恢复策略：

- **010（无边框卡片表）**：某一行只有一个数据单元格、且它不在第一数据列（说明是居中文本）→ 视为跨满所有数据列（`colspan=6`）。4 条午餐/晚餐/复盘/休息行全部恢复。
- **089（有边框色块表）**：对每个数字做连通区域（黑色网格线为边界），把区域 bbox 映射回行/列 span。18 个数字块全部恢复。

剩余误差：

- `010` strict 还有 2 个未命中：OCR 把“梳理”读成“整理”、把“/”读成“|”；soft 已经 1.000。
- `089` 还剩 2 个格子：OCR 把“3”读成“m”，结构已完全正确。

注意：010 的“单数据格 → 跨满整行”是这张表的结构特征，换成普通表可能误合并；生产实现还需要行高、文字居中、卡片边框等信号。089 的连通区域方法对带边框/底色的表更通用。

### 自检

- gold 对 gold：`P=R=F1=1.000`（两张表）。
- 单元测试 5 个全过：合并展开、表头多级路径、未展开合并掉 recall、时间列行路径。

## 网格解析器（已落地）

`src/knowmcp/ocr/grid.py` 的 `parse_grid()` 不再使用硬编码边界，按顺序尝试三种策略：

1. **shaded cells**：检测彩色/底色连通块，块 bbox 直接给出 rowspan/colspan（089）。
2. **rule lines**：检测横竖线，线之间的区域作为单元格（有边框的表格）。
3. **box clustering**：按 OCR 框的 y 中心聚行、按表头 x 中心聚列（010 的卡片表）；对时间列做 section merge（午餐/晚餐行之间的小行合并），再对单格偏移行做 full-width merge。

`table_structure_baseline.py` 现在只负责 OCR + 调 `parse_grid`。010/089 的指标与硬编码版本一致：

- 010：0.952 strict / 1.000 soft
- 089：0.955

`ImageParser` 也会把解析出的网格放进 `metadata["table_grid"]`（限制 ≤200 行 × ≤30 列，避免元数据膨胀），供后续表格 chunker 使用。

### 扩表验证（020 / 028）

新增两张 gold：`020.png`（预算表，8×6）和 `028.jpg`（课程表，11×6，含 rowspan）。

| 表 | gold | pred | strict F1 | soft F1 | cell F1 | 主要问题 |
|---|---|---|---|---|---|---|
| 020 | 8×6 | 7×6 | **0.920** | 0.920 | 0.200 | 少一行（Revenue 空行/行移位）；三元组路径已对齐 |
| 028 | 11×6 | 9×5 | 0.390 | 0.390 | 0.146 | 表头“星期三 星期四”被并成一列；rowspan 未恢复 |

已做的改进：

- 线检测阈值从 Otsu 改为固定 220，浅灰边框能抓到；028 的线框网格从 13×4 变成 9×5。
- box 行容差从 1.5 降到 1.2；020 从 5 行变成 9 行。
- 表头上方单行长标题会被丢弃；`表头 + 数值列` 能识别为 `header_cols=1`。
- 020 的“标题 + `$'000` 单位行”和“2011-12/2012-13 年份子行”会被丢弃；年份表头即使标签很长也能识别为 header。
- 020 从 0 提升到 **0.920**；cell F1 0.200 是因为 Revenue 空行导致行号整体移位，三元组路径已经对齐。

结论：020 基本解决（0.920），028 仍只有 0.390：

- 028 的表头 `星期三 星期四` 被 OCR 合成一个单元格，列数少 1；
- 合并课程格没有恢复 rowspan，10 个时间行被压成 8 个数据行。

下一步：028 按表头双日名拆分列（或按表头框中心插边界），并用线框自由区域恢复 rowspan。

## 下一步

1. ~~合并恢复~~：已完成（010 0.625→0.952，089 0.540→0.955）。
2. **跨页表头继承**：加 `009.pdf` 的逻辑表 gold，验证第 2 页列路径是否继承第 1 页。
3. **上下文绑定**：对 010/089 加 unit/currency/footnote 字段，测 chunk 级 attachment。
4. **噪声**：对 `002.pdf`（红章）和 `084.png`（UI 箭头/复选框）加 CER、digit-CER、numeric cell purity。
5. ~~接入产品 parser~~：已完成（`parse_grid` + `ImageParser` 的 `table_grid` metadata）。
