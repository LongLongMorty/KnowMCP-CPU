# Plan: 统一表格契约

- 选定方案：B（统一 Markdown 表格块 + 兼容旧 kind）
- 状态：Phase 1-5 已完成

## 明确不做（Non-Goals）

- 不处理 PPTX 表格、图片 OCR `table_grid`、扫描 PDF 表格；它们继续走现有 `slide/page/image` 文本。
- 不做通用的合并单元格、多级表头识别；DOCX/Excel/HTML/CSV 只使用“首行表头”或现有解析结果。
- 不改 PDF `pdf_table_words.py` 的提取算法、阈值、`row_groups` 规则。
- 不自动重建已有索引，不做后台批量回填；新字段只对重新解析的文档生效。
- 不改 embedding、rerank、检索排序。
- 不承诺所有表格都有 facts：没有表头或无法解析成 Markdown 的表格只保留文本/元数据。
- 不为 Qdrant facts 做同等实现（facts 仍只在 SQLite）。
- 不做 Web UI 的表格专用展示/编辑器；只补 citation 字段。
- `PARSERS__HTML_TO_MARKDOWN=false` 时的 DOM 纯文本回退不纳入表格契约；HTML 表格契约只覆盖 markdownify 路径。

## 契约定义（实现时以本段为准）

新写入的表格 block：

```json
{
  "kind": "table",
  "table_source": "pdf | docx | xlsx | xls | html | markdown | csv",
  "table_id": "page:3:table:0",
  "table_index": 0,
  "table_header": "| 项目 | 期末 | 期初 |\n|---|---|---|",
  "table_header_rows": 1,
  "table_columns": 3,
  "table_rows": [0, 8],
  "table_context": {"unit": "万元", "currency": "CNY"},
  "row_labels": ["1 年以内", "1-2 年"],
  "col_labels": ["期末", "期初"]
}
```

- `kind="table"` 是新写入的唯一表格 kind；旧 `pdf_table` / `table` / `sheet` 由 `is_table_metadata()` 兼容。
- `table_id` 是文件内逻辑表格身份，`parent_key` 直接使用它：
  - PDF：`page:<N>:table:<M>`（保留现有 page 子表匹配格式）。
  - DOCX：`docx:table:<N>`。
  - Excel：`sheet:<name>`（一个 sheet 视为一张逻辑表，多个块共享 `table_id`，用 `table_rows` 区分）。
  - HTML：`html:table:<N>`。
  - Markdown：`markdown:table:<N>`。
  - CSV：`csv:table:0`（一个文件视为一张逻辑表，多个块共享）。
- `table_index` 是容器内序号，0 基；`table_id` 才是跨格式身份。
- block 正文第一行必须是 `table_header`（表头 + 分隔行）。sheet 名、DOCX 章节路径、PDF lead 文本放 `table_lead` / `table_context`，不得作为正文前缀，否则 `ChunkSplitter._split_table()` 的 `startswith` 判断失效。
- `table_rows` 是 block 级“数据行范围”（0 基、左闭右开）；分块后每个 chunk 继承并偏移。
- `row_labels` / `col_labels` 仍是 chunk 级字段；所有表格类型都计算，不要求含金额列。
- `table_context` 继续承载单位/币种/脚注等结构化上下文；非 PDF 没有提取能力时允许为空。

## Phase 1：契约模块与纯函数

- [x] 1.1 新增 `src/knowmcp/parsers/table_contract.py`
  - `LEGACY_TABLE_KINDS = {"pdf_table", "table", "sheet"}`
  - `is_table_metadata(metadata) -> bool`
  - `markdown_cell(value) -> str`：去空白、折叠换行、转义 `|`
  - `normalize_table(header, rows) -> (header, rows)`：按最大列数补空列，保留多余列
  - `render_markdown_table(header, rows) -> (text, table_header)`：表头 + 分隔行 + 数据行；空数据行时只返回表头
  - `make_table_metadata(...)`：写入 `kind/table_source/table_id/table_index/table_header/table_header_rows/table_columns`，合并额外字段
  - `table_rows(*, start, count)` 小工具
- [x] 1.2 新增 `tests/test_table_contract.py`
  - 普通表、空行表、空单元格、含 `|`/换行/前后空白的单元格
  - ragged rows 补列
  - legacy `kind` 识别、未知 kind 拒绝
  - `table_header` 确实是返回 text 的前缀
- [x] 1.3 验证
  - `python -m pytest tests/test_table_contract.py -q`
  - `ruff check src/knowmcp/parsers/table_contract.py tests/test_table_contract.py`

## Phase 2：消费端先接契约

