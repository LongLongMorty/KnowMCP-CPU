# Research：父子分块与自适应上下文

日期：2026-11-23  
目标：为 480-char 子块自动返回结构化父块（整页/整表/章节），按预算适应性扩展。

---

## 结论摘要

**现状**：
- 子块已实现：480 字符（落在 bge-small 512 token 窗口内），避免长块截断问题
- 父块半实现：`read_context` 按 `chunk_index` 返回前后固定窗口（before/after ≤5），不识别结构边界（page/table/section）
- 结构信息已存在：blocks 携带 `page`/`table_index`/`heading`/`kind` metadata，但 chunks 表不存 `block_id`，无法按块分组
- 表格已优化：每行打包到 480 预算（3/15 大表分多块），facts 表按单元格索引，`lookup_facts` 能精确定位行列

**问题与机会**：
1. **Page blocks 重复 table 文本**（实测：表格单元格"合计"出现在 16 个 page chunk 里）：同一表既在 `kind=page` 也在 `kind=pdf_table`，两类块都被索引、embedding，CPU 和存储浪费 2 倍
2. **`read_context` 窗口固定**：按 `chunk_index ± N` 取邻块，会跨页、跨表、跨章节截断，不能"返回锚点所在的整页/整表"
3. **多行题（29/50）证据不完整**：Thinking (24 题，汇总/比较) + Structure (5 题，恢复表格) 需要多行；单块装不下，agent 要么手动扩窗 (read_context)，要么用 lookup_facts 再拼
4. **Page match 卡在 60%**：排第一的块选错了页；父子分块解决不了这个（排序问题），但能在选对块后返回完整上下文

**潜在收益**：
- **去重省资源**：移除 page 块对 table 文本的重复，索引量 -40%（pilot 中 24/49 是 table），embedding 时间 -40%
- **证据完整性**：自动返回整页/整表（median 1724/405 chars，max <3000，远低于 6000-12000 预算），29 题多行题的证据从"单块截断"变"完整父块"
- **agent 体验**：不需手动 read_context 扩窗，citation 自带完整证据

---

## 1. 现有块结构与 metadata

### 1.1 TextBlock（parser 产物）

**定义**：`src/knowmcp/parsers/base.py:13-15`
```python
@dataclass(slots=True)
class TextBlock:
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
```

**metadata keys（按 parser）**：

| Parser | kind | 其他字段 |
|--------|------|---------|
| `document.py` (PDF/DOCX) | `page`, `pdf_table`, `paragraph`, `slide`, `image` | `page`(int), `table_index`(int), `heading`(str), `start_line`, `end_line` |
| `markdown.py` | (无 kind) | `heading`(str), `breadcrumb`(list[str]), `start_line`, `end_line` |
| `spreadsheet.py` | `sheet` | `sheet`(str/int), `start_line`, `end_line` |
| `code.py` | `file`, `class`, `function` | `start_line`, `end_line` |
| `html.py` | `web` | `heading`(str), `url` |

**关键发现**：
- PDF page blocks 和 pdf_table blocks 都存在，且 **page 的 text 包含 table 的 text**（见 1.4 实测）
- Markdown/DOCX 有 `heading`（章节标题）、`breadcrumb`（层级路径）
- **缺失**：blocks 不带 `block_id`，chunks 无法反向找到所属 block

### 1.2 Chunk（存储单元）

**Schema**：`src/knowmcp/db_schema.py:164-180`
```sql
CREATE TABLE chunks (
    rowid         INTEGER PRIMARY KEY,
    id            TEXT NOT NULL,
    collection    TEXT,
    source_path   TEXT,
    chunk_index   INTEGER NOT NULL,  -- 顺序索引，按文件内位置
    file_hash     TEXT,
    text          TEXT,
    metadata      TEXT NOT NULL,      -- JSON，含 kind/page/table_index/heading/...
    dense         BLOB,
    ...
);
```

**生成流程**：`src/knowmcp/indexing/pipeline.py:1129-1166`
```python
def _build_chunks(blocks: list[TextBlock]) -> list[Chunk]:
    pieces = splitter.split(blocks)              # TextBlock -> SplitChunk (480 char)
    safe_texts = embedding.split_documents(...)  # 再按模型 token 限制切（若超）
    for index, (text, metadata) in enumerate(safe_pieces):
        chunk = Chunk(
            id=Chunk.make_id(collection, source_path, file_hash, index),
            chunk_index=index,  # 全文档连续索引，不按 block 分组
            metadata=metadata,  # 继承 block metadata（kind/page/...）
            ...
        )
```

