# Proposal：父子分块与自适应上下文方案

日期：2026-11-23  
目标：480-char 子块 + 结构化父块自动扩展，解决文本重复、多行题证据不完整问题。

---

## 核心问题回顾

1. **Page/table 文本重复 49%**：同一表既在 page 块也在 table 块，CPU/存储浪费 2 倍
2. **多行题证据不完整 (29/50)**：Thinking + Structure 题需要整表/多行，单块装不下
3. **read_context 固定窗口**：按 chunk_index ± N，跨页/表/章节截断，浪费预算

---

## 方案 A：最小改动（PDF 去重 + 表格父块优先）

### 做法

**索引侧（去重）**：
1. PDF 解析时，`extract_tables` 返回的 `PdfTable` 携带 bbox（表格在页面的空间范围）
2. `page` block 生成时，从 `get_text("words")` 中排除落在任何 table bbox 内的 words，只保留表格外正文
3. 索引时：page 块（扣除后）+ table 块，零重复

**检索侧（表格父块优先）**：
1. 新增 `read_context_by_table(collection, chunk_id, max_chars=6000)`：
   - 若 anchor 是 `kind=pdf_table`，返回同一 `(source_path, page, table_index)` 的所有块（整表）
   - 若超预算（罕见），按 anchor 优先 + 距离排序裁剪（同现有逻辑）
2. `read_context` 保持不变（固定窗口兜底）
3. Agent prompt 更新：优先用 `read_context_by_table`，page 块回退到固定窗口

### 改动范围

| 文件 | 改动 |
|------|------|
| `src/knowmcp/parsers/pdf_table_words.py` | +`PdfTable.bbox` 属性（4 行）|
| `src/knowmcp/parsers/document.py` | page block 扣除 table bbox 内 words（~40 行）|
| `src/knowmcp/vectorstore/sqlite_store.py` | +`read_context_by_table` 方法（~30 行）|
| `src/knowmcp/services/retrieval.py` | +`read_context_by_table` 包装（~20 行）|
| `src/knowmcp/server.py` | +MCP 工具注册（~15 行）|
| `src/knowmcp/config.py` | agent prompt（+2 句话）|
| `tests/` | 单元测试：去重验证、整表返回（~50 行）|

**总计**：~160 行

### 优点

- ✅ **最小改动**：不动 chunks schema、不动 `chunk_index` 逻辑、不动 Markdown/DOCX parser
- ✅ **立即收益 -40% embedding 时间**：移除 24/49 重复块
- ✅ **15/15 表格题全覆盖**：pilot 中所有表格父块 <3000 chars，单次返回完整

### 缺点

- ❌ **Page 块仍是固定窗口**：Markdown/DOCX 章节、PDF 多页正文仍靠 `chunk_index ± N` 扩展，会跨边界
- ❌ **不支持跨页表格**：8 页大表仍切成 8 个 table 块，agent 看到的是单页碎片
- ❌ **预算裁剪规则未实现**：用户要求的 4 级裁剪（结构延续性、表头钉死、距表距离）需要二期

### 风险

- **Bbox 覆盖计算精度**：word bbox 是矩形，表格单元格可能倾斜/旋转，简单矩形包含判断会误扣除表格外单词（可能性低，pilot PDF 都是标准排版）
- **表格外正文为空**：若某页只有表格、无其他正文，page 块扣除后为空，chunks 表里不会写这个块，agent 失去页码锚点（影响 page match 指标）

---

## 方案 B：结构化父块（Page/Table/Section 三类父块）

### 做法

**索引侧（schema 扩展）**：
1. 新增 `parent_blocks` 表：
   ```sql
   CREATE TABLE parent_blocks (
       id TEXT PRIMARY KEY,  -- {collection}:{source_path}:{file_hash}:page:{N} | table:{N} | section:{hash}
       collection TEXT,
       source_path TEXT,
       kind TEXT,            -- 'page' | 'table' | 'section'
       metadata TEXT,        -- {page, table_index, section_path, start_line, end_line}
       full_text TEXT,       -- 完整父块文本（不做 embedding，只存储）
       indexed_at REAL
   );
   CREATE INDEX ix_parent_blocks_source ON parent_blocks (collection, source_path);
   ```
2. `chunks` 表新增 `parent_id` 列：
   ```sql
   ALTER TABLE chunks ADD COLUMN parent_id TEXT REFERENCES parent_blocks(id);
   CREATE INDEX ix_chunks_parent ON chunks (parent_id);
   ```
3. 解析时：
   - PDF：page block 扣除 table bbox 后生成 page 父块；table block 生成 table 父块
   - Markdown/DOCX：按 `section_path` 生成 section 父块（连续同路径的块聚合）
4. 分块时：每个 chunk 写入 `parent_id`，指向所属父块