### 2.1 分块器

- [x] 2.1.1 `src/knowmcp/chunking/splitter.py`
  - `split_block()` 用 `is_table_metadata()` 代替 `kind == "pdf_table"`，所有表格都计算 `row_labels/col_labels`
  - `_split_table()` 增加 `base_row = (block.metadata.get("table_rows") or [0])[0]`；chunk 的 `table_rows` 写成 `[base_row + first_row, base_row + first_row + len(group)]`
  - 保留 `table_header` / `table_context` / `table_lead` 现有行为
- [x] 2.1.2 `tests/test_chunker_table_header.py`
  - 把现有 `kind=pdf_table` 改为 `kind=table`，补 `table_source/table_id/table_rows`
  - 新增：`table_rows=[40, 52]` 的长表分块后，chunk 范围从 40 开始
  - 新增：短 Excel 风格表（`table_rows` 非 0）不被拆分时仍保留原范围
  - 新增：legacy `pdf_table` 仍能触发表头重复与标签
  - 验证：`python -m pytest tests/test_chunker_table_header.py -q`

### 2.2 parent_key 与 citation

- [x] 2.2.1 `src/knowmcp/indexing/pipeline.py`
  - `_inject_parent_key()` 新增 `kind == "table"` 分支：有 `table_id` 时设 `parent_kind="table"`、`parent_key=table_id`
  - legacy `pdf_table` 分支补 `table_id`（缺省用 `page:<N>:table:<M>`），`parent_key` 保持该值
  - legacy `sheet` 分支保留
- [x] 2.2.2 `src/knowmcp/models.py`
  - `citation.location` 白名单新增 `table_id`、`table_source`
  - 保留 `table_index/row_labels/col_labels`
- [x] 2.2.3 `tests/test_context.py`
  - 更新 `test_citation_location_exposes_table_fields` 的期望 dict
  - 新增 `kind=table` + `table_source=docx` 的 citation 断言
- [x] 2.2.4 `tests/test_sqlite_store.py`
  - `_inject_parent_key` 相关断言补 `table` 分支
  - 新增 `kind=table`、`parent_key=docx:table:0` 的 `read_context_by_parent` 用例
  - 验证：`python -m pytest tests/test_context.py tests/test_sqlite_store.py -q`

### 2.3 facts 与 schema

- [x] 2.3.1 `src/knowmcp/vectorstore/facts.py`
  - `Fact` 增加 `table_id: str | None`、`table_source: str | None`、`sheet: str | None`
  - `facts_from_chunk()` 入口改为 `is_table_metadata()`
  - 从 metadata 读取 `table_id/table_source/sheet`；继续使用 `table_rows` 作为行偏移
- [x] 2.3.2 `src/knowmcp/db_schema.py`
  - 新增 additive migration：`facts` 表增加 `table_id TEXT`、`table_source TEXT`、`sheet TEXT`
  - 新增 `ix_facts_table ON facts(collection, table_id)`
  - 旧库/新库都可重复执行
- [x] 2.3.3 `src/knowmcp/vectorstore/sqlite_store.py`
  - `_replace_facts()` 写入新列
  - `lookup_facts()` SELECT 并返回 `citation.table_id/table_source/sheet`
  - 不新增 `lookup_facts` 过滤参数（保持现有 API）
- [x] 2.3.4 测试
  - `tests/test_facts.py`：现有 `pdf_table` 改 `table`；新增 DOCX 文本表、Excel 偏移行、table_id/source/sheet
  - `tests/test_sqlite_store.py`：facts 写入/查询新字段；旧 facts 表迁移后新列为 NULL
  - `tests/test_db_schema.py`：模拟旧 `facts` 表（无新列）迁移，断言列存在且旧数据保留
  - 验证：`python -m pytest tests/test_facts.py tests/test_sqlite_store.py tests/test_db_schema.py -q`

## Phase 3：PDF / DOCX / Excel 解析器

### 3.1 PDF

- [x] 3.1.1 `src/knowmcp/parsers/document.py`
  - PDF table metadata：`kind="table"`、`table_source="pdf"`、`table_id=f"page:{page_index}:table:{table_index}"`
  - 保留 `page/table_index/table_header/table_header_rows/table_columns/row_groups/table_context/table_lead`
  - 增加 block 级 `table_rows=[0, len(table.rows)]`
- [x] 3.1.2 `tests/test_document_parser_words.py`
  - `kind` 断言改为 `table`，补 `table_source/table_id/table_rows`
- [x] 3.1.3 验证
  - `python -m pytest tests/test_document_parser_words.py tests/test_pdf_table_words.py -q`

### 3.2 DOCX

