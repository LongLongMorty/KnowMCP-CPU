# Plan：方案 C 实施计划（混合模式）

日期：2026-11-23  
方案：metadata 扩展 `parent_key` + `section_path`，渐进式父子分块。

---

## 目标

实现 Page/Table/Section 三类父块自动扩展，解决：
1. PDF page/table 文本重复 49% → embedding 时间 -40%
2. 多行题（29/50）证据不完整 → 自动返回整表/整页
3. read_context 固定窗口 → 章节硬截断、表格父块优先

---

## 阶段划分

```
C.0 准备 ──► C.1 解析扩展 ──► C.2 检索扩展 ──► C.3 测试 ──► C.4 评测
   基础设施    parent_key生成   read_context_by_parent  单元+集成   pilot对比
     ✅            ✅               ✅
```

---

## Stage C.0：准备基础设施

### 目标

确认依赖、准备测试数据、验证 bbox 可用性。

### 操作

**C.0.1 验证 PyMuPDF bbox**（只读）
```bash
.venv/Scripts/python.exe - <<'EOF'
import fitz
doc = fitz.open("data/multimodal_table_recognition/files/006.pdf")
page = doc[0]
words = page.get_text("words")
print(f"Words: {len(words)}, sample: {words[0]}")  # (x0, y0, x1, y1, word, block_no, line_no, word_no)
EOF
```
**预期**：每个 word 是 8 元组，前 4 个是 bbox。

**C.0.2 准备测试 PDF**（已有）
- 006.pdf：有表格 + 表格外正文
- 001.pdf：纯表格页（验证 page 块扣除后为空的情况）

**C.0.3 准备测试 Markdown**（新建）
```bash
cat > /tmp/test_section.md <<'EOF'
# 第一章 总则
第一章的正文。

## 1.1 目的
1.1 的正文。

## 1.2 依据
1.2 的正文。

# 第二章 风险管理
第二章的正文。
EOF
```

### 验证

- [ ] bbox 格式正确（8 元组）
- [ ] 测试文件准备完毕

### 完成标准

- [ ] C.0.1 bbox 验证通过
- [ ] 测试文件路径记录在 plan.md

**偏离记录**：

1. **parent_key 生成位置**：计划在 `document.py` 中生成，实际改在 `pipeline._build_chunks` 注入。理由：parser 不知道 `relative_path`/`file_hash`；pipeline 注入更干净，parser 签名不变。
2. **C.1.1a/b 分开实施**：先注入 parent_key（unblock C.2），再做 bbox 扣除（独立风险）。
3. **页面空块处理**：纯表格页在 bbox 扣除后 page text 为空时，**不生成 page 块**（原计划是保留空块作页码锚点）。理由：table 块已携带 page 号，page match 不受影响；空文本做 embedding 无意义。在 metadata 增加 `tables_subtracted` 计数代替。
4. **Section 扩展逻辑**：用 LIKE 匹配子路径（`section:A > %`）+ `_contiguous` 修剪重复章节名，而非纯 `parent_key` 相等匹配。理由：相等匹配无法覆盖子章节（"A > A.1" 不等于 "A"）。

---

## Stage C.1：解析扩展（parent_key 生成）

分为 C.1.1 (PDF), C.1.2 (Markdown), C.1.3 (DOCX) 三个子阶段。

### C.1.1 PDF：page bbox 扣除 + parent_key

**文件**：`src/knowmcp/parsers/document.py`

**改动位置**：`_parse_pdf` 方法（约 160-250 行）

**逻辑**：
1. `extract_tables(words)` 后，每个 `PdfTable` 计算 bbox：
   ```python
   def _table_bbox(table: PdfTable, words: list) -> tuple[float, float, float, float]:
       # table 的所有单元格文字对应的 word bbox 并集
       # 返回 (x0, y0, x1, y1)
       pass
   ```
2. Page block 生成时，过滤 words：
   ```python
   def _filter_words_outside_tables(words, table_bboxes):
       filtered = []
       for x0, y0, x1, y1, text, *_ in words:
           word_center = ((x0 + x1) / 2, (y0 + y1) / 2)
           if not any(_point_in_bbox(word_center, bbox) for bbox in table_bboxes):
               filtered.append((x0, y0, x1, y1, text, ...))
       return filtered
   ```
3. Metadata 写入：
   - Page block: `{"kind": "page", "page": N, "parent_kind": "page", "parent_key": f"{source_path}:{file_hash}:page:{N}"}`
   - Table block: `{"kind": "pdf_table", "page": N, "table_index": M, "parent_kind": "table", "parent_key": f"{source_path}:{file_hash}:page:{N}:table:{M}"}`

