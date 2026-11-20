# Research：证据能力现状

日期：2026-11-20

---

## 调研目标

硬件受限环境下，性能有上限。优化方向转向**证据质量**——答案带可追溯出处（页码、表格、行、列、单元格），提升可信度。

调研现有系统在"证据追溯"方面的能力边界。

---

## 现状：已有能力

### 1. Chunk metadata 携带的定位信息

**位置**：`src/knowmcp/models.py:32`，`Chunk.metadata: dict[str, Any]`

**已有字段**（从各 parser 产出）：
- **通用**：`kind`（page/pdf_table/slide/sheet/image/paragraph/web）
- **PDF**：`page`（页码）、`start_line`/`end_line`（行号，实际值=页码）
- **表格**：
  - `table_index`（页内第几张表）
  - `table_header`（Markdown 表头字符串）
  - `table_header_rows`（表头行数）
  - `table_columns`（列数）
  - `table_rows: [start, end]`（chunk 包含源表的行号范围）
  - `table_context`（单位/货币，来自 `table_context.py`）
- **PPTX**：`slide`（幻灯片序号）
- **Excel**：`sheet`（工作表名）
- **Markdown**：`heading`（章节标题）

**代码路径**：
- PDF 表格：`src/knowmcp/parsers/document.py:223-234`
- 表格分块：`src/knowmcp/chunking/splitter.py:116-119`（`table_rows` 标记）

---

### 2. SearchResult.citation 计算字段

**位置**：`src/knowmcp/models.py:118-129`

**格式**：
```python
{
  "chunk_id": "...",
  "collection": "...",
  "source_path": "...",
  "relative_path": "...",
  "location": {  # 从 metadata 提取
    "page": 1,
    "slide": 3,
    "sheet": "Sheet1",
    "heading": "Overview",
    "start_line": 10,
    "end_line": 20
  },
  "indexed_at": "2025-01-15T10:30:00+08:00",
  "modified_at": "2025-01-15T09:00:00+08:00"
}
```

**用途**：
- MCP `search` 工具返回给 agent：`result.model_dump(mode="json")` 包含 `citation`
- WebUI 引用显示：`webui.py:1226` `citationText(result)` 拼接 `relative_path + location`
- Server prompt（`config.py:41`）：`"Cite citation.relative_path and its page/line location"`

---

### 3. 评测集期望的 evidence 格式

**位置**：`data/multimodal_table_recognition/answers.pilot.jsonl`

**字段**：
```json
"evidence": {
  "page": 1,
  "row": "字节跳动/扣子",  // 行标签（如"1年以内"/"单项计提"）
  "col": "功能",          // 列标签
  "cell": null
}
```

**对比**：
- 当前 `citation.location` **只有 page**，没有 row/col/cell
- `table_rows: [start, end]` 标记行号范围，但不是行**标签**（如"1年以内"）
- 列信息在 `table_header` 字符串里，未解析成字段

---

### 4. SQLite 现有 schema

**位置**：`src/knowmcp/db_schema.py:158-180`

**chunks 表**：
```sql
CREATE TABLE chunks (
  rowid, id, collection, source_path, relative_path,
  content_type, chunk_index, file_hash, text, metadata,
  dense (BLOB), sparse (TEXT),
  modified_at, indexed_at
);
CREATE INDEX ix_chunks_source ON chunks (collection, source_path);
CREATE INDEX ix_chunks_type ON chunks (collection, content_type);
```

**reports 表**（`db_schema.py:149`）：
```sql
CREATE TABLE reports (
  collection, report_id, source_path, file_hash,
  inferred (TEXT, JSON), overrides (TEXT, JSON),
  updated_at
);
```

**FTS5 全文索引**（`vectorstore/sqlite_store.py:41`）：
```sql
CREATE VIRTUAL TABLE chunks_fts USING fts5 (tokens);
```

**未有的表**（对比用户参考架构）：
- `docs`（文档元数据主表，当前在 chunks 行内）
- `facts`（结构化数值：主体/期间/指标/数值/单位/来源页）
- `atoms`（领域原子：条件/动作/文档/章节）
- `visuals`（视觉事实处理）
- trigram 索引（模糊匹配主体名/指标名）
- 别名映射表（"中国平安"→"平安保险"）

---

### 5. 表格行列信息的缺失

**当前 pdf_table block 提取了什么**：
- 表头列名（`table_header` Markdown 字符串）
- 数据行（Markdown 行，含行标签 + 各列值）

**chunk 层缺失**：
- **行标签列表**：如 `["1年以内", "1-2年", "2-3年"]`
- **列标签列表**：如 `["账龄", "期末余额", "期初余额"]`
- **单元格坐标**：`(row_index, col_index)` → value

**示例**（006.pdf 账龄表）：
```
| 账龄 | 期末余额 | 期初余额 |
|---|---|---|
| 1 年以内 | 160,112,139.83 | 180,032,578.58 |
```

当前 metadata 只有：
- `table_header: "| 账龄 | 期末余额 | 期初余额 |\n|---|---|---|"`
- `table_rows: [0, 9]`（包含 9 行数据）

