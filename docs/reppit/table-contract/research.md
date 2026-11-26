# Research: 统一表格契约

> 只描述现状，不含任何修改建议。

## 结论摘要

- 当前不存在统一的“表格契约”。`kind` 在不同解析器下取值不同（`pdf_table` / `table` / `sheet` / `slide` / `image` / `web` / 无 `kind`），表格文本也有 Markdown、`|` 拼接纯文本、`[Sheet: ...]` 文本、OCR 逐行文本四种形态。
- 只有原生 PDF 表格走通了完整链路：独立 block → `table_header` 驱动分块 → `table_rows` / `row_labels` / `col_labels` → `parent_kind=table` → facts 表 → `lookup_facts` → `citation.location`。
- DOCX 表格、Excel、HTML/Markdown 表格、CSV/TSV、PPTX 表格、图片 OCR 表格、扫描 PDF 表格均未接入完整的表格链路；其中 DOCX 表格会被当成普通文本按字符切分，CSV 甚至走的是 `TextParser`。
- 表格元数据横跨 parser、splitter、pipeline（parent key）、vectorstore（facts）、models（citation）、webui、filters 七个位置，但没有 schema、常量或校验；字段靠历史文档和零散测试维持。
- 历史设计文档已分别定义过片段：`docs/reppit/evidence-optimization/` 定义了行列标签与 facts，`docs/reppit/parent-child-chunking/` 定义了 parent key，`docs/reppit/table-raw-optimization/` 定义了 PDF 表格链路；尚未合并成一份可执行的表格契约。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| 块模型 | `src/knowmcp/parsers/base.py:12-15` | `TextBlock(text, metadata)`，metadata 是任意 dict，无 schema |
| 存储块模型 | `src/knowmcp/models.py:23-58` | `Chunk.metadata` 同样是任意 JSON |
| PDF 表格产出 | `src/knowmcp/parsers/document.py:287-305` | `kind=pdf_table`，含 `table_header`、`table_header_rows`、`table_columns`、`table_index`、`row_groups`、`table_context`、`table_lead` |
| PDF 表格模型 | `src/knowmcp/parsers/pdf_table_words.py:153-185` | `PdfTable.header/rows/row_groups/bbox`，`header_markdown()` / `to_markdown()` / `cells()` |
| DOCX 表格 | `src/knowmcp/parsers/document.py:449-462` | `kind=table`，`table`（序号），文本是单元格 `" | "` 拼接，无表头/行号/标签字段 |
| PPTX 表格 | `src/knowmcp/parsers/document.py:533-558` | 表格行并入 slide 的 `parts`，最终只有 `kind=slide`，没有独立表格 block |
| Excel | `src/knowmcp/parsers/spreadsheet.py:85-135` | `kind=sheet`，`sheet`、`start_row`、`end_row`；文本首部重复表头，但表头未单独存 metadata |
| HTML | `src/knowmcp/parsers/html.py:55-79` | 优先 `markdownify` 转 Markdown 后交给 `MarkdownParser`，块 `kind=web`；表格结构只在文本里，无表格 metadata |
| Markdown | `src/knowmcp/parsers/markdown.py:20-68` | 只按标题构建 breadcrumb；Markdown 表格不单独识别，无 `kind` |
| CSV/TSV | `src/knowmcp/parsers/text.py:9-40` | `.csv/.tsv` 走 `TextParser`，按空行分段，无表头/列 metadata，内容类型是 `text` |
| 图片 OCR | `src/knowmcp/parsers/image.py:40-71` | `kind=image`，可选 `table_grid`；正文仍是 OCR 逐行文本，不是 Markdown |
| OCR 网格模型 | `src/knowmcp/ocr/grid.py:28-75` | `TableGrid` 含 `n_rows/n_cols/header_rows/header_cols/cells/rowspan/colspan/confidence/strategy/needs_review` |
| 分块 | `src/knowmcp/chunking/splitter.py:51-147` | `table_header` 触发整行打包；`kind=pdf_table` 触发行列标签；`table_context` 对所有 kind 都生效 |
| parent key | `src/knowmcp/indexing/pipeline.py:59-98` | 仅 `pdf_table/page/slide/sheet/section`；DOCX `kind=table` 落到 section |
| facts 提取 | `src/knowmcp/vectorstore/facts.py:45-77` | 仅接受 `kind=pdf_table`，从 Markdown 文本解析单元格 |
| facts schema | `src/knowmcp/db_schema.py:184-203` | `page/table_index/row_index/row_label/col_index/col_label/value/unit`，无 sheet/来源格式/表格身份 |
| facts 查询 | `src/knowmcp/vectorstore/sqlite_store.py:809-883` | `lookup_facts` 只按 page/table_index/行列标签查 |
| citation | `src/knowmcp/models.py:118-135` | location 白名单只含 `page/slide/sheet/heading/start_line/end_line/table_index/row_labels/col_labels` |
| Web 引用显示 | `src/knowmcp/webui.py:1226-1232` | 只拼 page/slide/start_line/heading/sheet，不显示表格字段 |
| 过滤表达式 | `src/knowmcp/filters.py:14,104-116` | `kind` 是白名单字段；其他表格字段只能走 `meta.<key>` |