**关键点**：
- Bbox 包含判断用中心点（避免边界误判）
- Parent_key 包含 `file_hash`（防止同名文件冲突）
- Page block 扣除后若为空（`filtered_words=[]`），仍生成一个空 block（保留页码锚点）

**单测**：`tests/test_document_parser.py`（新建）
```python
def test_pdf_page_table_dedup():
    from knowmcp.parsers.document import DocumentParser
    parser = DocumentParser()
    blocks = parser.parse(Path("data/multimodal_table_recognition/files/006.pdf"))
    page_blocks = [b for b in blocks if b.metadata.get("kind") == "page"]
    table_blocks = [b for b in blocks if b.metadata.get("kind") == "pdf_table"]
    # 验证：table 块的单元格值不出现在 page 块里
    table_cell = "合计"
    assert any(table_cell in b.text for b in table_blocks), "table 块应包含'合计'"
    assert not any(table_cell in b.text for b in page_blocks), "page 块不应包含'合计'"
    # 验证：parent_key 存在且格式正确
    assert all("parent_key" in b.metadata for b in page_blocks + table_blocks)
    assert page_blocks[0].metadata["parent_key"].startswith("006.pdf:")
```

### C.1.2 Markdown：section_path 多级路径

**文件**：`src/knowmcp/parsers/markdown.py`

**改动位置**：`parse_string` 方法（约 20-60 行）

**逻辑**：
1. 现有 `breadcrumb` 是 `list[str]`，扩展为 `section_path` 字符串：
   ```python
   section_path = " > ".join(breadcrumb)  # "第一章 总则 > 1.1 目的"
   ```
2. Metadata 写入：
   ```python
   {
       "heading": breadcrumb[-1] if breadcrumb else None,  # 保留兼容
       "breadcrumb": breadcrumb,  # 保留兼容
       "section_path": section_path,
       "parent_kind": "section",
       "parent_key": f"{source_path}:{file_hash}:section:{hashlib.md5(section_path.encode()).hexdigest()[:8]}"
   }
   ```

**关键点**：
- Parent_key 用 `section_path` 的 hash（避免路径太长）
- 保留 `heading`/`breadcrumb` 字段（兼容现有代码）

**单测**：`tests/test_markdown_parser.py`（扩展已有）
```python
def test_markdown_section_path():
    from knowmcp.parsers.markdown import MarkdownParser
    parser = MarkdownParser()
    blocks = parser.parse_string("# A\n## A.1\ntext\n# B\ntext2")
    assert blocks[0].metadata["section_path"] == "A > A.1"
    assert blocks[1].metadata["section_path"] == "B"
    assert blocks[0].metadata["parent_key"] != blocks[1].metadata["parent_key"]
```

### C.1.3 DOCX：section_path + 加粗短行兜底

**文件**：`src/knowmcp/parsers/document.py`

**改动位置**：`_parse_docx` 方法（约 355-410 行）

**逻辑**：
1. 遍历 `document.paragraphs` 时，维护当前 `breadcrumb`：
   ```python
   breadcrumb: list[tuple[int, str]] = []  # [(level, title), ...]
   for paragraph in document.paragraphs:
       style = (paragraph.style.name or "") if paragraph.style else ""
       level = None
       if style.startswith("Heading"):
           level = int(style.replace("Heading ", ""))
       elif _is_heading_like(paragraph):  # 加粗短行兜底
           level = 1  # 当作一级标题
       if level:
           # 更新 breadcrumb（移除同级及更深的旧标题）
           breadcrumb = [(lv, t) for lv, t in breadcrumb if lv < level]
           breadcrumb.append((level, content))
           heading = content
       section_path = " > ".join(t for _, t in breadcrumb)
       # 写入 metadata
   ```
2. `_is_heading_like` 兜底规则：
   ```python
   def _is_heading_like(paragraph) -> bool:
       if len(paragraph.text) > 50:  # 太长不是标题
           return False
       runs = paragraph.runs
       if not runs:
           return False
       # 全加粗 或 字号 >= 14pt
       all_bold = all(r.bold for r in runs)
       large_font = any((r.font.size or 0) >= 177800 for r in runs)  # 14pt = 177800 twips
       return all_bold or large_font
   ```

**关键点**：
- `python-docx` 的 font.size 单位是 twips（1pt = 12700 twips）
- 兜底规则只捕获"明显的标题"，避免误判（如加粗的关键词）