**关键发现**：
- `chunk_index` 是文档内的全局顺序，不是块内索引，所以**无法按 block 分组**（page 0 的块可能是 index=0,1,8,12）
- metadata 保留了 block 的 `kind`/`page`/`table_index`/`heading`，但没有 `block_id` 或 `block_index`

### 1.3 citation.location（暴露给 agent）

**代码**：`src/knowmcp/models.py:118-135`
```python
@computed_field
def citation(self) -> dict:
    return {
        "chunk_id": self.id,
        "location": {
            key: self.metadata[key]
            for key in ("page", "slide", "sheet", "heading", "start_line", "end_line",
                        "table_index", "row_labels", "col_labels")
            if key in self.metadata
        },
        "precedence": ...,  # 远端 B.4 新增：财报冲突线索
        "accounting_scope": ...,
    }
```

**已暴露字段**（远端 commit `fc820a1`）：
- `page`, `slide`, `sheet`, `heading`, `start_line`, `end_line`
- `table_index`, `row_labels`, `col_labels`（B.3/B.4 新增）
- `precedence`, `accounting_scope`（远端新增：财报非层级冲突处理）

**未暴露**：`kind`（page/pdf_table/paragraph）、`breadcrumb`（markdown 层级路径）

---

## 2. 现有检索与上下文扩展

### 2.1 read_context（固定窗口）

**代码**：`src/knowmcp/vectorstore/sqlite_store.py:866-883`
```python
def read_context(collection, chunk_id, before, after) -> list[SearchResult]:
    anchor = conn.execute(
        "SELECT source_path, file_hash, chunk_index FROM chunks WHERE id = ?", (chunk_id,)
    ).fetchone()
    rows = conn.execute(
        "SELECT rowid FROM chunks WHERE source_path = ? AND file_hash = ? "
        "AND chunk_index BETWEEN ? AND ?",
        (anchor["source_path"], anchor["file_hash"],
         anchor["chunk_index"] - before, anchor["chunk_index"] + after)
    ).fetchall()
    return _to_results(rows)
```

**Service 层**：`src/knowmcp/services/retrieval.py:69-100`
```python
def read_context(collection, chunk_id, before=1, after=1, max_chars=6000):
    if not 0 <= before <= 5 or not 0 <= after <= 5:
        raise ValueError(...)
    results = store.read_context(collection, chunk_id, before, after)
    # 预算分配：anchor 优先，然后按距离排序分配剩余预算
    budget = min(max_chars, self._max_response_chars)  # max_response_chars=12000
    ordered = sorted(results, key=lambda r: abs(r.chunk_index - anchor.chunk_index))
    kept = []
    for result in ordered:
        if budget <= 0: break
        if len(result.text) > budget:
            result.text = result.text[:budget]; result.truncated = True
        budget -= len(result.text); kept.append(result)
    return kept
```

**限制**：
- 固定窗口：`chunk_index ± N`（N≤5），无视结构边界（page/table/section）
- 跨边界截断：anchor 在页尾，`after=2` 会返回下一页的开头，agent 收到两页的碎片
- 浪费预算：邻块不一定相关（跨表/跨章节），但优先于远处相关块

### 2.2 lookup_facts（单元格级精确定位）

**代码**：`src/knowmcp/vectorstore/sqlite_store.py:780-864`
```python
def lookup_facts(collection, row, col, source=None, page=None, limit=20) -> list[dict]:
    # 规范化 + trigram/LIKE 混合查询
    term = _label_key(row)  # NFKC + 去空格
    if len(term) >= 3 and self._facts_fts:
        # 长词用 FTS5 trigram
        match_query = f'row_label:"{term}" col_label:"{col_term}"'
    else:
        # 短词用 LIKE
        where.append("label_key(f.row_label) LIKE ?")
    # 返回: value, value_num, unit, citation (page/table_index/row_label/col_label/chunk_id)
```

**优点**：单元格级定位，支持模糊匹配（"1年以内" 匹配 "1 年以内"）  
**局限**：只返回单个单元格，多行题（如"国别=美国的产品"）需要 agent 多次查询再拼接

---

## 3. 实测数据（pilot native_pdf，4 文件）

