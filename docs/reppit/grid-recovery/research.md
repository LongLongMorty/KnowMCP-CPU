# Research: grid 恢复改进（020 / 028）

> 只描述现状与已做的只读实验，不含修改建议。日期：2026-11-24。

## 结论摘要

- 当前 4 张表的 gold 评测：`010/089` 已可用；`020` 少 1 行，`028` 少 2 行、少 1 列。
- **020 的根因是 `_drop_unit_row()` 误删整行**：OCR 把 `$'000` 单位行、表标题和 `Revenue from Government` 聚成同一个视觉行；`_drop_unit_row()` 为了去掉单位行，把这一整行（含 Revenue）删掉，后续数据行整体上移，Cell F1 从可恢复的约 0.84 掉到 0.200。
- **028 的根因是 rule 线漏检**：图中周三/周四之间的竖线和第一节/第二节、第九节/第十节之间的横线颜色很浅（RGB 约 242/203），`_rule_grid()` 的二值化阈值和投影阈值没检测到，得到 9 行 × 5 列；gold 是 11 行 × 6 列。
- 028 的 OCR 本身已提供足够的锚点：表头 6 个列中心、10 个“第N节 + 时间”行锚点。用这些锚点重建并合并相邻重复课程单元格，原型达到 **11×6、Cell F1 1.000、TEDS-like 1.000**。
- 020 若保留被误删的行（只去掉单位单元格），原型达到 **8×6、Cell F1 0.836、TEDS-like 约 0.82–0.83**；行数恢复正确，但标题与 Revenue 仍可能在同一 cell。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| 单位行删除 | `src/knowmcp/ocr/grid.py:202-214` | `_drop_unit_row()` 命中“单位单元格占比 ≥80% 且首列文本 >10 字”时删除整行 |
| 年份行删除 | `src/knowmcp/ocr/grid.py:217-230` | `_drop_year_row()` 删除纯年份子表头 |
| rule grid | `src/knowmcp/ocr/grid.py:442-499` | 二值化 `<220`，水平/垂直投影阈值 `width/height * 0.2` |
| box grid | `src/knowmcp/ocr/grid.py:502-565` | 第一组 `>=3` 个框作为表头；行容差 `median(height)*1.2` |
| 策略选择 | `src/knowmcp/ocr/grid.py:612-670` | shaded → rule（`_usable` 通过）→ box；置信度取 coverage/header/agreement 最小值 |
| 预测生成 | `scripts/table_structure_baseline.py:54-72` | 当前 OCR + `parse_grid(merge=True, profile=...)` |
| gold/pred | `data/multimodal_table_recognition/structure_gold/`、`structure_pred/` | 010/020/028/089 的 gold 与 `.merged.json` 预测 |
| Cell F1 | `scripts/table_structure_eval.py:187-204` | 坐标感知 soft matching，阈值 0.8 |
| TEDS-like | 临时脚本 `table_teds_eval.py` | APTED 树 `table→tr→td→text`，不是标准 TEDS |

## 当前指标（gold 对比）

预测由当前代码重新生成：

```powershell
python scripts/table_structure_baseline.py --image 010.png --merge --profile schedule
python scripts/table_structure_baseline.py --image 020.png --merge --profile budget
python scripts/table_structure_baseline.py --image 028.jpg --merge --profile general
python scripts/table_structure_baseline.py --image 089.png --merge --profile general
```

| 表 | gold | pred | TEDS-like | TEDS-Struct-like | Cell F1 |
| --- | --- | --- | ---: | ---: | ---: |
| 010 | 9×7 | 9×7 | 0.904 | 0.981 | 1.000 |
| 020 | 8×6 | 7×6 | 0.854 | 0.857 | 0.200 |
| 028 | 11×6 | 9×5 | 0.400 | 0.425 | 0.146 |
| 089 | 19×7 | 19×7 | 0.982 | 1.000 | 0.955 |
| 均值 | | | 0.785 | 0.816 | 0.575 |

## 020 失败链路

OCR 行组（`row_tolerance=14.4`）：

```text
row 0  y=7.0-33.0    年份/Estimated/actual
row 1  y=58.0-111.0  S'000 ×5 + Program 1.1 + activity + Minister + Revenue from Government
row 2  y=128.5-142.0 Appropriations + 19,155 ... 18,906
...
row 7  y=264.0-264.5 2012-13 / 2011-12
row 8  y=282.0-282.5 129 + Average staffing level + 129
```

- `row 1` 同时包含单位行、表标题和 `Revenue from Government`。
- `_drop_unit_row()` 看到列 1..5 全是 `S'000/$'000`，且首列文本长度 >10，于是把 `row 1` 整行删除。
- 结果：`Revenue` 行消失，后续所有数据行上移；`020` 从 gold 的 8 行变成 7 行，Cell F1 0.200。
- 若只去掉单位单元格、保留首列文本，原型为 8×6、Cell F1 0.836、TEDS-like 0.820–0.831（取决于保留整段标题还是最后一行 `Revenue`）。