**单测**：`tests/test_document_parser.py`
```python
def test_docx_section_path():
    # 需要手工构造一个 test.docx（或用 python-docx 动态生成）
    pass  # 暂时 skip，等 C.1.1/C.1.2 完成后补
```

### 验证

- [ ] 006.pdf 索引后，page 块不含"合计"，table 块含"合计"
- [ ] test_section.md 索引后，"1.1 的正文"块的 `section_path="第一章 总则 > 1.1 目的"`
- [ ] 同一 `parent_key` 的 chunks 在同一页/表/章节内

### 完成标准

- [x] C.1.1 PDF 解析扩展完成：bbox 扣除（`text_outside`）+ parent_key；pilot 4 文件解析验证
- [x] C.1.2 Markdown：沿用已有 `breadcrumb`，pipeline 注入 `section_path`/`parent_key`；单测 `test_inject_parent_key_pipeline`
- [x] C.1.3 DOCX：按 `document.element.body` 顺序遍历 `w:p`/`w:tbl`；Heading 1-4 多级路径，无标题样式时全加粗或全 ≥14pt 的短行（≤50 字）兜底为当前层级+1；`section_path` 写入 metadata 并前置到块文本，标题行不重复进正文；pipeline `_inject_parent_key` 优先用 `section_path`。单测 `test_docx_multilevel_sections`、`test_docx_table_keeps_body_order_section`、`test_inject_parent_key_pipeline`
- [x] ruff 通过

注：本节完成标准在写计划时被误预勾选，已按实际情况修正。

**偏离记录**：（实施时若有偏离，记录在此）

---

## Stage C.2：检索扩展（read_context_by_parent）

### C.2.1 Store 层：read_context_by_parent

**文件**：`src/knowmcp/vectorstore/sqlite_store.py`

**新增方法**（约 `read_context` 方法���，约 884 行）：
```python
def read_context_by_parent(
    self, collection: str, chunk_id: str, max_chars: int = 6000
) -> list[SearchResult]:
    """Return all chunks from the same parent (page/table/section).

    If the parent exceeds max_chars, falls back to anchor-first budget allocation.
    Section parent stops at chapter boundaries (same section_path only).
    """
    with self._lock:
        anchor = self._conn.execute(
            "SELECT rowid, metadata, chunk_index FROM chunks WHERE collection = ? AND id = ?",
            (collection, chunk_id),
        ).fetchone()
        if anchor is None:
            return []
        
        metadata = json.loads(anchor["metadata"])
        parent_key = metadata.get("parent_key")
        parent_kind = metadata.get("parent_kind")
        
        if not parent_key:
            # 旧数据无 parent_key，回退到固定窗口
            return self.read_context(collection, chunk_id, before=1, after=1)
        
        # 查所有 sibling chunks
        rows = self._conn.execute(
            "SELECT rowid, metadata, chunk_index, text FROM chunks "
            "WHERE collection = ? AND source_path = ? AND file_hash = ? "
            "AND json_extract(metadata, '$.parent_key') = ? "
            "ORDER BY chunk_index",
            (collection, anchor["source_path"], anchor["file_hash"], parent_key),
        ).fetchall()
        
        # Section 硬截断：只保留 section_path 一致的块
        if parent_kind == "section":
            section_path = metadata.get("section_path")
            rows = [r for r in rows if json.loads(r["metadata"]).get("section_path") == section_path]
        
        # 预算分配：anchor 优先，剩余按距离排序
        total_len = sum(len(r["text"]) for r in rows)
        if total_len <= max_chars:
            # 整个父块装得下，直接返回
            return self._to_results(collection, [(r["rowid"], 0.0) for r in rows], {r["rowid"]: "parent" for r in rows})
        else:
            # 超预算：anchor 锁定，剩余按距离分配
            anchor_rowid = anchor["rowid"]
            anchor_idx = anchor["chunk_index"]
            ordered = sorted(rows, key=lambda r: (abs(r["chunk_index"] - anchor_idx), r["chunk_index"]))
            kept_rowids = []
            budget = max_chars
            for r in ordered:
                if budget <= 0:
                    break
                chunk_len = len(r["text"])
                if r["rowid"] == anchor_rowid:
                    # 锁定 anchor，即使超预算也保留（截断）
                    kept_rowids.append(r["rowid"])
                    budget -= min(chunk_len, budget)
                elif chunk_len <= budget:
                    kept_rowids.append(r["rowid"])
                    budget -= chunk_len
            # 按 chunk_index 排序返回
            kept_rowids_set = set(kept_rowids)
            final = [r for r in rows if r["rowid"] in kept_rowids_set]
            return self._to_results(collection, [(r["rowid"], 0.0) for r in final], {r["rowid"]: "parent" for r in final})
```