**检索侧（自适应扩展）**：
1. 新增 `read_context_adaptive(collection, chunk_id, max_chars=6000)`：
   ```python
   def read_context_adaptive(chunk_id, max_chars):
       anchor_chunk = get_chunk(chunk_id)
       parent = get_parent_block(anchor_chunk.parent_id)
       if len(parent.full_text) <= max_chars:
           return parent.full_text  # 整个父块装得下，直接返回
       else:
           # 超预算，按 4 级裁剪规则（见下）
           return clip_parent(parent, anchor_chunk, max_chars)
   ```
2. 4 级裁剪规则实现：
   - 第一级：anchor 块锁定
   - 第二级：page 父块检测邻页跨页表格（查相邻 page 的 table 父块 bbox 是否续接）
   - 第三级：table 父块按 facts 命中行居中扩展（`matched_row ± K`）
   - 第四级：page 父块按表格 bbox 距离裁剪正文
3. Agent prompt：优先用 `read_context_adaptive`，自动识别父块类型

### 改动范围

| 文件 | 改动 |
|------|------|
| `src/knowmcp/db_schema.py` | +`parent_blocks` 表 migration（~30 行）|
| `src/knowmcp/parsers/document.py` | +page/table 父块生成逻辑（~60 行）|
| `src/knowmcp/parsers/markdown.py` | +`section_path` 多级路径（~40 行）|
| `src/knowmcp/chunking/splitter.py` | +`parent_id` 传递（~15 行）|
| `src/knowmcp/indexing/pipeline.py` | +父块写入 `parent_blocks` 表（~50 行）|
| `src/knowmcp/vectorstore/sqlite_store.py` | +`read_context_adaptive` + 4 级裁剪（~150 行）|
| `src/knowmcp/services/retrieval.py` | +`read_context_adaptive` 包装（~30 行）|
| `src/knowmcp/server.py` | +MCP 工具注册（~15 行）|
| `src/knowmcp/config.py` | agent prompt（+3 句话）|
| `tests/` | 单元测试：父块生成、裁剪规则（~120 行）|

**总计**：~510 行

### 优点

- ✅ **一步到位**：Page/Table/Section 三类父块全覆盖，支持所有文档类型
- ✅ **章节硬截断**：Markdown/DOCX 不会跨章节混淆上下文（符合用户要求）
- ✅ **4 级裁剪规则完整实现**：结构延续性、表头钉死、距表距离
- ✅ **预留跨页表格合并接口**：8 页大表可在二期实现，父块 `full_text` 直接拼接

### 缺点

- ❌ **改动大**：新表 + schema 变更 + 多文件修改，风险高
- ❌ **迁移成本**：已有数据库需要重新索引（旧 chunks 没有 `parent_id`）
- ❌ **开发周期长**：~510 行 + 测试，预估 3-5 天

### 风险

- **Section 父块边界模糊**：Markdown 一个章节可能 10 页，`full_text` 超 12000 chars，裁剪时仍需回退到固定窗口（违背"章节硬截断"原则）
- **Parent_id 外键约束**：若 parent 被删（如 re-index 时），chunks 的 `parent_id` 变悬空引用；需要级联删除或 trigger 维护一致性

---

## 方案 C：混合模式（A + 轻量 Section Path）

### 做法

**索引侧**：
1. 采用方案 A 的 PDF 去重 + table bbox
2. **不新增 `parent_blocks` 表**，改为在 `chunks.metadata` 里扩展：
   ```json
   {
     "kind": "pdf_table",
     "page": 2,
     "table_index": 0,
     "section_path": "第3章 风险管理 > 3.2 流动性风险",  // 新增
     "parent_kind": "table",  // 新增：'page' | 'table' | 'section'
     "parent_key": "006.pdf:h1:page:2:table:0"  // 新增：父块唯一标识
   }
   ```
3. 解析时：
   - Markdown/DOCX：每个块写入多级 `section_path`（扩展现有 `heading`/`breadcrumb`）
   - PDF：page/table 块写入 `parent_kind` 和 `parent_key`（但不单独存 full_text，运行时拼接）

**检索侧**：
1. 新增 `read_context_by_parent(collection, chunk_id, max_chars=6000)`：
   ```python
   def read_context_by_parent(chunk_id, max_chars):
       anchor = get_chunk(chunk_id)
       parent_key = anchor.metadata.get("parent_key")
       if not parent_key:
           return read_context(chunk_id, before=1, after=1, max_chars)  # 回退
       # 查所有 parent_key 相同的 chunks，按 chunk_index 排序
       siblings = conn.execute(
           "SELECT rowid FROM chunks WHERE json_extract(metadata,'$.parent_key')=? ORDER BY chunk_index",
           (parent_key,)
       ).fetchall()
       # 预算分配：anchor 优先，剩余按距离
       return allocate_budget(siblings, anchor, max_chars)
   ```
