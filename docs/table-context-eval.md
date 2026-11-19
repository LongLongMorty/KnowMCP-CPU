# 表格上下文绑定评测（Context Attachment）

表格的全局单位、币种、脚注通常在单元格之外。480/166 切分后，它们往往只落在
一个 chunk 里，后续 chunk 的数字就丢了量纲。

这一版先跑 `077.pdf`（Monster Beverage 合并资产负债表，单位 In Thousands）。

## Gold

```json
{
  "table_id": "077",
  "file": "077.pdf",
  "page": 1,
  "title": "CONSOLIDATED BALANCE SHEETS",
  "unit": "In Thousands",
  "currency": "USD",
  "currency_markers": ["USD"],
  "scale": 1000,
  "footnotes": [
    {"marker": "", "text": "See accompanying notes to consolidated financial statements.", "target": "table"}
  ]
}
```

`currency_markers` 故意不含 `$`：单元格里的美元符号是局部格式，不是表级币种声明。

## 指标

对表格所在页做 480/166 切分，统计每个 chunk 是否包含：

```text
unit_rate      含 unit 的 chunk / 总 chunk
currency_rate  含 currency_markers 的 chunk / 总 chunk
footnote_rate  含所有脚注的 chunk / 总 chunk
all_rate       三者都含的 chunk / 总 chunk
table_level    是否所有 chunk 都含三者
```

## 结果

| 表 | chunks | unit | currency | footnote | all |
|---|---:|---:|---:|---:|---:|
| 077 | 7 | 0.14 | 0.00 | 0.14 | 0.00 |
| 006（跨页） | 8 | 0.00 | 0.00 | 0.12 | 0.00 |
| 084（列级） | 5 | — | — | — | 0.20 |

两张表加 context header 后，三项都是 **1.00**。

```text
table=077  chunks=7
  baseline  unit=0.14 currency=0.00 footnote=0.14 all=0.00
  +header   unit=1.00 currency=1.00 footnote=1.00 all=1.00

table=006  chunks=8
  baseline  unit=0.00 currency=0.00 footnote=0.12 all=0.00
  +header   unit=1.00 currency=1.00 footnote=1.00 all=1.00
```

- 单位 `In Thousands` 只在第 1 个 chunk（1/7）。
- 脚注只在最后 1 个 chunk（1/7）。
- 币种 `USD` 在原文中没有显式声明（只有 `$`），所以 0/7。
- 三者同时出现的 chunk 为 0。

### 006：真正的跨页上下文

`006.pdf` 是坏账表（2 页），但单位“（除特别注明外，金额单位均为人民币元）”在**报表页 002.pdf** 上，而且 002 是扫描件、没有文本层；脚注在 006 第 2 页末尾。

- 单位：006 的 8 个 chunk 里 **0 个**包含“人民币元”。
- 脚注：只有最后 1 个 chunk 包含（0.12）。
- 三者同时出现：0。

gold 里用 `context_source` 记录单位来自 `002.pdf` 第 1 页：

```json
"pages": [1, 2],
"context_source": {"file": "002.pdf", "page": 1,
                   "note": "（除特别注明外，金额单位均为人民币元）"}
```

这说明只解析表格所在页是不够的：单位必须从报表页继承过来，脚注必须从末页回填到每个 chunk。

### 084：列级单位

084 的单位不是全局的，而是**列级**的：

```text
Density = g/m³
Viscosity = m²/s
Freezing point = °C
Price = $
```

OCR 只在第一行表头识别到这些单位，5 个 chunk 里每个单位只出现 1 次（0.20）；`all=0.20`。

加列级 context header 后：

```text
[表：Catalog of chemicals | 列单位：Density=g/m³；Viscosity=m²/s；Freezing point=°C；Price=$]
```

每个 chunk 都含全部列单位，`all=1.00`。

这一类不能用“整表 unit”解决，必须把单位绑定到**列路径**上；后续结构评测可以把
`column_units` 直接放进 `Grid` 的列元数据。

## 修复方式

在每个 chunk 前加一行合成的 context header：

```text
[表：CONSOLIDATED BALANCE SHEETS | 单位：In Thousands | 币种：USD | 注：See accompanying notes...]
```

加上后三项都是 7/7。

## 产品修复（已落地）

- `src/knowmcp/parsers/table_context.py`：`extract_table_context()` 识别单位 / 币种 /
  脚注 / 列级单位，`render_context_header()` 生成 header。
- `DocumentParser` / `ImageParser` 把 `table_context` 放进 `TextBlock.metadata`。
- `ChunkSplitter` 在每个 chunk 前重复 header，并把有效正文长度减去 header 长度，
  保证 header + 正文不超过 480。
- `DocumentParser` 维护 **company + report year** 的 document context store：
  002 报表页的“人民币元”会带到 006 附注页；同一公司名允许 OCR 一字之差
  （`SequenceMatcher` ≥ 0.85），避免 OCR 错字导致继承失败。
- `ocr/layout.py`：`filter_lines` 去掉 `⇩⇧⇅▲▼☑` 等 UI 符号，但保留 `$`（Price 列单位）。
- 配置：`PARSERS__INHERIT_TABLE_CONTEXT`（默认 `true`）。

产品链路实测（parser + 480/166 splitter）：

| 表 | 修复前 | 修复后 |
|---|---|---|
| 077 | unit 1/7、currency 0/7、footnote 1/7 | **25/25、25/25、25/25** |
| 006 | unit 0/8、footnote 1/8 | **unit 9/9**、footnote 5/9 |
| 084 | 箭头存在；列单位 1/5 | 箭头 0/8；Density/Price **8/8** |

006 的单位来自 002（扫描件，OCR 识别出“人民币元”），通过 company+year 的
document context store 继承到 006 的 9 个 chunk。脚注只挂在第 2 页的 5 个 chunk 上；
第 1 页本身没有脚注，不应强行回填。

## 运行

```bash
python scripts/table_context_eval.py \
  --gold data/multimodal_table_recognition/context_gold/077.json

python scripts/table_context_eval.py \
  --gold data/multimodal_table_recognition/context_gold/077.json --fix

python scripts/table_context_eval.py \
  --gold data/multimodal_table_recognition/context_gold/006.json --fix

python scripts/table_context_eval.py \
  --gold data/multimodal_table_recognition/context_gold/084.json --fix
```

## 下一步

1. ~~`006.pdf` 跨页上下文~~：已完成（产品链路 unit 9/9；脚注 5/9，只挂在有脚注的第 2 页）。
2. ~~`084.png` 列级单位~~：已完成（每个列单位 1/5；加 header 后 5/5）。
3. `010.png`：没有全局单位，但有“分钟/小时”这类行内单位，测行级上下文。
