# 多模态表格基准（multimodal_table_recognition）

`data/multimodal_table_recognition/` 是一份表格理解题库：908 题、90 个文件，
覆盖原生 PDF 表格、扫描件、网页/UI 截图、信息图、合并单元格和英文财报。

原始 `tests.xlsx` 只有题目、没有答案。本目录的三个脚本把它变成**可校验、
可评分**的 JSONL 基准，并给出 101 题的 pilot 答案。

## 数据流

```bash
# 1. 清洗 + 导出（不修改 tests.xlsx）
python scripts/table_bench_prepare.py

# 2. 生成 101 题 pilot 答案（草稿）
python scripts/table_bench_pilot_answers.py

# 3. 评分
python scripts/table_bench_score.py \
  --gold data/multimodal_table_recognition/answers.pilot.jsonl \
  --pred data/multimodal_table_recognition/predictions.jsonl
```

输出：

| 文件 | 说明 |
|---|---|
| `questions.jsonl` | 908 条题目，`answer=null` |
| `files_manifest.json` | 每个文件的 sha1 / 大小 / 页数 / 文本字符数 / `source_type` |
| `prepare_report.json` | 自动修复项、重复文件、未使用文件 |
| `answers.pilot.jsonl` | 101 条 pilot 答案（草稿） |

## 清洗规则

`table_bench_prepare.py` 只读 `tests.xlsx`，写出新文件，自动处理：

- `58.pdf` / `59.pdf` / `0060.pdf` → `058.pdf` / `059.pdf` / `060.pdf`（21 题）
- `id=63` 的 `question_type` 列误填了题干 → 改为 `extract`
- `010.png` 与 `056.png` 字节相同 → 在 `notes` 标记 same content
- 按文本层字符数判定 `source_type`：
  - `native_pdf`：`text_chars > 200 × pages`
  - `scanned_pdf`：PDF 但文本层不足
  - `image`：png / jpg / webp

清洗后：native 220 题、scanned 20 题、image 668 题。

## 答案结构

每条答案记录：

```json
{
  "id": 6,
  "file": "002.pdf",
  "source_type": "scanned_pdf",
  "question_type": "extract",
  "question": "长期股权投资本期末金额是多少",
  "answer_format": "number",
  "answer": {
    "value": 18945194.71,
    "unit": "元",
    "period": "期末",
    "raw": "18,945,194.71"
  },
  "answerable": true,
  "confidence": "high",
  "annotator": "agent:draft",
  "evidence": {"page": 1, "row": "长期股权投资", "col": "期末余额", "cell": "18,945,194.71"},
  "notes": ""
}
```

按 `answer_format` 分四种形状：

| 格式 | `answer` |
|---|---|
| `number` | `{"value": 18945194.71, "unit": "元", "period": "期末"}` |
| `string` | `{"value": "..."}` |
| `json_array` | `{"items": [160112139.83, 180032578.58], "unit": "元", "order": "question"}` |
| `json`（结构题） | `{"header_rows": [["账龄", "期末余额", "期初余额"]], "rows": [["1年以内"], ["1-2年"]]}` |

不可作答时：

```json
{"answer": {"value": null}, "answerable": false, "notes": "可见表中没有该行"}
```

## 评分规则

`table_bench_score.py`：

- **number**：去千分位、货币符号、百分号，支持 `(123)` 负数；两侧都有 `unit`
  时按单位换算；默认绝对容差 `0.01`，相对容差 `0`（金融表按分，避免大数上
  的相对容差放过错误）。
- **string**：NFKC、全角横线归一、去空白、casefold 后精确匹配。
- **json_array**：按题干顺序逐项比较；`--unordered` 可放宽顺序。
- **json（结构）**：`header_rows + rows` 的 cell-level F1；F1 = 1 记为正确，
  同时输出平均 F1。
- **unanswerable**：只接受 `null` / `""` / `NOT_FOUND`；乱答记为错误。

## 101 题 pilot

| 维度 | 分布 |
|---|---|
| 来源 | native 50 / scanned 11 / image 40 |
| 题型 | extract 57 / thinking 38 / structure 6 |
| 格式 | number 44 / string 27 / json_array 24 / json 6 |
| 置信度 | high 88 / medium 13 |

覆盖文件：`001/002/006/007/008.pdf`、`011.jpg`、`020.png`、`028.jpg`、`084.png`。

### 自检结果

```text
gold=101 predicted=101 missing=0
  all                      1.000  (n=101)
  type:extract             1.000  (n=57)
  type:thinking            1.000  (n=38)
  type:structure           1.000  (n=6)
  source:native_pdf        1.000  (n=50)
  source:scanned_pdf       1.000  (n=11)
  source:image             1.000  (n=40)
```

另外用一份故意改错的预测做了负向自检，5 处错误全部检出：

- 数字差 1.0（`id=6`）
- 字符串截断（`id=2`）
- 数组反序（`id=26`）
- 结构缺行（`id=1`）
- 对不可答题作答（`id=197`）

### 需要人工复核的 13 题

`5, 10, 11, 12, 14, 30, 31, 101, 191, 192, 269, 278, 817`

主要歧义：

- `30/31`：“2 年以内 / 3 年以内”按 `1-2 年 / 2-3 年` 单档计；累计口径会不同
- `5/10/11/12/14`：空行是否计入“几项”、应付债券只有其中项
- `101/191/192`：列数是否含标签列、最左列无显式表头
- `269/278`：标题中年份为空白；表中没有“午休”行
- `817`：Resistance index 最高值并列（0.9658，两家）

### 不可作答样本

- `id=197`：`020.png` 可见表中没有 “Expenses from own-source income” 行。

## 已知问题

- `004.pdf`、`009.pdf`、`094.jpg` 没有题目（`009.pdf` 有 8 页，可补题）。
- `010.png` 与 `056.png` 同图不同题，评分时建议按 `content_sha1` 分组或加权。
- `table_hint` 覆盖率 73%，且有的是表名、有的是定位短语（如“坏账表中”）；
  建议后续拆成 `table_title` + `table_index` + `page`。
- 多页 PDF 没有页码，跨页指标可能不唯一；pilot 的 `evidence.page` 已手工补。
- 88% 的题来自“每文件 10 题”的模板，建议按题型/模板做宏平均，不要只看总准确率。

## 下一步

1. 人工复核 13 题 medium，并抽查 high。
2. 补全剩余 807 题：native 170 / scanned 9 / image 628。
3. 给多页 PDF 补 `page` 与 `table_index`。
4. 用同一套评分跑 baseline：`find_tables`、OCR 行重建、多模态模型。