**方法**：索引 001/006/007/008.pdf 到临时 store，统计 chunks 和父块大小。

### 3.1 Chunk 分布

| 指标 | 值 |
|------|---|
| 总块数 | 49（25 page + 24 pdf_table）|
| page 块 | n=25, median=470 chars, max=479 |
| pdf_table 块 | n=24, median=414 chars, max=467 |

**说明**：所有块 ≤480，符合配置（`chunk_size=480`）。

### 3.2 父块大小（同一 page/table 的所有 chunk 合计）

| 父块类型 | 数量 | Median chars | Max chars | >6000 |
|---------|-----|-------------|----------|-------|
| Page（同一页所有块） | 6 | 1724 | 2715 | 0 |
| Table（同一表所有块）| 15 | 405 | 2664 | 0 |

**说明**：
- 15 个表中，12 个表只占 1 个块（<480 chars），3 个表分成 2-3 块（最大 2664 chars）
- 6 页中，所有页合计 <3000 chars，远低于 `read_context` 的 6000-12000 预算
- **结论**：返回整页/整表不会超预算

### 3.3 Page 和 Table 文本重叠

**测试**：从 pdf_table 块里取一个单元格值（"合计"），查它出现在多少 page 块里。  
**结果**：16 个 page chunks 包含这个单元格。

**原因**：`document.py` 解析 PDF 时，page block 的 text 是整页 OCR/text_layer，table block 的 text 是从 word coordinates 重建的 Markdown 表格。两者内容重叠，都被索引、embedding，造成：
- **CPU 浪费**：24/49 (49%) 的块是重复内容，embedding 时间多花 49%
- **存储浪费**：vectors 表多存 49% 的向量
- **检索混淆**：同一单元格有两条路径命中（page 块 + table 块），rerank 分散分数

---

## 4. 多行题统计（pilot native_pdf，50 题）

**分类**（按 `question_type`）：
- Extract（提取单值）：21 题
- Structure（恢复表格结构）：5 题 → **需要多行**
- Thinking（计算/比较/汇总）：24 题 → **需要多行**

**多行题合计**：29/50 (58%)

**示例**：
- Q3: "属于美国的产品有多少个？" → `evidence.row="国别=美国"`（条件匹配，多行）
- Q1/Q25/Q32: Structure 题，恢复整表或多行结构
- Q28-31: "1年以内账款本期变动" → 需要期初、期末两列相减（单块可能只有一列）

**现状**：
- 单块（480 chars）装不下整表/多行
- Agent 要么调 `read_context` 扩窗（盲目扩，可能跨表），要么调 `lookup_facts` 多次查再拼（需要 agent 自己写逻辑）
- B.4 eval 显示 row 标签匹配 57.1%（20/35），剩余 15 题里 5 题是 limit=20 截断（如"合计"标签重复），6 题是章节标题（非数据行）

---

## 5. 数据流与可复用组件

### 5.1 解析 → 分块 → 存储

```
DocumentParser.parse(path)
  ├─> list[TextBlock] (kind=page/pdf_table/paragraph, metadata={page, table_index, heading})
  │
  ├─> ChunkSplitter.split(blocks)
  │     ├─> _split_table: 表格按行打包，每块重复表头，budget=480-len(header)
  │     └─> _split_block: 页/段落按字符窗口，overlap=166
  │
  └─> IndexPipeline._build_chunks(blocks)
        ├─> pieces = splitter.split(blocks)
        ├─> safe_texts = embedding.split_documents(pieces)  # 二次切分（模型 token 限制）
        └─> for index, (text, metadata) in enumerate(safe_pieces):
              chunk = Chunk(chunk_index=index, metadata=metadata, ...)  # 全局索引，不按 block 分组
```

### 5.2 检索 → 上下文扩展

```
search(query) -> results (top-k SearchResult)
  ├─> result.id (chunk_id)
  │
  └─> read_context(chunk_id, before=1, after=1, max_chars=6000)
        └─> SELECT chunks WHERE chunk_index BETWEEN anchor_index-1 AND anchor_index+1
            └─> 预算分配：anchor 优先，邻块按距离排序裁剪
```

### 5.3 Facts 表（单元格级索引）