## 现状矩阵

| 来源 | block `kind` | 文本形态 | 表头 metadata | 行/列标签 | facts | `parent_kind` | citation 表格字段 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 原生 PDF 表格 | `pdf_table` | Markdown 表头 + 数据行 | `table_header`、`table_header_rows`、`table_columns` | `row_labels` / `col_labels`（chunk 级） | 支持 | `table` | `table_index`、`row_labels`、`col_labels` |
| DOCX 表格 | `table` | `单元格 | 单元格` 逐行拼接 | 无 | 无 | 不支持 | `section`（经 `section_path`） | 无 |
| PPTX 表格 | `slide` | 表格行并入幻灯片文本 | 无 | 无 | 不支持 | `slide` | 无 |
| XLSX/XLS | `sheet` | `[Sheet: 名称]` + 表头 + `---` + 行 | 表头只在文本里 | 无 | 不支持 | `sheet` | `sheet` |
| HTML 表格（markdownify） | `web` | Markdown 表格混在正文中 | 无 | 无 | 不支持 | `section`（有 heading 时） | `heading` |
| Markdown 表格 | 无 `kind` | Markdown 表格混在正文中 | 无 | 无 | 不支持 | `section`（有 breadcrumb 时） | `heading` |
| CSV/TSV | 无 `kind` | 原始逗号/制表符文本，按空行分段 | 无 | 无 | 不支持 | 无（仅行号） | `start_line` / `end_line` |
| 图片 OCR 表格 | `image` | OCR 逐行文本（`table_grid` 仅 metadata） | 无 | 无 | 不支持 | 无 | 无 |
| 扫描 PDF 表格 | `page` | OCR 逐行文本 | 无 | 无 | 不支持 | `page` | `page` |
| PDF 嵌入图片 OCR | `image` | OCR 逐行文本 | 无 | 无 | 不支持 | 无 | `page` |

补充事实：

- PDF 表格的 `table_index` 是“页内第几张表”；DOCX 用 `table` 表示“文档内第几张表”；Excel 用 `sheet` 名称，没有 `table_index`。三者没有统一身份。
- `table_context`（单位/币种/脚注/列单位）目前只在 PDF 和图片解析器中提取；DOCX/Excel/HTML/CSV 没有对应元数据。
- `table_grid` 只在图片解析器中写入，且限制为 `n_rows <= 200 and n_cols <= 30`（`parsers/image.py:69`）；它没有被渲染进正文，也没有进入 facts。
- 扫描 PDF 的整页 OCR 只产出 `kind=page` 文本；嵌入图片 OCR 只产出 `kind=image` 文本，两者都不会调用 `parse_grid` 生成 `table_grid`。
- `ChunkSplitter` 的表头重复逻辑并不要求 `kind=pdf_table`：只要 block.metadata 里有 `table_header` 且正文以它开头，就会走 `_split_table`。但当前只有 PDF 解析器写 `table_header`。
- `facts_from_chunk` 的入口条件是 `metadata.get("kind") == "pdf_table"`，因此即使其他格式提供了 Markdown 表格文本，也不会生成 facts。
- `_inject_parent_key` 对 `kind=table` 没有分支；DOCX 表格因为 `add_block` 写入了 `section_path`，最终 `parent_kind=section`，而不是 `table`。
- `read_context_by_parent` 支持 `table/page/slide/sheet/section`；`page` 父块还会带入 `page:<N>:table:%` 的子表。DOCX 表格目前只能按 section 扩展。
- `citation.location` 的白名单已包含 `table_index`、`row_labels`、`col_labels`，但不含 `table`、`table_header`、`table_header_rows`、`table_rows`、`table_grid`。
- `filters.py` 的 `_METADATA_FIELDS` 只显式列出 `kind/page/part` 等；其他表格字段可通过 `meta.<key>` 过滤，但没有专门语义。