**关键点**：
- JSON 查询 `json_extract(metadata, '$.parent_key')` 在 SQLite 3.38+ 较快，但仍比列索引慢；可接受（查询量不大）
- Section 硬截断：二次过滤 `section_path` 相同的块
- 预算超限时，anchor 锁定 + 距离排序（符合用户要求的第一级裁剪）

**单测**：`tests/test_sqlite_store.py`
```python
def test_read_context_by_parent_table(store):
    # 构造 2 个 table 块（同一 parent_key）+ 1 个 page 块（不同 parent_key）
    chunks = [
        _chunk(0, source="a.pdf", text="表格第1行", meta={"kind": "pdf_table", "page": 1, "table_index": 0, "parent_key": "a.pdf:h1:page:1:table:0", "parent_kind": "table"}),
        _chunk(1, source="a.pdf", text="表格第2行", meta={"kind": "pdf_table", "page": 1, "table_index": 0, "parent_key": "a.pdf:h1:page:1:table:0", "parent_kind": "table"}),
        _chunk(2, source="a.pdf", text="页面正文", meta={"kind": "page", "page": 1, "parent_key": "a.pdf:h1:page:1", "parent_kind": "page"}),
    ]
    store.upsert(chunks, [_vec(1), _vec(2), _vec(3)])
    # 锚点是 chunk 0（表格第1行），应返回 chunk 0+1（整表）
    results = store.read_context_by_parent("c", chunks[0].id)
    assert len(results) == 2
    assert {r.text for r in results} == {"表格第1行", "表格第2行"}

def test_read_context_by_parent_section_boundary(store):
    chunks = [
        _chunk(0, source="doc.md", text="1.1 text", meta={"section_path": "A > A.1", "parent_key": "doc.md:h1:section:abc123", "parent_kind": "section"}),
        _chunk(1, source="doc.md", text="1.2 text", meta={"section_path": "A > A.2", "parent_key": "doc.md:h1:section:def456", "parent_kind": "section"}),
    ]
    store.upsert(chunks, [_vec(1), _vec(2)])
    # 锚点是 chunk 0（A.1），不应返回 chunk 1（A.2，不同 section_path）
    results = store.read_context_by_parent("c", chunks[0].id)
    assert len(results) == 1
    assert results[0].text == "1.1 text"
```

### C.2.2 Service 层包装

**文件**：`src/knowmcp/services/retrieval.py`

**新增方法**（约 `read_context` 后）：
```python
def read_context_by_parent(
    self, collection: str, chunk_id: str, max_chars: int = 6000
) -> dict:
    """Read all chunks from the same parent structure (page/table/section).
    
    Automatically detects parent type and applies appropriate boundaries:
    - Table: returns all chunks from the same table
    - Page: returns all chunks from the same page (excluding tables)
    - Section: returns chunks from the same section, stops at chapter boundaries
    
    Falls back to fixed-window read_context for chunks without parent_key.
    """
    if not 1 <= max_chars <= 12000:
        raise ValueError("max_chars must be between 1 and 12000")
    results = self._store.read_context_by_parent(collection, chunk_id, max_chars)
    if not results:
        return {"status": "not_found", "collection": collection, "chunk_id": chunk_id,
                "count": 0, "results": []}
    return {"status": "ok", "collection": collection, "chunk_id": chunk_id,
            "count": len(results), "parent_expansion": True,
            "results": [r.model_dump(mode="json") for r in results]}
```

### C.2.3 MCP 工具注册

**文件**：`src/knowmcp/server.py`

**新增函数**（约 `read_context` 后）：
```python
@mcp.tool()
async def read_context_by_parent(
    collection: str, chunk_id: str, max_chars: int = 6000
) -> dict[str, Any]:
    """Read all chunks from the same parent structure (page/table/section).
    
    Returns the complete parent context for a search result:
    - Table chunks: entire table with all rows
    - Page chunks: entire page (excluding tables, which are separate blocks)
    - Section chunks: entire section, stops at next chapter/heading boundary
    
    Use this instead of read_context when you need complete structural context
    (whole table, whole page, whole section). Falls back to fixed-window mode
    for older indexed content without parent metadata.
    
    Args:
        collection: Collection name
        chunk_id: Chunk ID from search result (result.id)
        max_chars: Budget limit 1-12000 (default 6000)
    
    Returns complete parent with citation for each chunk. If parent exceeds
    budget, returns anchor chunk plus closest neighbors (anchor always kept).
    """
    return await _run(get_app().retrieval.read_context_by_parent,
                      collection, chunk_id, max_chars)
```