2. Section 硬截断：
   - 若 `parent_kind='section'`，同时检查 `section_path` 是否一致，碰到新章节立即停止扩展
3. 4 级裁剪规则：**暂不实现**（二期），当前只做 anchor 优先 + 距离排序

### 改动范围

| 文件 | 改动 |
|------|------|
| `src/knowmcp/parsers/document.py` | +page bbox 扣除 + `parent_key` 写入（~50 行）|
| `src/knowmcp/parsers/markdown.py` | +`section_path` 多级路径（~40 行）|
| `src/knowmcp/chunking/splitter.py` | +`parent_key` 传递（~10 行）|
| `src/knowmcp/vectorstore/sqlite_store.py` | +`read_context_by_parent` 方法（~60 行）|
| `src/knowmcp/services/retrieval.py` | +包装（~20 行）|
| `src/knowmcp/server.py` | +MCP 工具注册（~15 行）|
| `src/knowmcp/config.py` | agent prompt（+2 句话）|
| `tests/` | 单元测试：去重、parent_key 分组（~70 行）|

**总计**：~265 行

### 优点

- ✅ **平衡**：收益接近方案 B（Page/Table/Section 三类父块），改动量接近方案 A
- ✅ **无 schema 变更**：不新增表、不改 chunks 列，metadata JSON 扩展即可，兼容旧数据
- ✅ **章节硬截断**：Markdown/DOCX 按 `section_path` 分组，同方案 B
- ✅ **开发周期中等**：~265 行，预估 2-3 天

### 缺点

- ❌ **Full_text 未预存**：每次 `read_context_by_parent` 都要查所有 sibling chunks 再拼接，比方案 B 多 1 次 SELECT（但 chunks 有 `parent_key` 索引，性能可接受）
- ❌ **4 级裁剪规则延后**：一期只做 anchor 优先，结构延续性、表头钉死等留二期
- ❌ **JSON 查询性能**：`json_extract(metadata,'$.parent_key')` 比方案 B 的 `parent_id` 列慢（但 SQLite 3.38+ 支持 JSON 索引，可缓解）

### 风险

- **Parent_key 冲突**：若两个文件同名、同页、同 table_index，`parent_key` 可能重复（需要加 `file_hash` 到 key 里）
- **Metadata 膨胀**：每个 chunk metadata +2 个字段（`section_path` 可能很长，如"第一章 总则 > 第一节 目的与依据 > 第一条 ..."），JSON 存储变大

---

## 对比总结

| 维度 | 方案 A（最小改动）| 方案 B（结构化父块）| 方案 C（混合模式）|
|------|------------------|-------------------|------------------|
| **改动量** | ~160 行 ⭐⭐⭐ | ~510 行 ❌ | ~265 行 ⭐⭐ |
| **Schema 变更** | 无 ⭐⭐⭐ | 新表 + 新列 ❌ | 无 ⭐⭐⭐ |
| **PDF 去重** | ✅ | ✅ | ✅ |
| **表格父块** | ✅ | ✅ | ✅ |
| **Page 父块** | ❌（固定窗口）| ✅ | ✅ |
| **Section 父块** | ❌ | ✅ | ✅（章节硬截断）|
| **4 级裁剪规则** | ❌（二期）| ✅ | ⚠️ 部分（二期完整）|
| **跨页表格支持** | ❌ | ⚠️ 预留接口 | ⚠️ 预留接口 |
| **旧数据兼容** | ✅ 完全兼容 | ❌ 需重新索引 | ✅ 渐进兼容 |
| **开发周期** | 1-2 天 ⭐⭐⭐ | 3-5 天 ❌ | 2-3 天 ⭐⭐ |
| **风险** | Bbox 精度、表格外正文为空 | Section 父块超预算、外键一致性 | Parent_key 冲突、JSON 查询性能 |

---

## 推荐

**推荐方案 C（混合模式）**，理由：
1. **收益/成本比最高**：覆盖 Page/Table/Section 三类父块，改动量只有方案 B 的一半
2. **渐进式演进**：metadata 扩展不破坏旧数据，支持灰度上线（新索引用新逻辑，旧索引回退到固定窗口）
3. **符合用户要求**：章节硬截断、PDF 去重、表格父块优先，核心需求全覆盖
4. **预留扩展空间**：4 级裁剪规则、跨页表格合并可在二期叠加，不需要推翻重来

**方案 A 的价值**：若时间极紧（1 天内上线），方案 A 可作为快速止血方案（-40% embedding 时间），但需明确告知用户 Section/Page 父块缺失，多行题仍需 agent 手动扩窗。

**方案 B 的问题**：schema 变更 + 旧数据迁移成本太高，且 Section 父块边界模糊（单章可能 10 页），超预算时仍需回退，不如方案 C 的"metadata 软约束"灵活。

---

## 下一步

等待用户选择方案后，进入 Plan 阶段，细化实施步骤。