- [x] 3.2.1 `src/knowmcp/parsers/document.py`
  - 表格首行作为 header，其余为 rows；调用 `render_markdown_table()`
  - metadata：`kind=table`、`table_source=docx`、`table_id=docx:table:<0基序号>`、`table_index`、`table_header`、`table_header_rows=1`、`table_columns`、`table_rows=[0, len(rows)]`
  - 有 breadcrumb 时写 `heading/section_path`，并把 section path 放 `table_lead`；表格正文不再前缀 section path
  - 段落 block 保持现有“section path 前缀正文”的行为
  - 空表/只有表头的表：保留 header + 分隔行，`table_rows=[0,0]`
- [x] 3.2.2 `tests/test_parsers.py`
  - `test_docx_parser` 补 `table_source/table_header/table_id`
  - `test_docx_table_keeps_body_order_section` 补“表格正文以表头开头、section_path 在 metadata”
  - 新增长 DOCX 表分块后每块以表头开头
  - 验证：`python -m pytest tests/test_parsers.py -q`

### 3.3 Excel

- [x] 3.3.1 `src/knowmcp/parsers/spreadsheet.py`
  - `_make_block()` 改为 Markdown 表头 + 数据行
  - metadata：`kind=table`、`table_source=xlsx|xls`、`table_id=sheet:<name>`、`table_index=0`、`table_header`、`table_header_rows=1`、`table_columns`、`table_rows=[start_row-1, start_row-1+len(rows)]`、`sheet`、`start_row`、`end_row`
  - `table_lead=f"[Sheet: {name}]"`，正文不再以 `[Sheet: ...]` 开头
  - 保留 `rows_per_block`、`max_blocks` 流式行为
- [x] 3.3.2 `tests/test_office_formats.py`
  - `kind` 断言改为 `table`；补 `table_source/table_id/table_header/table_rows`
  - 验证表头在每块重复、第二块 `table_rows` 偏移正确
  - 验证：`python -m pytest tests/test_office_formats.py -q`

## Phase 4：HTML / Markdown / CSV

### 4.1 Markdown 表格识别

- [x] 4.1.1 `src/knowmcp/parsers/markdown.py`
  - `parse_string(raw, *, table_source="markdown")`
  - 在非 fenced code 区域识别“表头行 + 分隔行 + 至少一行数据”的连续 Markdown 表格
  - 产出独立 `TextBlock`：`kind=table`、`table_source`、`table_id=f"{table_source}:table:<0基序号>"`、`table_index`、`table_header`、`table_header_rows=1`、`table_columns`、`table_rows=[0,len(rows)]`、`start_line/end_line`、`heading/breadcrumb`
  - 有 breadcrumb 时写 `table_lead`（截断到 200 字符），正文不前缀
  - 表格前后普通文本仍按现有 heading/buffer 逻辑处理；fenced code 内的 `|` 行不识别
- [x] 4.1.2 `tests/test_parsers.py`
  - 新增 Markdown 表格：独立 block、表头/行数/行列标签、heading 保留
  - 新增 fenced code 中的伪表格不识别
  - 新增表头/分隔行缺一不识别
  - 验证：`python -m pytest tests/test_parsers.py -q`

### 4.2 HTML

- [x] 4.2.1 `src/knowmcp/parsers/html.py`
  - `_via_markdown()` 调用 `self._markdown.parse_string(markdown, table_source="html")`
  - 对非表格 block 继续 `setdefault("kind","web")`；表格 block 保留 `kind=table` / `table_source=html` / `table_id=html:table:<N>`
  - 所有 block 补 `title` / `url`；表格 block 也补
- [x] 4.2.2 `tests/test_parsers.py`
  - `test_html_parser_preserves_table_via_markdown` 改为“存在独立 table block”，断言 `table_source/html table_id/table_header`
  - 新增表格前后段落顺序断言
  - `html_to_markdown=False` 的旧回退保持“不产出 Markdown 表格”
  - 验证：`python -m pytest tests/test_parsers.py -q`

### 4.3 CSV/TSV

- [x] 4.3.1 `src/knowmcp/parsers/text.py`
  - 从 `TextParser.extensions` 移除 `.csv` / `.tsv`
- [x] 4.3.2 `src/knowmcp/parsers/spreadsheet.py`
  - `SPREADSHEET_EXTENSIONS` 加入 `.csv` / `.tsv`
  - 新增 `_parse_csv()`：`csv.reader` 流式读取，`.tsv` 用 tab，`.csv` 用逗号；首行表头，空行跳过，按 `rows_per_block` 分组
  - metadata：`kind=table`、`table_source=csv`、`table_id=csv:table:0`、`table_index=0`、`table_header/table_header_rows/table_columns/table_rows`、`start_row/end_row`
  - 兼容 GB18030（沿用 `detect_encoding`）；去掉首单元格 BOM
  - `max_blocks` 生效