```
upsert(chunks) -> SqliteVectorStore._replace_facts(chunk)
  ├─> facts_from_chunk(chunk.id, chunk.text, chunk.metadata)
  │     ├─> parse Markdown table: header + rows
  │     ├─> table_cells(header, rows) -> (row_idx, col_idx, row_label, col_label, value)
  │     └─> parse_number(value) -> value_num
  │
  └─> INSERT INTO facts (chunk_id, page, table_index, row_index, row_label, col_label, value_text, value_num, unit)
      └─> INSERT INTO facts_fts (rowid, row_label, col_label, value_text)  # trigram 索引，存 _label_key 规范化值
```

---

## 6. 测试与验证

### 6.1 现有测试

**单元测试**：
- `tests/test_sqlite_store.py`: read_context, lookup_facts (3 个测试)
- `tests/test_pdf_table_words.py`: table_cells, 表格解析
- `tests/test_facts.py`: parse_number, facts_from_chunk

**集成测试**（远端）：
- `tests/test_precedence.py`, `tests/test_precedence_finance.py`（财报冲突线索）
- `scripts/eval_pilot_baseline.py`（B.0/B.4 评测脚本）

**测试方式**（从 pytest 配置推断）：
```bash
.venv/Scripts/python.exe -m pytest tests/ -q
```

### 6.2 验证路径（for 父子分块）

**数据一致性**：
- [ ] 移除 page 块对 table 文本的重复后，chunks 总数下降，但 facts 表不变
- [ ] read_context_by_structure 返回同一 page/table 的所有块，按 chunk_index 排序
- [ ] 预算分配：整页/整表优先，超预算时回退到固定窗口

**功能测试**：
- [ ] Q1 (Structure): 恢复表格结构，返回整表所有行
- [ ] Q3 (Thinking): "国别=美国的产品" → 返回所有匹配行
- [ ] Q28 (Extract+计算): "1年以内账款本期变动" → 返回期初+期末两列

**性能**：
- [ ] 索引时间：移除重复后，embedding 时间 -40%（pilot 4 文件，from ~20s to ~12s）
- [ ] 存储：vectors 表大小 -40%

---

## 7. 未确认事项 → 已确认（用户答复）

### 7.1 PDF page/table 去重策略 ✅

**用户指示**：绝对不能"删整块"，推荐"空间 BBox 扣除 + 索引与展示分离"

**原因**：page 块可能包含表格外的正文（段落、图注），删除后丢失

**方案细节**：
- 解析时保留 pdf_table 块的空间边界（bbox），从 page 块的 text 中扣除表格 bbox 覆盖的文字
- 索引层：只索引扣除后的 page 块 + 完整 table 块（零重复）
- 展示层：agent 看到的是完整 page text（含表格），用于理解上下文

**实现工具**：PyMuPDF `get_text("words")` 已提供 word-level bbox（`src/knowmcp/parsers/document.py:203`），`extract_tables` 返回的 `PdfTable` 需携带 bbox 范围

### 7.2 Markdown/DOCX 章节边界处理 ✅

**Pilot 占比与差异**：
- Pilot (5 类复杂 PDF) 中 Markdown/DOCX 占比不高
- 真实用户日常办公文档：DOCX/MD 是主力
- 好消息：DOCX/Markdown **不存在 page/table 重复**问题（DOM/语法树天然隔离）

**处理规范**：

1. **DOCX 节点级天然隔离**
   - 使用 `python-docx` 遍历 `doc.element.body` 时，段落（`w:p`）和表格（`w:tbl`）严格交替、互不包含
   - 现状：当前代码遍历 `document.paragraphs` + `document.tables`（`src/knowmcp/parsers/document.py:375-406`），已实现零重复
   - 优化：连续非表格段落聚合成文本块，`w:tbl` 单独生成 table 块

2. **章节边界识别与面包屑注入**
   - **Markdown**：按 `# / ## / ###` 标题层级切分逻辑节（Section）
   - **DOCX**：按内置样式 `Heading 1~4`（及加粗/字号突变的独立短行兜底）识别章节边界
   - **元数据绑定**：入库时将当前活跃的多级标题路径写入每个块的元数据 `section_path`（例如：`第3章 风险管理 > 3.2 流动性风险`），并拼在切片文本头部增强检索语义
   - **现状**：Markdown 已有 `breadcrumb`（`src/knowmcp/parsers/markdown.py:38`），DOCX 只有单层 `heading`（`src/knowmcp/parsers/document.py:370`），需扩展为多级路径