## 028 失败链路

### rule 线检测

`_rule_grid()` 检测到的边界：

```text
rule xs (6): [79.0, 327.0, 630.0, 932.5, 1538.0, 1841.0]   # 5 列
rule ys (10): [323, 463, 896, 1112, 1328.5, 1545, 1761, 1977.5, 2193.5, 2626.5]  # 9 行
```

- 缺少周三/周四之间的竖线（约 x=1236）：该线 RGB 约 `(203,241,246)`，与单元格背景接近；投影值约 510，低于 `height*0.2=543`。
- 缺少第一节/第二节之间（约 y=680）和第九节/第十节之间（约 y=2370）的横线：前者的投影约 254（低于 `width*0.2=384`），后者在采样行上几乎是 242 灰，投影为 0。
- 结果 rule grid 是 9×5；`_usable()` 仍通过（coverage 0.93），`parse_grid()` 选 rule，不选 box。

### OCR 锚点

同一张图的 OCR 已提供：

- 表头行（y≈390）6 个列中心：`时间/星期一/星期二/星期三/星期四/星期五`。
- 第一列 10 个“第N节 + 时间”锚点：y≈536、752、968、1185、1402、1619、1834、2051、2266、2484。
- 课程单元格在相邻两节重复（如第一节/第二节的 `windows...`、`大学生心理健康教育`、`网络设备及应用`），gold 用 `rowspan=2` 表达。

### 锚点原型结果

用“表头最大不同 x 中心数”选表头、第一列时间锚点定行、表头中心定列、相邻相同单元格合并 `rowspan` 的临时原型：

```text
pred 11×6, 28 cells
gold 11×6, 28 cells
Cell F1 1.000
Triplet strict 1.000
TEDS-like 1.000
TEDS-Struct-like 1.000
```

原型只改了临时脚本，未改 `src/`。

## 可复用的现有能力

- `_cluster()` / `_index_of()` / `_dense_cells()`：把 OCR line 分配到行列。
- `_box_grid()`：行聚类、列中心、`_header_rows()`、`_header_cols()`。
- `_rule_grid()`：规则线投影、`_dense_cells()`。
- `_grid_from_values()` / `_full_width_merge()`：从二维值构建 `TableGrid`，已有全宽合并。
- `table_structure_baseline.build_grid()`：当前 OCR + `parse_grid` 的标准入口。
- `table_structure_eval.evaluate()`：Cell F1 / Triplet F1。
- `apted`：TEDS-like 树编辑距离（当前仅装在 `.venv`，未进 requirements）。

## 测试与验证方式

- 当前预测与指标：

  ```powershell
  python scripts/table_structure_baseline.py --image 028.jpg --merge --profile general
  python scripts/table_eval_report.py --only structure
  python <临时目录>/table_teds_eval.py
  ```

- 现有 grid 单测：`tests/test_ocr_grid.py`，覆盖 shaded/rule/box 的合成行、header、merge、ImageParser metadata。
- 相关表格结构评测：`scripts/table_structure_eval.py`、`scripts/table_generalization_report.py`。
- 全量回归：`python -m pytest -q`（注意 `tests/test_index_interruption.py` 在当前 Windows 环境有既有 `disk I/O error`，与 grid 无关）。

## 未确认事项 / 风险

1. **020 的标题与 Revenue 如何切分**：保留整段首列文本、只保留最后一行，或按 y 位置切分，三者对 Cell F1/TEDS 有差异；需要确认 gold 对“表标题不算行”的语义。
2. **028 是否应使用锚点策略**：锚点对时间表很有效，但需要决定是新增第四种 strategy，还是只作为 rule 失败时的 fallback。
3. **rule 线阈值是否应全局降低**：降低二值化/投影阈值可能改善 028，但也可能把浅色单元格边界误判为表格线；需要看其他表回归。
4. **rowspan 合并的通用性**：相邻相同值合并 `rowspan=2` 对 028 正确；对普通重复值表格可能过度合并，需要限定在“时间/节次”表或增加条件。
5. **profile 归属**：028 当前跑 `general`；锚点策略是否只对 schedule-like 表生效，还是对所有检测到时间列的表生效。
6. **TEDS-like 口径**：当前 TEDS-like 是 APTED 自定义树，不是标准 TEDS；OCRLite 报告的 TEDS-like 以当前输出为 reference，不能直接与本次 gold 口径比较。
7. **gold 质量**：028 gold 使用 `rowspan=2` 表示重复课程；如果预测展开成两行，Cell F1 仍可能为 1.0，但 TEDS 会下降，需要明确评价口径。

## 实现后实测（2026-11-24）

已按方案 B 实现：`_drop_unit_row()` 保留最后一行、`_header_rows()` 按单行长度判断多行表头、新增 `_anchor_grid()`，并在 rule/box 维度冲突时优先 anchor。