- [x] 4.3.3 `tests/test_parsers.py` / `tests/test_office_formats.py`
  - 旧 `test_text_parser_handles_gb18030_csv` 改为 `SpreadsheetParser`，断言 Markdown 表头与数据
  - 新增 TSV、带引号字段、空行、GB18030、max_blocks
  - `ParserRegistry` 新增 `.csv/.tsv → ContentType.SPREADSHEET` 断言
  - 验证：`python -m pytest tests/test_parsers.py tests/test_office_formats.py -q`

## Phase 5：端到端与文档

- [x] 5.1 新增 `tests/test_table_pipeline.py`
  - 用 `App` + hashing embedder，分别索引 DOCX / XLSX / CSV / Markdown / HTML 表格样例
  - 断言 chunk metadata：`kind=table`、`table_source`、`table_id`、`table_header`、`table_rows`
  - 断言 `lookup_facts` 能查到至少一个非 PDF 单元格，citation 含 `table_id/table_source`
  - 断言 `read_context_by_parent` 能取到整表（或整 sheet）
  - 断言 citation.location 含 `table_id/table_source`，不含未定义字段
  - 验证：`python -m pytest tests/test_table_pipeline.py -q`
- [x] 5.2 文档更新
  - `docs/design.md` 4.3/4.4/5：补“表格契约”字段、CSV 内容类型变化、旧索引兼容说明
  - `readme.md`：`search` citation 字段、`lookup_facts` 覆盖范围、CSV/Excel/HTML 表格说明
  - `docs/reppit/table-contract/plan.md`：勾选进度、记录偏差
- [x] 5.3 全量验证
  - `python -m pytest -q`
  - `ruff check src tests`
  - 手工观察：解析一份含表格的 DOCX/XLSX/CSV/HTML/Markdown，检查 `kind/table_source/table_id/table_header/table_rows` 与分块后的表头重复
  - 把命令与输出摘要写入「最终验证证据」

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-23 17:15 | Phase 1 | `render_markdown_table` 对空表头的处理未细化 | 空 header 直接返回 `("", "")`，不根据数据行补空表头 | 避免生成没有列名的伪表格；解析器应跳过无表头表 |
| 2026-11-23 18:05 | Phase 4 | Markdown/HTML 表格统一按首行表头 | HTML 经 markdownify 且无 `<th>` 时，首行会变成空表头；对 `table_source=html` 把首个数据行提升为表头 | 避免 facts 的列标签为空；纯 Markdown 表格行为不变 |

## 最终验证证据