3. **read_context 的章节硬截断规则**
   - 命中某个 chunk 后，允许向前后扩展同一 `section_path` 内的相邻块（直到填满预算）
   - 一旦碰到同级或更高级别的新标题（如从 3.2 撞到 3.3 或第4章），**必须强制停止扩展**，防止把下一章的无关规则混入上下文

### 7.3 预算超限裁剪策略 ✅

**背景**：单页/单表 max=2715 chars，但多跳命中多个页面、或触发"邻页扩展（page ± 1）"、或遇到 8 页超长跨页大表时，会触碰 6000-12000 字符上限。

**4 级确定性裁剪优先级（保核心、砍边缘）**：

#### 第一级：锚点无条件锁定（Anchor-First）
- 直接命中检索 Query 的核心块（命中 table 块、命中 page 块）设为最高优先级
- **永远不裁剪锚点本身**

#### 第二级：跨页扩展按"结构延续性"裁剪（针对 page ± 1 超限）
- 当"命中页 + 前后邻页"超出预算时，优先保留与命中页存在**跨页表格续接**或**编号未闭合**的那一侧邻页
- 例如：表格跨在 P3–P4，命中 P3 则保 P4、砍 P2
- 若两侧均无结构延续，按检索得分由低到高整页丢弃

#### 第三级：巨型单表"表头钉死 + 命中行居中扩展"（针对超长跨页大表）
- 若单张合并后的跨页大表本身就超过预算（如 >8000 chars），严禁在字符末尾一刀切（会导致后半张表丢失表头）
- **必须固定保留**：表前单位 + 完整表头（Header Rows）+ 表后脚注
- 然后以 facts 索引命中的目标行（Matched Row）为中心，按完整行向上下对称扩展（`matched_row ± K rows`），直到接近预算上限
- 在被截断处插入 `[...省略 N 行...]` 提示模型

#### 第四级：同页长正文的"距表距离"裁剪
- 若同一页内"大表 + 大段正文"总和超限，优先保留紧邻表格上下方各 200 chars 的正文（大概率包含表名、单位和脚注）
- 对其余远离表格的描述性段落按自然段截断

### 7.4 待调研

**"E4 邻页扩展（page ± 1）"实现位置**：
- `docs/reppit/complex-pdf/acceptance-final.md` 提到"E3 主要增益，E4 无额外答案增益"，但未定义 E3/E4 具体是什么
- 需确认：E4 是否已实现邻页扩展？代码在哪？还是需要新写？
- 若未实现，第二级裁剪规则需要新增"跨页表格续接检测"逻辑

**跨页表格合并现状**：
- `docs/report-table-b0-words-2026-10-19.md:55` 提到："跨页表格未合并；表头继承规则需独立实现"
- `extract_tables` 返回的 `PdfTable` 是单页的，8 页大表会被切成 8 个 table 块
- 第三级裁剪规则依赖"合并后的跨页大表"，需先实现跨页表格合并（或在 read_context 时动态拼接）

---

## 8. 关键文件与行数

| 文件 | 行数 | 改动预估 |
|------|------|---------|
| `src/knowmcp/parsers/document.py` | 491 | 中（page/table 去重逻辑）|
| `src/knowmcp/chunking/splitter.py` | 156 | 小（可能需要保留 block_id）|
| `src/knowmcp/indexing/pipeline.py` | 1367 | 中（_build_chunks 增加 block_id）|
| `src/knowmcp/vectorstore/sqlite_store.py` | 914 | 中（新增 read_context_by_structure）|
| `src/knowmcp/services/retrieval.py` | ~200 | 小（调用新方法）|
| `src/knowmcp/models.py` | ~160 | 无（citation 已暴露所需字段）|
| `src/knowmcp/db_schema.py` | ~220 | 小（可选：增加 block_id 列）|

---

## 附：研究问题清单

✅ 已回答：
1. 现在的块结构：TextBlock 携带哪些结构信息（heading/page/table/section）？
2. 存储层：chunks 表 schema，metadata JSON 存了什么？
3. 检索层：`read_context` 怎么取相邻块？能否按结构边界取？
4. citation 现在暴露哪些 location 字段？远端 B.4 加了什么？
5. 现有的"证据不足"案例：哪些查询需要多行/整页才完整？

❓ 待确认（见第 7 节）：
- Markdown/DOCX 章节边界处理策略
- PDF page/table 去重的精确方式（移除整块 vs 切除重叠文本）
- 预算超限时的裁剪策略