## 数据流

```
文件
  → Parser.parse(path) -> list[TextBlock]
      TextBlock.text + TextBlock.metadata（各格式自定义字段）
  → ChunkSplitter.split(blocks) -> list[SplitChunk]
      table_header 分支：整行打包 + 重复表头
      kind=pdf_table 分支：markdown_table_labels() -> row_labels/col_labels
      table_context 分支：render_context_header() -> context_header
  → IndexPipeline._build_chunks()
      _inject_parent_key(metadata) -> parent_kind/parent_key
      EmbeddingProvider.split_documents()（超长二次切分）
  → Chunk -> VectorStore.upsert()
      SqliteVectorStore._replace_facts() -> facts_from_chunk()
  → 检索
      SearchResult.citation -> models.py 白名单
      read_context_by_parent() -> 按 parent_key 取整页/整表/章节
      lookup_facts() -> facts 表按行列标签查
```

关键点：facts 是从 **chunk 文本**重新解析出来的，不是从 parser 的 `TextBlock` 直接传递；因此“文本形态是否可解析”和“metadata 是否齐全”共同决定 facts 能否生成。

## 可复用的现有能力

- **PDF 表格模型**：`PdfTable`（`header/rows/row_groups/bbox`）以及 `header_markdown()`、`to_markdown()`、`cells()`，可作为统一表格对象的参考实现。
- **Markdown 表格工具**：`parse_markdown_table()`、`split_markdown_row()`、`table_cells()`、`markdown_table_labels()`，已经能完成 Markdown → 行列标签/单元格的解析。
- **分块器能力**：`ChunkSplitter._split_table()` 已支持“整行打包 + 每块重复表头 + `table_rows` 范围 + 子集 `row_groups`”，只依赖 `table_header` metadata。
- **表格上下文**：`table_context.py` 已支持单位/币种/脚注/列单位提取与 `render_context_header()` 重复；`TableContext.to_dict()` 可直接放进 metadata。
- **Excel 流式表头重复**：`SpreadsheetParser._sheet_blocks()` 已实现按行分块和每块重复首行，可作为其他格式“表头重复”的参考。
- **OCR 网格**：`TableGrid` 已带 `cells/rowspan/colspan/header_rows/header_cols/confidence/strategy/needs_review`，具备表达合并单元格和低置信度复核的字段。
- **父子上下文**：`_inject_parent_key()` + `read_context_by_parent()` 已支持 table/page/slide/sheet/section 五类父块。
- **facts 链路**：`facts_from_chunk()` + `facts` 表 + trigram FTS 已支持行列标签模糊匹配、单位、分组路径。
- **过滤能力**：`meta.<key>` 已能过滤任意 metadata 字段，新契约字段不需要改语法即可被过滤（但需要文档化键名）。

依赖版本（来自 `pyproject.toml` 的 `docs` / `ocr` extras）：

- `pymupdf>=1.24.0`、`python-docx>=1.1.0`、`python-pptx>=0.6.21`、`openpyxl>=3.1.0`、`xlrd>=2.0.1`
- `beautifulsoup4>=4.12.0`、`markdownify>=0.11.0`
- `rapidocr-onnxruntime>=1.3.0`、`pillow>=10.0`

## 测试与验证方式

- 相关单测：
  - `tests/test_chunker_table_header.py`：PDF 表头重复、`table_rows`、`row_labels/col_labels`。
  - `tests/test_facts.py`：`pdf_table` → facts，非表格跳过。
  - `tests/test_context.py:100-111`：`citation.location` 表格字段。
  - `tests/test_sqlite_store.py:474-497`：`read_context_by_parent` 的 table/page。
  - `tests/test_parsers.py:101-126,129-194`：HTML 表格保留、DOCX 表格 kind/顺序。
  - `tests/test_office_formats.py:35-67`：Excel 表头重复、`kind=sheet`。
  - `tests/test_ocr_grid.py:73-81`：图片 `table_grid` metadata。
  - `tests/test_table_context.py`：单位/币种/脚注/继承。
  - `tests/test_document_parser_words.py`、`tests/test_pdf_table_words.py`：PDF 表格提取细节。
- 建议的回归命令（现状可执行）：

  ```bash
  python -m pytest tests/test_chunker_table_header.py tests/test_facts.py tests/test_context.py tests/test_sqlite_store.py tests/test_parsers.py tests/test_office_formats.py tests/test_ocr_grid.py tests/test_table_context.py tests/test_document_parser_words.py tests/test_pdf_table_words.py -q
  ```

