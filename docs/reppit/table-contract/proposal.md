# Proposal: 统一表格契约

> 基于 `research.md`。范围已确认：DOCX / Excel / HTML / Markdown / CSV + 收敛现有 PDF 表格；PPTX、图片 OCR、扫描 PDF 暂不纳入。

## 方案对比

| 方案 | 做法 | 改动范围 | 优点 | 缺点 | 风险 |
| --- | --- | --- | --- | --- | --- |
| A：兼容层 | 保留现有 `kind` 与正文形态，新增共享字段和 `is_table_block()` 判定；DOCX/Excel 补表头 metadata，HTML/CSV 只做最小表头提取 | `parsers/table_contract.py`（新）、`document.py`、`spreadsheet.py`、`html.py`、`chunking/splitter.py`、测试 | 改动小、向后兼容、无需重建索引 | facts/citation/parent 仍主要是 PDF；HTML/CSV 仍不完整；契约只是“字段约定” | 低 |
| B：统一 Markdown 表格块（推荐） | 所有目标格式产出 `kind=table` + `table_source` + Markdown 表头/数据行；统一分块、facts、parent_key、citation | 新增 `parsers/table_contract.py`；改 `document.py`、`spreadsheet.py`、`html.py`、`markdown.py`、`text.py`/新 CSV parser、`parsers/__init__.py`、`chunking/splitter.py`、`indexing/pipeline.py`、`vectorstore/facts.py`、`db_schema.py`、`models.py`、测试 | 真正统一；所有目标格式都能表头重复、行列标签、facts、整表上下文；新增格式只需实现渲染 | 改动面大；正文形态变化会影响检索；需要重建索引；DOCX/HTML 表格提取要新增逻辑 | 中 |
| C：TableData 中间层 + 适配器 | 先定义 `TableData`（表头行、数据行、跨度、来源定位、置信度），各 parser 产出 `TableData`，由统一 renderer 生成 TextBlock；行为同 B | B 的全部 + 新增 `parsers/table_model.py`；PDF `PdfTable`、Excel/CSV/HTML/DOCX 全部适配；测试覆盖 renderer | 契约收敛在模型层；renderer/metadata 可单测；未来接 PPTX/图片最顺 | 改动最大；容易过度设计；PDF/OCR 已有模型需要适配，短期收益不如 B 明显 | 中高 |

## 方案 A：兼容层

### 做法

1. 新增 `src/knowmcp/parsers/table_contract.py`：
   - 字段常量：`TABLE_KIND`、`table_source`、`table_id`、`table_header`、`table_header_rows`、`table_columns`、`table_rows`、`row_labels`、`col_labels`。
   - `is_table_block(metadata)`：同时接受 `kind=pdf_table`、`kind=table`、`kind=sheet`。
   - `table_header_of(metadata)` / `table_rows_of(metadata)` 等读取 helper。
2. DOCX：首行作为表头，写 `table_header`、`table_header_rows=1`、`table_columns`、`table_index`；正文仍是当前 `单元格 | 单元格` 拼接。
3. Excel：每个 sheet block 写 `table_header`（首行）、`table_header_rows=1`、`table_columns`；正文保持 `[Sheet: ...]` 格式。
4. HTML：仅当正文以 Markdown 表格开头时，尝试提取 `table_header`；不做 DOM 表格拆块。CSV 保持 `TextParser`，不进入契约。
5. `ChunkSplitter` 用 `table_header` 触发整行打包；`facts_from_chunk` 改用 `is_table_block()`，但仍依赖 Markdown 文本，非 Markdown 格式不会产出 facts。
6. 不改 `parent_kind`、`citation.location`、facts schema。

### 明确不做（A）

- 不把 DOCX/Excel/CSV 正文改成 Markdown。
- 不让 `lookup_facts` 覆盖非 PDF。
- 不为 DOCX/Excel 建 `parent_kind=table`。
- 不改 `ContentType.TEXT` 的 CSV 路由。

### 适用判断

适合“先让 DOCX/Excel 的大表不再被字符窗口切断表头”，但解决不了“同一张表在不同格式下语义不同”的根本问题。HTML/CSV 仍基本停留在现状。

## 方案 B：统一 Markdown 表格块（推荐）

### 契约

所有目标格式的新写入统一为：