| 表 | strategy | gold | pred | TEDS-like | TEDS-Struct-like | Cell F1 |
| --- | --- | --- | --- | ---: | ---: | ---: |
| 010 | box | 9×7 | 9×7 | 0.904 | 0.981 | 1.000 |
| 020 | box | 8×6 | 8×6 | 0.888 | 0.898 | 0.920 |
| 028 | anchor | 11×6 | 11×6 | 1.000 | 1.000 | 1.000 |
| 089 | shaded | 19×7 | 19×7 | 0.982 | 1.000 | 0.955 |
| 均值 | | | | 0.944 | 0.970 | 0.969 |

028 的 `anchor` 选择条件：rule 与 box 维度一致性 `<0.7`，且 anchor 同时增加行数和列数；010 的 anchor 为 11×12/Cell 0，因此不启用。全量回归（排除两个既有环境失败文件）为 `469 passed, 3 skipped`。

## 泛化性：held-out 024/026（未调参）

024/026 是冻结的 held-out 批次，未参与本次 grid 调整。用当前代码重新跑：

| 表 | strategy | confidence | review | gold | pred | cells | Cell F1 | Triplet F1 | TEDS-like | TEDS-Struct |
| --- | --- | ---: | --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| 024 多级表头 | rule | 0.167 | True | 9×7 | 9×8 | 56/58 | 0.102 | 0.000 | 0.817 | 0.765 |
| 026 合并列 | box | 0.792 | False | 16×8 | 5×8 | 34/65 | 0.000 | 0.000 | 0.340 | 0.390 |

结论：

- 本次改动只解决了 dev 表里的 **单位行误删** 和 **浅色线/时间表** 两类问题，没有泛化到多级表头/合并列。
- 024 被 `needs_review=True` 正确拦住；026 仍是 **false positive**（`needs_review=False`、Cell F1 0）。
- 4 张 dev 的均值（TEDS-like 0.944 / Cell F1 0.969）不能代表泛化；held-out 仍然不可用。
- 若继续追求通用表格结构，需要单独处理多级表头/合并列，不能只靠时间锚点和单位行修复。

## 无 gold 鲁棒性 smoke（66 张图片）

共享一个 `RapidOcrEngine`，逐张 `build_grid(merge=True)`，结果写入
`C:\Users\Legion Y9000P IAX10H\AppData\Local\Temp\opencode\grid_smoke_results.jsonl`。

| 指标 | 结果 |
| --- | ---: |
| 图片数 | 66 |
| 成功产出 grid | 63 |
| 无 grid | 3（053.jpg、078.png、080.png） |
| 异常/崩溃 | 0 |
| strategy | box 27 / rule 28 / shaded 7 / anchor 1 |
| needs_review | 50 / 63（79%） |
| 耗时 | 中位 9.99s，p95 318.9s，max 2126.1s，累计 5886.7s |

可疑尺寸包括 `40x1`、`23x3`、`13x2`、`1x9`、`1x10`，说明无 gold 图片里仍有明显的过度/不足切分。

### 性能根因（明确 bug）

`_shaded_grid()` 先做连通域标记，然后对每个 label 执行一次全图 `np.where(labels == index)`：

```python
labels, count = ndimage.label(colored)
for index in range(1, count + 1):
    ys, xs = np.where(labels == index)   # O(组件数 × 像素)
```

噪声/印章图片会产生大量彩色小连通域：

| 图片 | 彩色组件 | >=200px | 耗时 |
| --- | ---: | ---: | ---: |
| 051.jpg | 29,325 | 0 | 2126.1s |
| 091.png | 4,939 | 0 | 1102.6s |
| 057.jpg | 30,126 | 357 | 894.3s |
| 084.png | 18,581 | 11 | 318.9s |
| 085.png | 17,349 | 2 | 295.0s |

`find_objects` 原型（`ndimage.find_objects` + `np.bincount` 过滤）对同一批图的 shading 阶段耗时：

```text
051 0.047s / 091 0.014s / 057 0.129s / 084 0.076s / 085 0.072s
```

这是下一轮最值得先修的性能问题：它不改变 grid 结果，但能把 66 张 smoke 的累计耗时从约 98 分钟降到分钟级。

### 修复后（`bincount + find_objects`）

- 66 张 smoke 的 `status/n_rows/n_cols/strategy/confidence/needs_review/cells` **逐项 0 差异**。
- 累计耗时：**5886.7s → 388.7s（约 15×）**。
- median：**9.99s → 5.02s**；max：**2126.1s → 17.78s**。
- 051.jpg 从 2126s 降到 6.6s；091.png 从 1102s 降到 2.9s；057.jpg 从 894s 降到 9.5s。
- 最终回归：`476 passed, 3 skipped`（仅排除既有 `test_index_interruption`）。