- 类型/风格检查：`ruff check src tests`（`pyproject.toml:94-100`，line-length 100）。
- 手工观察点：
  - 解析一份含表格的 DOCX，检查 `block.metadata` 是否只有 `kind=table` / `table`，以及分块后第 2 块起是否还有表头。
  - 解析一份 CSV，确认当前 block 的 `kind`、`content_type` 和分块后表头是否保留。
  - 解析一份含表格的 HTML，确认 `kind=web` 且 Markdown 表格是否被 `MarkdownParser` 拆散。
  - 解析一张表格图片，检查 `metadata["table_grid"]` 是否存在，以及正文是否为 Markdown。

## 未确认事项 / 风险

1. **契约范围**：本次要覆盖哪些来源？原生 PDF 已有完整链路；DOCX、Excel、HTML/Markdown、CSV、PPTX、图片 OCR、扫描 PDF 是全部纳入，还是先做 DOCX + Excel + HTML/CSV？
2. **`kind` 是否统一**：是把所有表格统一成 `kind=table` 并用 `table_source` 区分，还是保留 `pdf_table/table/sheet` 并新增一个并行字段？前者更一致，但会影响现有 `kind=pdf_table` / `kind=sheet` 判断、filters 和测试；后者兼容性好，但契约仍有多个入口。
3. **文本形态是否统一为 Markdown**：facts 和表头重复都依赖 Markdown/header。Excel 的 `[Sheet: ...]` 文本、DOCX 的 `|` 拼接文本、OCR 逐行文本是否要改成 Markdown？改成 Markdown 会影响已有索引的检索文本、分块数量和 citation 内容。
4. **表格身份**：`table_index` 目前是页内序号，DOCX 是 `table` 序号，Excel 是 `sheet` 名称。统一后 `table_id` / `parent_key` 如何编码？是否需要区分“sheet 内的表”和“sheet 本身”？
5. **facts 是否必须覆盖非 PDF**：如果要让 `lookup_facts` 支持 DOCX/Excel/HTML/CSV，facts schema 需要能表达 `sheet`、来源格式、表格身份和置信度；当前 schema 只有 `page/table_index`，非 PDF 数据会缺少定位字段。
6. **表头定义**：DOCX 表格没有 `<thead>` 语义，Excel/CSV 默认首行，HTML/Markdown 有分隔行，图片网格有 `header_rows`。统一契约是否要求“每个来源都显式给出 header 行数/表头文本”，以及没有表头时如何表示？
7. **行列标签的定义**：PDF facts 用“首个非金额单元格”作为行标签，适合财务报表；DOCX/HTML/CSV 的文本表可能没有金额列，是否仍要生成 `row_labels`/`col_labels`？列标签是否直接取表头文本？
8. **图片表格的产品口径**：`table_grid` 有 `confidence`/`needs_review`，但当前未参与检索。统一契约是否要求低置信度表格只保留 metadata、不渲染 Markdown？还是即使 `needs_review` 也进入正文并标注？
9. **PPTX 表格是否独立成块**：当前表格行混在 `kind=slide` 文本中。独立成块会改变 chunk 数、slide 引用和 `read_context` 行为；是否在本次范围内？
10. **CSV 的 content_type**：当前 `.csv/.tsv` 走 `TextParser`，`ContentType.TEXT`。如果改为 `SpreadsheetParser`，会改变 `type=` 过滤结果、`collection_stats` 的类型分布和已有测试预期；是否接受？
11. **已有索引兼容**：新增 metadata 字段对旧索引是缺失的；如果改变 `kind` 或文本形态，旧索引不会自动获得新契约。是否需要 `force=True` 重建、后台回填，或只保证新数据？
12. **上下文扩展预算**：如果 DOCX/HTML/CSV 表格获得 `parent_kind=table`，`read_context_by_parent` 会返回整表；大表可能触碰 `RETRIEVAL__MAX_RESPONSE_CHARS`，需要确认这是否是期望行为。
13. **表头重复的副作用**：Excel 当前在文本层面重复表头，PDF 在分块层面重复 `table_header`；统一后是否会对同一张表重复两次表头，导致 chunk 变长/重复计费？
14. **测试基线**：现有测试把 `kind=table`、`kind=sheet`、`kind=pdf_table` 当作断言条件；统一 `kind` 会直接改坏这些测试。需要确认是以“新契约 + 迁移测试”方式改，还是保留旧 kind 做兼容层。
