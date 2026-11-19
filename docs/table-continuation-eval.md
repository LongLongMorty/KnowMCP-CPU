# 跨页表格连续性评测（Table Continuation）

`009.pdf` 是一张 **98 行、跨 8 页**的表。表头在每一页都重复，所以它不是“表头只在第 1 页”的继承测试；真正要测的是：

- 8 页是否合并成**一张逻辑表**；
- 行号是否跨页连续；
- 第一列的合并分类（第一类……第十类）是否被 forward-fill 到每一行。

## Gold

```json
{
  "table_id": "009",
  "file": "009.pdf",
  "pages": [1, 2, 3, 4, 5, 6, 7, 8],
  "header": ["", "序号", "公司名称", "业务及AI创新点"],
  "n_data_rows": 98,
  "seq_range": [1, 98],
  "n_sections": 10
}
```

## 指标

```text
tables               逻辑表数量（baseline 每页一张 = 8，merge 后 = 1）
rows                 数据行数（应为 98）
row_index_continuity 行号是否跨页连续
section_fill_rate    第一列分类标签非空的行 / 总行
seq_continuity       序号列是否 1..98 连续
header_pages         表头与 gold 匹配的页数
```

## 结果

```text
table=009 pages=8
  baseline  tables=8 rows=98 row_continuity=False section_fill=0.153 seq_continuity=True header_pages=8
  +merge    tables=1 rows=98 row_continuity=True  section_fill=1.000 seq_continuity=True header_pages=8
```

- **baseline**：`find_tables` 每页返回一张表，共 8 张；98 行都在，但被切成 8 段，行号每页重置；第一列只有每页第一行有分类标签，`section_fill=0.153`。
- **+merge**：合并 8 页、丢掉 7 个重复表头、forward-fill 第一列，得到 1 张表、98 行、`section_fill=1.000`。
- `seq_continuity=True` 说明源数据本身是连续的，问题只在“是否合并成一张表”。

## 运行

```bash
python scripts/table_continuation_eval.py \
  --gold data/multimodal_table_recognition/continuation_gold/009.json

python scripts/table_continuation_eval.py \
  --gold data/multimodal_table_recognition/continuation_gold/009.json --fix
```

## 与 006 的区别

- `006.pdf`：表头只在第 1 页（第 2 页是期初余额段），测的是**表头继承**，在 `table-context-eval.md` 里。
- `009.pdf`：表头每页重复，测的是**表身份、行号连续、合并列填充**。

两者都通过后，才算覆盖了“跨页表”的主要失败模式。

## 下一步

1. 噪声：`002.pdf`（红章）、`084.png`（UI 箭头/复选框）的 CER / digit-CER / numeric cell purity。
2. 把 010 的“单数据格偏移 → 跨满整行”换成通用信号（行高、文字居中、边框）。
3. 把这三套指标接到产品 parser 的真实输出上，而不是硬编码边界。