```json
{
  "kind": "table",
  "table_source": "pdf | docx | xlsx | html | markdown | csv",
  "table_id": "pdf:page:3:table:0",
  "table_index": 0,
  "table_header": "| 项目 | 期末 | 期初 |\n|---|---|---|",
  "table_header_rows": 1,
  "table_columns": 3,
  "table_context": {"unit": "万元", "currency": "CNY"},
  "table_rows": [0, 8],
  "row_labels": ["1 年以内", "1-2 年"],
  "col_labels": ["期末", "期初"]
}
```

约定：

- `kind="table"` 是新写入的唯一表格 kind；旧 `pdf_table` / `table` / `sheet` 通过 `is_table_block()` 兼容读取。
- `table_source` 标明来源；`table_id` 是文件内稳定身份，`parent_key` 使用它。
- 正文第一行必须是 Markdown 表头 + 分隔行；sheet 名称、DOCX 章节路径等放到 `table_context` / `table_lead` / `context_header`，不能再作为正文前缀，否则 `ChunkSplitter._split_table()` 的 `text.startswith(table_header)` 会失效。
- `table_index` 保留为“容器内序号”（PDF 页内、DOCX 文档内、HTML 文档内），仅用于 citation 兼容；跨格式身份以 `table_id` 为准。
- `table_rows`、`row_labels`、`col_labels` 仍是 chunk 级字段；`row_labels`/`col_labels` 从 Markdown 表格解析，不要求表格含金额列。
- `table_context` 继续作为可选的单位/币种/脚注载体；非 PDF 格式没有提取能力时允许为空。

### 各格式改法

| 格式 | 改法 |
| --- | --- |
| PDF | 保留 `pdf_table_words` 提取逻辑；PDF table block 改为 `kind=table`、`table_source=pdf`、`table_id="pdf:page:<N>:table:<M>"`；`parent_key` 继续用 `page:<N>:table:<M>`，保证 `read_context_by_parent` 的 page 分支不回归 |
| DOCX | 首行作为表头，渲染 Markdown；`table_id="docx:table:<N>"`；`section_path` 放入 `table_context`/`context_header`，不前缀正文；表格不再按段落字符窗口切 |
| Excel | 每个 sheet block 渲染 Markdown（sheet 名放 `table_context` 或 `table_lead`）；`table_id="sheet:<name>:block:<start_row>"`；保留流式读取和 `max_blocks` |
| HTML | 在 `HtmlParser` 中先提取 `<table>`，渲染 Markdown 后作为独立 block；保留 heading/breadcrumb；`table_id="html:table:<N>"`；markdownify 不可用时仍可回退 DOM 文本 |
| Markdown | `MarkdownParser` 识别连续 Markdown 表格行（表头 + 分隔行 + 数据行），产出独立 table block；保留 heading/breadcrumb/start_line；`table_id="markdown:table:<N>"` |
| CSV | 新增轻量 `CsvParser` 或扩展 `SpreadsheetParser` 支持 `.csv/.tsv`；首行表头，流式读行、按行分组、每块重复 Markdown 表头；`ContentType.SPREADSHEET`；`table_id="csv:table:<N>"` |

### 消费端改法

- `ChunkSplitter`：用 `is_table_block()` 代替 `kind == "pdf_table"`；所有表格走 `_split_table()`；`row_labels`/`col_labels` 对所有表格生效。
- `IndexPipeline._inject_parent_key()`：`kind=table` 统一设 `parent_kind=table`、`parent_key=table:<table_id>`；PDF 保留 page 分支的兼容 key；Excel 保留 `parent_kind=sheet` 作为外层，同时允许 table 子块。
- `facts_from_chunk()`：入口改为 `is_table_block()`；继续用 `parse_markdown_table()`；`table_index/page` 可为空，新增 `table_id`、`table_source`、`sheet` 字段（additive migration）。
- `models.py:citation`：`location` 增加 `table_id`、`table_source`；保留 `table_index/row_labels/col_labels`。`webui.citationText()` 可选显示 `table_id` 或表格序号，不做布局改版。
- `filters.py`：不新增语法；`meta.table_source=docx`、`meta.table_id=...` 可直接使用，补充文档即可。
- `read_context_by_parent()`：新表通过 `table_id` 取整表；Excel 的 sheet 父块仍可返回整 sheet；响应预算仍由 `RETRIEVAL__MAX_RESPONSE_CHARS` 控制。

### 兼容与迁移

- 旧索引的 `kind=pdf_table`、`kind=sheet` 通过 helper 继续可读；facts 表旧记录不迁移。
- 新字段只对新解析/重建的文档生效；不自动重建索引，用户需要 `force=true` 或重新导入。
- `facts` schema 采用 additive migration（新增 `table_id`、`table_source`、`sheet` 列，允许 NULL），不破坏旧数据。
- CSV 改为 `ContentType.SPREADSHEET` 后，`type=text` 的旧 filter 结果会变化；需要重建 CSV 文档才能得到新类型。

