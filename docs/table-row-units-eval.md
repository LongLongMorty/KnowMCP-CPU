# 行内单位评测（010 分钟/小时）

`010.png` 的时间列是 `9:30-12:00` 这类区间，但问题问的是“复盘持续多少分钟”。单位不在表格里，需要从时间区间**推导**出来。

## Gold

`structure_gold/010.json` 增加 `row_units`：

```json
"row_units": [
  {"row": 2, "unit": "分钟", "duration": 150},
  {"row": 3, "unit": "分钟", "duration": 120},
  {"row": 4, "unit": "分钟", "duration": 210},
  {"row": 5, "unit": "分钟", "duration": 90},
  {"row": 6, "unit": "分钟", "duration": 120}
]
```

只覆盖有明确起止时间的 5 行；`21:30` 和 `22:00` 是单点时间，没有可推导的时长。

## 指标

对每一行，把该行所有单元格文本拼起来，检查是否同时包含：

- `duration`（如 `150`）
- `unit`（如 `分钟`）

```text
row_unit_rate = 命中行数 / gold 行数
```

## 结果

```text
table=010 rows=5
  baseline   0.000
  +annotate  1.000
    row 2: 150 min baseline=False annotated=True
    row 3: 120 min baseline=False annotated=True
    row 4: 210 min baseline=False annotated=True
    row 5:  90 min baseline=False annotated=True
    row 6: 120 min baseline=False annotated=True
```

对 gold 网格和 OCR baseline 网格（`010.merged.json`）结果相同：

- gold 时间格是 `9:30-12:00`，直接匹配区间；
- baseline 时间格是 `9:30\n12:00`（OCR 把起止时间拆成两行），用 `pair_times=True` 配对。

## 产品实现

`src/knowmcp/parsers/table_context.py` 的 `annotate_durations()`：

```python
annotate_durations("9:30-12:00")                 # -> "9:30-12:00（150 分钟）"
annotate_durations("9:30\n12:00", pair_times=True)  # -> "9:30\n12:00（150 分钟）"
annotate_durations("21:30", pair_times=True)     # -> 不变
```

- `DocumentParser` / `ImageParser` 对页面文本调用 `pair_times=False`：只处理显式区间（如 028 课程表的 `8:00-8:45`）。
- 010 的 OCR 文本把 `9:30` 和 `12:00` 拆成不同行，页面级不能安全配对；需要表格网格解析器对**时间单元格**调用 `pair_times=True`。
- 这个脚本用 baseline 网格证明了：网格一旦恢复出时间单元格，5/5 行都能带出时长。

## 运行

```bash
python scripts/table_row_units_eval.py \
  --gold data/multimodal_table_recognition/structure_gold/010.json \
  --pred data/multimodal_table_recognition/structure_pred/010.merged.json
```

## 下一步

1. 把 `pair_times=True` 接到真实表格网格解析器（当前 baseline 还是硬编码边界）。
2. 统一报告脚本：structure / context / continuation / noise / row-units 一条命令跑完。
