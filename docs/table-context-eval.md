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

```text
table=077  chunks=7
  baseline  unit=0.14 currency=0.00 footnote=0.14 all=0.00
  +header   unit=1.00 currency=1.00 footnote=1.00 all=1.00
```

- 单位 `In Thousands` 只在第 1 个 chunk（1/7）。
- 脚注只在最后 1 个 chunk（1/7）。
- 币种 `USD` 在原文中没有显式声明（只有 `$`），所以 0/7。
- 三者同时出现的 chunk 为 0。

## 修复方式

在每个 chunk 前加一行合成的 context header：

```text
[表：CONSOLIDATED BALANCE SHEETS | 单位：In Thousands | 币种：USD | 注：See accompanying notes...]
```

加上后三项都是 7/7。产品实现时建议把这段放在 **metadata** 或检索时渲染的前缀里，
不要计入 480 字的分块预算，否则会挤压正文。

## 运行

```bash
python scripts/table_context_eval.py \
  --gold data/multimodal_table_recognition/context_gold/077.json

python scripts/table_context_eval.py \
  --gold data/multimodal_table_recognition/context_gold/077.json --fix
```

## 下一步

1. `006.pdf`：单位在报表页（002），表格在附注页，测**跨页上下文继承**。
2. `010.png`：没有全局单位，但有“分钟/小时”这类行内单位，测行级上下文。
3. `084.png`：单位是**列级**的（kg / L / g/m³ / m²/s），需要绑定到列路径，而不是整表。