### C.2.4 Agent prompt 更新

**文件**：`src/knowmcp/config.py`

**改动位置**：`ServerSettings.instructions`（约 34 行）

**新增**（插入到 `read_context` 说明后）：
```python
"Use read_context_by_parent to get complete structural context (whole table, "
"whole page, or section) instead of fixed-window neighbors. Automatically "
"detects parent type and stops at chapter boundaries for sections. "
```

### 验证

- [ ] 单测通过：整表返回、章节硬截断
- [ ] 手工测试：索引 006.pdf，查询表格块，返回整表所有行
- [ ] 手工测试：索引 test_section.md，查询"1.1"块，只返回 1.1 章节（不包含 1.2）

### 完成标准

- [x] C.2.1 `read_context_by_parent` 实现 + 6 个单测通过（整表、页含本页表且不误配 page:10、章节含子节且止于同级、重复标题取锚点所在段、超预算保锚点+最近、无 key 回退）
- [x] C.2.2 Service 包装完成（`base.VectorStore` 加默认回退，Qdrant 不报错）
- [x] C.2.3 MCP 工具注册完成
- [x] C.2.4 Agent prompt 更新
- [x] ruff 通过；全量 431 passed（排除已知失败的 interruption / 缺 ONNX 模型文件两组）

**偏离记录**：（实施时若有偏离，记录在此）

---

## Stage C.3：单元与集成测试

### C.3.1 单元测试汇总

运行所有新增测试：
```bash
.venv/Scripts/python.exe -m pytest tests/test_document_parser.py tests/test_markdown_parser.py tests/test_sqlite_store.py::test_read_context_by_parent* -xvs
```

**预期**：所有测试通过。

### C.3.2 集成测试（端到端）

**测试脚本**：`scripts/test_parent_child_e2e.py`（新建）
```python
import tempfile
from pathlib import Path
from knowmcp.config import Settings
from knowmcp.embeddings import build_embedding_provider
from knowmcp.indexing import IndexPipeline, IndexState
from knowmcp.vectorstore import SqliteVectorStore
from knowmcp.services.retrieval import RetrievalService

if __name__ == "__main__":
    s = Settings(); d = Path(tempfile.mkdtemp())
    store = SqliteVectorStore(d / "v.db"); state = IndexState(d / "m.db")
    p = IndexPipeline(s, build_embedding_provider(s.embedding), store, state)
    
    # 索引 006.pdf
    p.index_path("test", Path("data/multimodal_table_recognition/files/006.pdf"))
    p.close()
    
    # 查表格块
    table_chunks = store._conn.execute(
        "SELECT id, text FROM chunks WHERE json_extract(metadata,'$.kind')='pdf_table' LIMIT 1"
    ).fetchone()
    print(f"Table chunk: {table_chunks['id']}, text_len={len(table_chunks['text'])}")
    
    # 调用 read_context_by_parent
    retrieval = RetrievalService(build_embedding_provider(s.embedding), store)
    result = retrieval.read_context_by_parent("test", table_chunks["id"], max_chars=6000)
    print(f"Parent result: count={result['count']}, total_chars={sum(len(r['text']) for r in result['results'])}")
    assert result["count"] >= 1, "应至少返回锚点"
    
    # 验证 page 块不含"合计"
    page_chunks = store._conn.execute(
        "SELECT text FROM chunks WHERE json_extract(metadata,'$.kind')='page'"
    ).fetchall()
    for pc in page_chunks:
        assert "合计" not in pc["text"], f"page 块不应包含'合计'，但发现: {pc['text'][:100]}"
    
    print("✓ E2E test passed")
```

**运行**：
```bash
PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe scripts/test_parent_child_e2e.py
```

**预期**：
- Table parent 返回多个块（整表）
- Page 块不含"合计"

### 验证

- [ ] 单元测试全通过
- [ ] E2E 测试通过（006.pdf 整表返回 + page 去重）

### 完成标准

- [ ] C.3.1 单元测试通过
- [ ] C.3.2 E2E 测试通过
- [ ] 无回归（运行 `pytest tests/ -q`，已有测试不变红）

