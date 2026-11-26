# 非图片表格质量信号：研究与方案

- 状态：研究完成，待选方案
- 关联：`research.md`、`plan.md`

## 1. 现状

| 来源 | 解析方式 | 现有质量 | 风险 |
| --- | --- | --- | --- |
| 原生 PDF | 词坐标重建（`pdf_table_words.py`） | `unknown` | 列错位、表头丢失、空单元格 |
| DOCX | 文档 XML 单元格 | `unknown` | 合并单元格被展平 |
| XLSX / XLS | 工作表单元格 | `unknown` | 低 |
| HTML / Markdown / CSV/TSV | 文本结构 | `unknown` | 低 |

关键事实：

- **扫描版 PDF 不产生表格块**：`document.py:239` 在 `used_ocr=True` 时跳过表格重建，只保留页面文本。不存在“扫描 PDF 表格质量”问题。
- `quality_for_metadata()` 对所有非图片表格返回 `unknown_quality(source)`。
- `unknown` 不触发警告、不扣留 facts，所以 PDF/DOCX/Excel 的静默错误目前毫无防护。

## 2. 可用信号

原生 PDF 的 `PdfTable` 在解析时已经具备：

| 信号 | 定义 | 说明 |
| --- | --- | --- |
| `header_coverage` | 非空表头标签 / 列数 | 表头丢失时很低 |
| `row_consistency` | 列数等于 `n_cols` 的行 / 总行数 | 列错位的直接证据 |
| `fill_rate` | 非空单元格 / (行 × 列) | 大面积缺失 |
| `label_coverage` | 有行标签的行 / 总行数 | 行标签丢失 |
| `header_rows` | 折叠进表头的源行数 | 0 表示未识别表头 |
| `row_groups` / `lead` | 分组行、表前标题 | 辅助判断，不作为质量主信号 |

结构化格式（DOCX/XLSX/HTML/CSV/Markdown）直接读取源网格，不存在“列重建”这一步；质量主要受源文件合并单元格影响，当前无法进一步区分。

**校准限制**：没有通用的 PDF 表格标注集。`bench_pdf_tables.py` 的 30 个核心事实是 Lenovo 报告专用 gate，不能用来给阈值做泛化校准。因此任何 PDF 阈值都是 provisional。

## 3. 方案

### A. 分层 + PDF 启发式（推荐）

- CSV/TSV/Markdown/HTML/XLSX/XLS/DOCX → `ok`，`source=<format>`，reason `structured_source`；
- 原生 PDF → 由四个信号算质量：
  - 四项都干净 → `ok`
  - 任一不达标 → `review`
- 去掉表格的 `unknown`（仅旧索引保留）。

优点：PDF 之外的部分立刻获得正确状态；PDF 只有真正可疑时才进复核。
缺点：PDF 阈值未经数据校准，可能误报或漏报。

### B. 分层 + PDF 保守默认

- 结构化格式 → `ok`；
- 原生 PDF → 默认 `review`，只有四项全部满分才 `ok`。

优点：最安全，几乎不会漏掉 PDF 静默错误。
缺点：大量正常 PDF 表也进复核，警告会变成噪音，agent 可能学会忽略。

### C. 只加信号，不改状态

- 仍返回 `unknown`，但在 `table_quality` 里附带四个信号值；
- 不改 warning / facts 行为。

优点：零行为变化，可先收集数据。
缺点：没有解决“unknown 无防护”的问题，只是把问题记下来。

## 4. 建议

选 **A**，PDF 阈值先用保守值：

```text
header_coverage >= 0.8
row_consistency >= 0.9
fill_rate >= 0.5
label_coverage >= 0.8
```

落地后跑一次语料扫描，统计 PDF 表格的 `ok/review` 比例：

- review 比例 < 30%：可接受；
- 30%~60%：观察误报样本再调；
- > 60%：说明阈值过严，考虑退回 B 或重新设计信号。

## 5. 实现落点（待确认）

| 文件 | 改动 |
| --- | --- |
| `src/knowmcp/table_quality.py` | 新增 `structured_quality()`、`quality_from_pdf_signals()`；`quality_for_metadata()` 对结构化来源返回 `ok` |
| `src/knowmcp/parsers/document.py` | 原生 PDF 表格写入 `table_quality`（由 `PdfTable` 计算信号） |
| `src/knowmcp/parsers/table_contract.py` | 结构化解析器统一写入 `table_quality` |
| `src/knowmcp/vectorstore/facts.py` | 无需改，已从 metadata 透传 |
| `tests/test_table_quality.py` 等 | 覆盖结构化 ok、PDF 各信号组合 |

## 6. 落地结果（2026-11-25）

实现：`table_quality.structured_quality()`、`quality_from_pdf_signals()`、
`PdfTable.quality_signals()`；`make_table_metadata()` 为结构化来源写入 `ok`；
`document.py` 为原生 PDF 表格写入质量。

真实语料抽检（`data/multimodal_table_recognition/files`）：

| 文件 | 表格数 | 结果 |
| --- | --- | --- |
| 006.pdf | 9 | 全部 `ok` |
| 007.pdf | 11 | 7 `ok` / 4 `review`（`low_header_coverage`） |
| 008.pdf | 7 | 5 `ok` / 2 `review`（`low_header_coverage`） |
| 058.pdf | 7 | 全部 `ok` |
| CSV | 1 | `ok` |

007 的 review 比例 36%，落在预设的“30%~60% 观察”区间；review 原因集中在表头缺失，
与“无表头表格的 facts 列标签不可用”一致。

未覆盖：PDF 表格没有通用标注集，阈值仍是 provisional；旧索引 PDF 表格仍为 `unknown`。

## 6.1 后续：PDF 也取消 `ok`（2026-11-25）

对 12 个 PDF 的 41 张原生表格做了裁剪图抽检：

- 29 张原为 `ok`、12 张 `review`，review 全部因 `low_header_coverage`；
- `row_consistency` 和 `label_coverage` 恒为 1.0，`fill_rate` 最低 0.57，均未触发；
- 抽检 7 张 `ok`，其中 6 张实际是错的：077 多行合并成一行、060 三行文字拼进一格、
  063 把双栏正文并进表格。

四个几何信号看不到“行塌缩 + 文本拼接”。初版策略是 PDF 一律 `review`；
真正的修复是行分组（见 6.2）。修复后重新验证，恢复了**保守 `ok`**：

```text
四信号全满 + 表头 <=24 字符且唯一 + 行数 >=3 + 填充率 >=0.8 + 最长单元格 <=80
```

37 张中 7 张合格；058/077 p2 因表头吸进数据行被排除，060/062/063 因表头过长或重复
被排除。其余仍为 `review`。

## 6.2 行合并修复（2026-11-25）

根因：`merge_wrapped` 用 `cell_gap`（词高中位数）作为合并阈值，紧凑财报的行距接近一个词高，
相邻数据行被当成换行文本合并。

修复：两行**都含金额**时禁止合并；换行片段/表头行没有金额，仍可合并。

效果：

- 077 p1 从 2 个碎片（3 行 + 1 行）恢复为 33 行完整表；
- 060 p1 t2 从 8 行（单格 118 字符）恢复到 13 行（单格 38 字符）；
- 006/058 干净表行数不变；
- 41 张表中长单元格（>120 字符）的表格从约 9 张降到 2 张。

PDF 仍为 `review`（策略未变），但 Markdown 与 facts 的可用性提高。

## 7. 不做

- 不引入 ML/VLM 判断 PDF 表格质量；
- 不为扫描 PDF 造表格块；
- 不在本轮改 Web UI（单独一步）。