要支持 `evidence: {row: "1年以内", col: "期末余额"}`，需解析：
- row_labels = `["1年以内", "1-2年", ...]`（从首列提取）
- col_labels = `["账龄", "期末余额", "期初余额"]`（从 table_header 解析）

---

## 现状：缺失能力

1. **行/列标签未结构化**：
   - `table_header` 是 Markdown 字符串，未解析成 `["col1", "col2"]`
   - 数据行首列（行标签）未提取成 metadata
   - chunk 无法通过 metadata 过滤"只包含期末余额列的 chunk"

2. **单元格级定位缺失**：
   - 评测集期望 `evidence.cell`，但当前无 `(row, col)` 坐标
   - 答案无法标注"第X行第Y列的值"

3. **结构化事实未提取**：
   - 表格数值（主体/期间/指标/值/单位）未解析成独立记录
   - 无法支持"查询某公司某年某指标"的精确匹配

4. **别名/模糊匹配未覆盖**：
   - 主体名（"中国平安"/"平安保险"）无归一化
   - 指标名（"净利润"/"归母净利润"）无映射
   - FTS5 对 CJK 的分词依赖 jieba（外部依赖），且无 trigram fuzzy match

5. **视觉事实缺失**：
   - 图片表格（OCR 后的 Markdown）未标注来源 bbox
   - 无法支持"这张图在第几页第几个位置"

---

## 关键文件清单

| 文件 | 作用 | 关键行 |
|---|---|---|
| `src/knowmcp/models.py` | Chunk/SearchResult 定义 | 32（metadata）、118（citation） |
| `src/knowmcp/parsers/document.py` | PDF/PPTX/Excel 解析 | 223（pdf_table metadata） |
| `src/knowmcp/parsers/pdf_table_words.py` | 表格提取（words 聚类） | 86（PdfTable.header）、217（extract_tables） |
| `src/knowmcp/chunking/splitter.py` | 表格分块（整行打包） | 93（_split_table）、118（table_rows） |
| `src/knowmcp/db_schema.py` | SQLite schema | 164（chunks 表）、149（reports 表） |
| `src/knowmcp/vectorstore/sqlite_store.py` | SQLite 向量存储 | 41（FTS5 索引） |
| `src/knowmcp/reports.py` | 报表推理（主体/年份） | 43（infer_report）、149（resolve） |
| `src/knowmcp/parsers/table_context.py` | 表格上下文（单位/货币） | 全文 234 行 |
| `data/multimodal_table_recognition/answers.pilot.jsonl` | 评测集 | evidence 字段格式 |

---

## 可复用组件

1. **`PdfTable.header: list[str]`**（`pdf_table_words.py:87`）：
   - 已解析的列标签列表（扁平化多级表头）
   - 可直接用于 `col_labels` metadata

2. **`table_context.py`**（234 行）：
   - `TableContext.infer()`：推断单位/货币
   - `looks_like_table()`：表格检测门槛函数
   - 可扩展支持别名归一化

3. **`reports.py:infer_report()`**（43 行）：
   - 推断主体名（`entity`）、年份（`fy`）、报告类型（`report_type`）
   - 可作为 facts 表主体/期间提取的基础

4. **FTS5 全文索引**（`sqlite_store.py:41`）：
   - 已支持 keyword search（hybrid mode）
   - 可扩展为 trigram（需 SQLite 扩展或自定义 tokenizer）

---

## 测试现状

**已有测试**：
- `tests/test_pdf_table_words.py`（13 个）：表格提取单元测试
- `scripts/eval_native_pdf_samerow.py`：同行覆盖率（14/21, 67%）

**缺失测试**：
- 行/列标签提取准确率
- evidence 字段完整性（page/row/col/cell）
- 多表格文档的 table_index 唯一性
- 跨页表合并（当前未实现）

---

## 待确认事项

1. **证据粒度优先级**：
   - 最小可行：page + table_index（定位到表）
   - 中等：+ row_label（定位到行）
   - 完整：+ col_label + cell_value（定位到单元格）

2. **结构化事实提取边界**：
   - 只提取财务数值（金额/比例/数量）？
   - 还是所有表格数据（包括文本型单元格，如"天然气销售"）？

3. **别名归一化范围**：
   - 主体名（公司/机构）
   - 指标名（会计科目/KPI）
   - 期间表达（"2024年度"/"FY2024"/"截至2024-12-31"）

4. **用户参考架构的适配**：
   - 是否新建 `docs`/`facts`/`atoms`/`visuals` 表？
   - 还是在现有 chunks 表基础上扩展 metadata？

---

## 下一步

进入 **Propose 阶段**，结合用户参考架构（SQLite 文档地图），给出 2~3 个方案：
- 方案 A：轻量级（metadata 扩展，不改 schema）
- 方案 B：中等（新增 facts 表，结构化数值）
- 方案 C：完整（docs/facts/atoms/visuals 多表架构，trigram 索引）

每个方案对比：改动范围、证据粒度、性能影响、实现复杂度。