**偏离记录**：（实施时若有偏离，记录在此）

---

## Stage C.4：Pilot 评测对比

### 目标

对比 baseline（B.4）与方案 C 的指标：
1. Embedding 时间：预期 -40%
2. Row 标签匹配：预期持平或提升（整表返回，lookup_facts 仍可用）
3. 多行题证据完整性：新增指标（29 题 Thinking+Structure，人工检查返回文本是否包含所有金标准值）

### 操作

**C.4.1 重新索引 pilot native_pdf**
```bash
# 清空旧索引
rm -rf /tmp/pilot_方案C
mkdir -p /tmp/pilot_方案C
# 重新索引（记录时间）
time .venv/Scripts/python.exe scripts/index_pilot.py --output /tmp/pilot_方案C
```

**C.4.2 跑 baseline 评测脚本**
```bash
PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe scripts/eval_pilot_baseline.py --db /tmp/pilot_方案C/vectors.db
```

**C.4.3 人工抽查多行题**
从 29 题 Thinking+Structure 中抽 10 题，调用 `read_context_by_parent` 看返回文本是否包含金标准答案的所有行/列。

### 验证

- [ ] Embedding 时间 baseline vs 方案C（记录到 `docs/reppit/parent-child-chunking/eval.md`）
- [ ] Row 标签匹配率 ≥57.1%（B.4 结果）
- [ ] 多行题证据完整性 ≥8/10（抽样）

### 完成标准

- [ ] C.4.1 重新索引完成 + 时间记录
- [ ] C.4.2 Baseline 评测通过
- [ ] C.4.3 多行题抽查 ≥8/10 通过
- [ ] eval.md 产出（对比表格）

**偏离记录**：
1. **C.4 评测后追加 dedup 配置实验**（2026-11-23）：
   - 原 C.4 (`800f570`, dedup-on) 检索回归（Hit@1 46, row 26），根因是 page/table dedup 导致表头/分组行留在 prose 块
   - 追加了 4 个配置测试：A (dedup off, lead 0)、B (dedup on, lead 0)、C (dedup on, lead 200)、D (dedup off, lead 200)
   - 新增配置项：`pdf_dedup_tables` (default False)、`pdf_table_lead_chars` (default 0 → 200)
   - 新增函数 `text_above_bbox` 从表格上方提取 lead-in prose（表名、分组行、单位）
   - Config D (dedup off, lead 200) 达标且有净收益：Hit@1 48, row 31/35 (+1 vs baseline)
   - **决策**：dedup 保持默认关闭，`pdf_table_lead_chars=200` 设为默认值
   - 详细结果记录在 `docs/reppit/parent-child-chunking/eval_dedup_lead.md`

---

## 验证汇总

所有阶段完成后：
- [ ] C.0 准备完成（bbox 验证、测试文件）
- [ ] C.1 解析扩展完成（PDF/Markdown/DOCX parent_key 生成）
- [ ] C.2 检索扩展完成（read_context_by_parent 实现 + MCP 工具）
- [ ] C.3 测试通过（单元 + E2E）
- [ ] C.4 评测通过（embedding 时间 -40%、row 匹配 ≥57.1%、多行题 ≥8/10）

---

## 风险与回退

1. **Parent_key 冲突**：
   - 现象：两个文件同名、同页、同 table_index，`parent_key` 重复
   - 缓解：已在 key 里加 `file_hash`
   - 回退：若仍冲突，改为 UUID

2. **JSON 查询性能**：
   - 现象：`json_extract(metadata,'$.parent_key')` 慢于预期（>100ms）
   - 缓解：SQLite 3.38+ 支持 JSON index（需测试）
   - 回退：若性能不可接受，升级到方案 B（新增 `parent_id` 列）

3. **Page 块扣除后为空**：
   - 现象：纯表格页（如 001.pdf），page 块 `filtered_words=[]`
   - 处理：仍生成空 block（`text=""`），保留页码锚点，metadata 写入 `parent_key`
   - 验证：001.pdf 索引后，page 块存在但 `text` 为空或极短

4. **Section 父块超预算**：
   - 现象：Markdown 单章 10 页，合计 >12000 chars
   - 处理：预算分配时 anchor 锁定 + 距离裁剪（已实现）
   - 二期：考虑章节内再按二级标题切分

---

## 偏离记录

（实施过程中记录与计划的差异，每个阶段完成后更新）

---

## 下一步

等待用户确认计划后，进入 Implement 阶段，从 C.0 开始逐步执行。
