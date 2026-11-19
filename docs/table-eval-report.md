# 表格评测总报告

一条命令跑完五套表格评测：

```bash
python scripts/table_eval_report.py
```

| suite | 内容 | 表 |
|---|---|---|
| `structure` | Cell Triplet F1（严格/软匹配 + cell F1） | 010, 089 |
| `context` | chunk 级 unit/currency/footnote/列单位绑定 | 077, 006, 084 |
| `continuation` | 跨页表身份、行号连续、合并列填充 | 009 |
| `noise` | 数值准确率、数字 CER、UI 噪声 | 002, 084 |
| `row_units` | 时间区间 → 分钟/小时 | 010 |

## 示例输出

```text
[structure] Cell Triplet F1
table  profile   strict P  strict R  strict F1  soft F1  cell F1
010    schedule     0.952     0.952      0.952    1.000    1.000
089    general      0.955     0.955      0.955    0.955    0.955
020    budget       1.000     0.852      0.920    0.920    0.200
028    general      0.471     0.333      0.390    0.390    0.146

[context] chunk-level attachment (baseline/fixed)
table  chunks  unit          currency      footnote      columns       all
077         7  0.143/1.000   0.000/1.000   0.143/1.000   -             0.000/1.000
006         8  0.000/1.000   0.000/1.000   0.125/1.000   -             0.000/1.000
084         5  -             -             -             0.200/1.000   0.200/1.000

[continuation] cross-page table
table  pages  tables(base/fixed)  section_fill(base/fixed)  row_continuity(fixed)
009        8       8/1       0.153/1.000          True

[noise] OCR values and UI noise
table  values   exact  mean CER  purity  noise tokens  header noise
002    18/19   0.947  0.0175    1.000     0/117   0
084    24/24   1.000  0.0000    1.000     1/252   1

[row_units] time-range durations
table  rows  baseline  annotated
010       5  0.000     1.000
```

## 选项

```bash
# 只跑不涉及 OCR 的套件
python scripts/table_eval_report.py --only structure,continuation,row_units

# 机器可读
python scripts/table_eval_report.py --json
```

## 说明

- 结构套件已扩到 4 张表：010/089 通过（0.952/0.955），020 提升到 0.920，
  028 为 0.390；扩表暴露的是解析器泛化问题，不是指标问题，详见 `table-structure-eval.md`。
- gold / pred JSON 在 `data/multimodal_table_recognition/` 下（`data/` 已 gitignore）；
  缺失的套件会打印 `skipped`，不会中断。
- `context` 的 `fixed` 是**合成 context header** 的结果；产品实现里
  `ChunkSplitter` 会把同一个 header 重复到每个 chunk。006 的产品链路结果
  （unit 9/9）见 `table-context-eval.md`。
- `noise` 会跑 RapidOCR（002 渲染 200 dpi、084 原图），耗时较长；
  只关心结构时用 `--only` 跳过。
- `--dataset` 只影响 gold/pred 的查找路径；源文件仍从默认 dataset 读取。