> Test 阶段填写；命令和输出摘要照实记录，不能只留在对话里。

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-23 17:15 | `.\.venv\Scripts\python.exe -m pytest tests/test_table_contract.py -q` | 9 passed | Phase 1 纯函数与 legacy kind 兼容 |
| 2026-11-23 17:15 | `.\.venv\Scripts\python.exe -m ruff check src/knowmcp/parsers/table_contract.py tests/test_table_contract.py` | All checks passed | 新文件 lint |
| 2026-11-23 17:30 | `.\.venv\Scripts\python.exe -m pytest tests/test_chunker_table_header.py tests/test_context.py tests/test_facts.py tests/test_sqlite_store.py tests/test_db_schema.py -q` | 72 passed | Phase 2 分块/parent/citation/facts/schema |
| 2026-11-23 17:30 | `.\.venv\Scripts\python.exe -m ruff check src/knowmcp/chunking/splitter.py src/knowmcp/indexing/pipeline.py src/knowmcp/models.py src/knowmcp/vectorstore/facts.py src/knowmcp/db_schema.py src/knowmcp/vectorstore/sqlite_store.py src/knowmcp/services/facts.py tests/test_chunker_table_header.py tests/test_context.py tests/test_facts.py tests/test_sqlite_store.py tests/test_db_schema.py` | All checks passed | Phase 2 lint |
| 2026-11-23 17:45 | `.\.venv\Scripts\python.exe -m pytest tests/test_document_parser_words.py tests/test_pdf_table_words.py tests/test_parsers.py tests/test_office_formats.py -q` | 39 passed, 3 skipped | Phase 3 PDF/DOCX/Excel；跳过项为可选依赖缺失 |
| 2026-11-23 17:45 | `.\.venv\Scripts\python.exe -m ruff check src/knowmcp/parsers/document.py src/knowmcp/parsers/spreadsheet.py tests/test_document_parser_words.py tests/test_parsers.py tests/test_office_formats.py` | All checks passed | Phase 3 lint |
| 2026-11-23 18:05 | `.\.venv\Scripts\python.exe -m pytest tests/test_parsers.py tests/test_office_formats.py -q` | 26 passed, 3 skipped | Phase 4 Markdown/HTML/CSV；跳过项为可选依赖缺失 |
| 2026-11-23 18:05 | `.\.venv\Scripts\python.exe -m ruff check src/knowmcp/parsers/markdown.py src/knowmcp/parsers/html.py src/knowmcp/parsers/spreadsheet.py src/knowmcp/parsers/text.py tests/test_parsers.py tests/test_office_formats.py` | All checks passed | Phase 4 lint |
| 2026-11-23 18:20 | `.\.venv\Scripts\python.exe -m pytest tests/test_table_pipeline.py -q` | 4 passed | 跨格式端到端（Markdown/CSV/HTML/DOCX/XLSX） |
| 2026-11-23 18:25 | `.\.venv\Scripts\python.exe -m pytest tests/test_table_contract.py tests/test_table_pipeline.py tests/test_chunker_table_header.py tests/test_facts.py tests/test_context.py tests/test_db_schema.py tests/test_sqlite_store.py tests/test_document_parser_words.py tests/test_parsers.py tests/test_office_formats.py -q` | 113 passed, 3 skipped | 表格契约相关全量定向回归 |
| 2026-11-23 18:30 | `.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py --ignore=tests/test_onnx_reranker.py` | 462 passed, 3 skipped | 排除两个既有环境失败文件后的全量回归 |
| 2026-11-23 18:40 | `$files = @(git diff --name-only -- '*.py') + @(git ls-files --others --exclude-standard -- '*.py'); .\.venv\Scripts\python.exe -m ruff check @files` | All checks passed | 本次改动/新增 Python 文件 lint |
| 2026-11-23 18:32 | `.\.venv\Scripts\python.exe -m pytest -q` | 470 passed, 3 skipped, 25 failed | 22 个 `test_index_interruption` + 3 个 `test_onnx_reranker`；见下方未覆盖项 |
| 2026-11-23 18:35 | 在 HEAD 临时 worktree 运行 `test_index_interruption` 同一用例 | 同样 `disk I/O error` | 证明该文件失败为当前 Windows 环境既有问题，非本次改动 |
| 2026-11-23 18:38 | 临时脚本解析 Markdown/CSV/HTML/DOCX/XLSX 表格并打印 metadata | 5 种来源均为 `kind=table`，`table_id/table_rows/table_columns/table_header` 正确 | 手工观察，脚本在系统临时目录，未入库 |

- 未覆盖项：
  - PPTX 表格、图片 OCR `table_grid`、扫描 PDF 表格（按 Non-Goals 不纳入）。
  - DOCX/Excel/HTML/CSV 的合并单元格、多级表头（只使用首行/现有解析结果）。
  - Qdrant facts（facts 仍只在 SQLite）。
  - 全量测试中 `tests/test_index_interruption.py` 的 kill 后 SQLite 重开在当前 Windows 环境报 `disk I/O error`；已在 HEAD worktree 复现同样失败。`tests/test_onnx_reranker.py` 因缺少 `models/bge-reranker-base/onnx/model.int8.onnx` 失败。
  - `ruff check src tests` 仍有 4 个既有未使用 import（`tests/test_precedence*.py`），本次未改动这些文件。
- 手工观察：临时脚本输出 5 种来源均为 `kind=table`；`table_source` 分别为 markdown/csv/html/docx/xlsx，`table_id` 分别为 `markdown:table:0`、`csv:table:0`、`html:table:0`、`docx:table:0`、`sheet:库存`，`table_rows=[0,1]`，`table_columns=2`，`table_header` 首行为 `| 项目 | 金额 |`。

## 交接与阻塞信息（上下文将满或触发熔断时填写）

- 当前进度：Phase 1-5 全部完成；表格契约、解析器、facts/citation、文档和端到端测试均已落地。
- 未决问题：无（方案 B + 默认迁移策略已确认）。
- 已尝试与报错摘要：Phase 1 空表头行为失败已改为返回空文本；Phase 3 PDF 数据行数断言误写已修正；Phase 4 HTML 无 `<th>` 的空表头已改为提升首行；全量测试的两个既有失败已定位到环境/模型文件并在 HEAD worktree 复现。
- 下一步：由用户决定是否提交；提交前先看 `git status`，不要用 `git add .` 混入过程文档。