### 明确不做（B）

- 不处理 PPTX 表格、图片 OCR `table_grid`、扫描 PDF 表格；这些仍走现有 `slide/page/image` 文本。
- 不新增表格结构识别算法，不处理 DOCX/Excel/HTML 的合并单元格、多级表头；表头只用首行、`<thead>` 或现有 PDF 提取结果。
- 不改 PDF 表格几何提取阈值、`find_regions`、`row_groups` 规则。
- 不自动重建已有索引，不做后台批量回填。
- 不改 embedding、rerank、检索排序；只改表格块的文本形态和 metadata。
- 不承诺所有表格都有 facts：没有表头或无法解析成 Markdown 的表格只保留文本/元数据。

## 方案 C：TableData 中间层 + 适配器

### 做法

1. 新增 `src/knowmcp/parsers/table_model.py`：
   ```python
   @dataclass(slots=True)
   class TableData:
       source: str
       table_id: str
       header_rows: list[list[str]]
       rows: list[list[str]]
       spans: list[...] = field(default_factory=list)
       confidence: float | None = None
       context: dict | None = None
   ```
2. 各 parser 只负责“抽取成 `TableData`”，不直接拼 Markdown：
   - PDF：`PdfTable` → `TableData` 适配器。
   - DOCX/Excel/HTML/Markdown/CSV：各自抽取行列。
3. 统一 `render_table_block(table: TableData) -> TextBlock`：
   - 生成 Markdown、`table_header`、`table_header_rows`、`table_columns`、`table_context`、`table_id`。
   - 统一 `kind=table`、`table_source`。
4. `ChunkSplitter` / `facts` / `parent` / `citation` 与 B 相同。

### 明确不做（C）

- 同 B 的 Non-Goals。
- 不在本轮接入 PPTX/图片/扫描 PDF 的 `TableData` 适配器；只预留接口。
- 不为了统一而重写 `pdf_table_words.py` 的提取算法。

### 适用判断

如果近期确定要接 PPTX、图片表格、扫描 PDF，C 的模型层值得先做；如果本轮只覆盖 DOCX/Excel/HTML/Markdown/CSV，C 会把大量时间花在适配器上，收益不如 B。

## 明确不做（Non-Goals）

> 三个方案共同遵守；各方案额外 Non-Goals 已在上文注明。

- 不处理 PPTX 表格、图片 OCR `table_grid`、扫描 PDF 表格。
- 不做通用的合并单元格、多级表头识别；只使用各格式现有能力。
- 不改 PDF `pdf_table_words.py` 的提取算法和阈值。
- 不改检索排序、embedding、rerank。
- 不做自动全量重建/后台回填；是否重建由用户决定。
- 不为 Qdrant facts 做同等实现（当前 facts 只在 SQLite）。
- 不做 Web UI 的表格专用展示/编辑器，只补 citation 字段。

## 推荐

- **推荐：方案 B。**
- 理由：
  1. 当前缺口不是“少几个 metadata 字段”，而是 DOCX/HTML/CSV 表格根本没有走表格分块、facts 和 parent 链路；A 解决不了这个根因。
  2. B 用 Markdown 作为统一中间表示，正好复用现有 `parse_markdown_table()`、`_split_table()`、`facts_from_chunk()`，新增代码集中在 parser 侧。
  3. C 的 `TableData` 更优雅，但在不接 PPTX/图片/扫描 PDF 的前提下，适配器成本大于收益；等这些来源进入范围时，再从 B 的 helper 演进到 C 更划算。
- 明确不推荐：
  - A：适合应急修 DOCX/Excel 表头，但会让“统一契约”名不副实。
  - C：本轮范围下过重，主要成本在抽象层而非用户可见收益。

## 待用户决策

- [ ] 选 A / B / C？
- [ ] 是否接受新写入统一为 `kind=table` + `table_source`，旧 `pdf_table` / `sheet` 通过兼容 helper 读取？
- [ ] 是否接受 CSV 改为 `ContentType.SPREADSHEET`，并接受需要重建 CSV 文档？
- [ ] facts 是否要覆盖非 PDF 表格（选择 B/C 时建议覆盖；需要 additive schema）？
- [ ] 上述 Non-Goals 范围是否认可？
