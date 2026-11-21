# Plan：方案 B 实施计划（结构化 facts 表）

日期：2026-11-20

---

## 目标

实现单元格级证据追溯：`{page, table_index, row_label, col_label, value}`。

核心改动：新增 `facts` 表 + `facts_fts` trigram 索引 + `lookup_facts` MCP 工具。

---

## 前置条件

1. 表格提取已完成（commit da7576a），同行覆盖率 67%（14/21）
2. SQLite 3.53.1 支持 `tokenize='trigram'`（已验证）
3. 评测集 `answers.pilot.jsonl` 有 101 题，50 题标注了 `evidence.row`

---

## 阶段划分

```
B.0 Baseline ──► B.1 Schema ──► B.2 Extract ──► B.3 Query ──► B.4 Eval
  记录现状       建表+迁移       facts生成      lookup工具     证据质量
     ✅            ✅              ✅              ✅
```

---

## Stage B.0：记录 baseline（当前能力）

### 目标

跑 pilot 集（101 题）检索，记录：
1. Hit@1、Recall@5、MRR@10（检索性能）
2. `citation.location` 字段覆盖率（当前只有 page）
3. 与 `evidence` 金标准的匹配率（page/row/col）

### 操作

1. 索引 `data/multimodal_table_recognition`（26 个 native_pdf）到临时 collection
2. 对 101 道 pilot 题查询，记录 top-5 结果
3. 统计：
   - Hit@1：第一名的 `relative_path` 包含 `evidence.page` 的题数
   - Row 匹配：检索到的 chunk 文本包含 `evidence.row` 标签的题数（当前应该较低，因为 row 在 Markdown 里但不在 metadata）
   - Col 匹配：类似

### 产物

`docs/reppit/evidence-optimization/baseline.md`：
```markdown
## Baseline（方案 B 实施前）

### 检索性能（pilot 101 题）
- Hit@1: X/101 (X%)
- Recall@5: Y/101 (Y%)
- MRR@10: Z

### 证据字段覆盖
- citation.location 有 page: 101/101 (100%)
- citation.location 有 row_label: 0/101 (0%) ← 当前不支持
- citation.location 有 col_label: 0/101 (0%)

### 与金标准匹配
- Page 匹配: A/101 (A%)
- Row 标签匹配: B/50 (B%) ← 只统计标注了 row 的 50 题
- Col 标签匹配: C/1 (C%)
```

### 验证

- baseline.md 存在且有实际数字
- 作为后续对比的参照点

### 完成标准

- [x] baseline.md 文件产出
- [x] 三类指标（检索/覆盖/匹配）都有数字

---

## Stage B.1：建 facts 表 schema

### 目标

在 SQLite 里新增 `facts` 和 `facts_fts` 表，随 chunks 同库。

### 操作

**文件**：`src/knowmcp/db_schema.py`

**改动位置**：`VECTOR_MIGRATIONS` 元组（约 158 行）

**新增 schema**：
```python
_sql("""
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collection TEXT NOT NULL,
    source_path TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    chunk_id TEXT,
    page INTEGER,
    table_index INTEGER,
    row_index INTEGER,
    row_label TEXT,
    col_index INTEGER,
    col_label TEXT,
    value_text TEXT NOT NULL,
    value_num REAL,
    unit TEXT,
    indexed_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_facts_source ON facts (collection, source_path, page);
CREATE INDEX IF NOT EXISTS ix_facts_chunk ON facts (chunk_id);
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(row_label, col_label, value_text, tokenize='trigram');
"""),
```

**迁移逻辑**：
- 迁移序列自动执行（`IndexState` 管理，`pipeline.py` 调用）
- 旧数据库升级时自动建表

### 验证

**测试脚本**（临时）：
```bash
.venv/Scripts/python.exe -c "
import sqlite3, tempfile
from pathlib import Path
from knowmcp.db_schema import VECTOR_MIGRATIONS
db = Path(tempfile.gettempdir()) / 'test_facts.db'
conn = sqlite3.connect(db)
for m in VECTOR_MIGRATIONS: conn.executescript(m)
tables = conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\").fetchall()
print('Tables:', [t[0] for t in tables])
assert 'facts' in [t[0] for t in tables]
assert 'facts_fts' in [t[0] for t in tables]
# Test trigram
conn.execute(\"INSERT INTO facts_fts (rowid, row_label) VALUES (1, '单项计提坏账准备的应收账款')\")
result = conn.execute(\"SELECT rowid FROM facts_fts WHERE facts_fts MATCH '坏账准备'\").fetchone()
print('Trigram match:', result)
assert result == (1,)
db.unlink()
print('✓ Schema test passed')
"
```

### 完成标准

- [x] `db_schema.py` 添加 facts 表定义
- [x] 验证脚本通过（建表成功 + trigram 查询成功）
- [x] ruff/mypy 无警告（ruff 通过；mypy 在 `sqlite_store.py:549/675/681` 有 3 个 Optional 参数类型报错，来自 10 月的 2a5bfefe/4a3fa0b，与 facts 改动无关，未在本阶段修）

---

## Stage B.2：facts 提取与写入

### 目标

索引 pdf_table 时，从 Markdown 解析单元格，写入 facts 表。

### B.2.1：解析单元格

**文件**：`src/knowmcp/parsers/pdf_table_words.py`

**新增方法**：
```python
class PdfTable:
    def cells(self) -> Iterator[tuple[int, int, str, str, str]]:
        """Yield (row_idx, col_idx, row_label, col_label, value)."""
        for row_idx, row in enumerate(self.rows):
            row_label = row[0] if row else ""  # 首列作为行标签
            for col_idx, value in enumerate(row):
                col_label = self.header[col_idx] if col_idx < len(self.header) else ""
                yield (row_idx, col_idx, row_label, col_label, value)
```

**单测**：`tests/test_pdf_table_words.py`

```python
def test_table_cells_iteration():
    table = PdfTable(
        header=["账龄", "期末余额", "期初余额"],
        rows=[
            ["1年以内", "160,112,139.83", "180,032,578.58"],
            ["1-2年", "14,971,288.67", "13,088,572.81"],
        ],
        header_rows=1,
    )
    cells = list(table.cells())
    assert len(cells) == 6  # 2 rows × 3 cols
    assert cells[0] == (0, 0, "1年以内", "账龄", "1年以内")
    assert cells[1] == (0, 1, "1年以内", "期末余额", "160,112,139.83")
```

### B.2.2：写入 facts 表

**文件**：`src/knowmcp/indexing/pipeline.py`

**改动位置**：`_build_chunks()` 方法（约 1122 行），在 chunk 写入循环后

**逻辑**：
```python
# After writing chunks, extract facts from pdf_table blocks
if block.metadata.get("kind") == "pdf_table" and hasattr(block, "_table"):
    table = block._table  # PdfTable 实例（需在 document.py 附带）
    facts = self._extract_facts(collection, candidate, block, table)
    self._write_facts(facts)

def _extract_facts(self, collection, candidate, block, table):
    page = block.metadata.get("page")
    table_index = block.metadata.get("table_index")
    unit = block.metadata.get("table_context", {}).get("unit")
    facts = []
    for row_idx, col_idx, row_label, col_label, value in table.cells():
        value_num = None
        if is_amount(value):  # 来自 pdf_table_words.py
            try:
                value_num = float(value.replace(",", "").replace("，", ""))
            except ValueError:
                pass
        facts.append({
            "collection": collection,
            "source_path": candidate.source_path,
            "file_hash": candidate.file_hash,
            "chunk_id": None,  # 稍后关联
            "page": page,
            "table_index": table_index,
            "row_index": row_idx,
            "row_label": row_label,
            "col_index": col_idx,
            "col_label": col_label,
            "value_text": value,
            "value_num": value_num,
            "unit": unit,
            "indexed_at": time.time(),
        })
    return facts

def _write_facts(self, facts):
    # SQLite INSERT，批量写入
    pass
```

**关键点**：
- `_table` 需要在 `document.py` 生成 pdf_table block 时附带（额外字段，不序列化）
- `chunk_id` 暂时为 None（B.2.3 关联）

### B.2.3：关联 chunk_id

**问题**：facts 的 `chunk_id` 用于 `read_context` 查上下文，但 chunk 写入和 facts 写入是两个循环。

**方案**：
1. chunk 写入后返回 `chunk_id` 列表
2. 按 `(page, table_index, row_index)` 匹配 fact → chunk
   - chunk metadata 有 `table_rows: [start, end]`
   - fact 的 `row_index` 在 `[start, end)` 范围内 → 该 chunk

**改动**：`_build_chunks` 返回值增加 chunk_id 映射，facts 写入时回填。

### 验证

**手工测试**：
```bash
# 索引 006.pdf
.venv/Scripts/python.exe -c "
from pathlib import Path
from knowmcp.config import Settings
from knowmcp.embeddings import build_embedding_provider
from knowmcp.indexing import IndexPipeline, IndexState
from knowmcp.vectorstore import SqliteVectorStore
import tempfile
settings = Settings()
tmpdir = Path(tempfile.mkdtemp())
store = SqliteVectorStore(tmpdir / 'v.db')
state = IndexState(tmpdir / 'm.db')
embedding = build_embedding_provider(settings.embedding)
pipeline = IndexPipeline(settings, embedding, store, state)
stats = pipeline.index_path('test', 'data/multimodal_table_recognition/files/006.pdf')
pipeline.close()
print(f'Indexed {stats.chunks_written} chunks')
# Query facts
import sqlite3
conn = sqlite3.connect(tmpdir / 'v.db')
count = conn.execute('SELECT COUNT(*) FROM facts').fetchone()[0]
print(f'Facts: {count}')
sample = conn.execute('SELECT page, row_label, col_label, value_text FROM facts LIMIT 5').fetchall()
for s in sample: print(s)
assert count > 0
"
```

### 完成标准

- [x] `pdf_table_words.py` 新增 `table_cells()` / `PdfTable.cells()` + 单测通过
- [x] `vectorstore/sqlite_store.py` 在 upsert/delete 时写入/删除 facts（同事务）
- [x] `vectorstore/facts.py` 从 Markdown 解析单元格（支持转义、括号负数、百分号）
- [x] 手工验证：006.pdf 索引后 facts 表有 120 条数据，全部关联到 chunks
- [x] ruff 通过（34 个单测全部通过）

**Commit**: `87f86c6`

---

## Stage B.3：lookup_facts MCP 工具

### 目标

新增 `lookup_facts` 工具，按行列标签查单元格，返回值和完整 citation。

### B.3.1：查询服务

**文件**：`src/knowmcp/services/facts.py`（新建）

**内容**：
```python
class FactsService:
    def __init__(self, store):
        self.store = store  # SqliteVectorStore

    def lookup(self, collection: str, row: str, col: str,
               source: str | None = None, page: int | None = None) -> list[dict]:
        """
        Trigram match row_label and col_label, return cells with citation.
        
        Returns:
          [{"value": "160,112,139.83", "value_num": 160112139.83,
            "citation": {"source_path": "...", "page": 1, "table_index": 0,
                         "row_label": "1年以内", "col_label": "期末余额",
                         "chunk_id": "..."}}, ...]
        """
        conn = self.store._conn  # 访问 SQLite 连接
        query = """
        SELECT f.value_text, f.value_num, f.source_path, f.page, f.table_index,
               f.row_label, f.col_label, f.chunk_id, f.unit
        FROM facts f
        JOIN facts_fts fts ON fts.rowid = f.id
        WHERE f.collection = ?
          AND facts_fts MATCH ?
        """
        params = [collection, f"{row} {col}"]
        if source:
            query += " AND f.source_path LIKE ?"
            params.append(f"%{source}%")
        if page is not None:
            query += " AND f.page = ?"
            params.append(page)
        query += " LIMIT 20"
        
        rows = conn.execute(query, params).fetchall()
        results = []
        for r in rows:
            results.append({
                "value": r[0],
                "value_num": r[1],
                "unit": r[8],
                "citation": {
                    "source_path": r[2],
                    "page": r[3],
                    "table_index": r[4],
                    "row_label": r[5],
                    "col_label": r[6],
                    "chunk_id": r[7],
                },
            })
        return results
```

### B.3.2：MCP 工具

**文件**：`src/knowmcp/server.py`

**新增函数**：
```python
async def lookup_facts(
    collection: str,
    row: str,
    col: str,
    source: str | None = None,
    page: int | None = None,
) -> dict:
    """
    Lookup table cells by row and column labels (trigram fuzzy match).
    
    Args:
        collection: Collection name.
        row: Row label (partial match, e.g. "坏账" matches "单项计提坏账准备").
        col: Column label (partial match, e.g. "期末" matches "期末余额").
        source: Optional file path filter (partial match).
        page: Optional page number filter.
    
    Returns cells with values and full citations (page, table, row, col, chunk_id).
    Use read_context with chunk_id when context is needed.
    """
    facts_service = app.facts  # 需在 app 初始化时创建
    results = await _run(facts_service.lookup, collection, row, col, source, page)
    return {"results": results, "count": len(results)}
```

**注册工具**：在 `build_mcp_app()` 里添加 `lookup_facts` 到 tool list。

### B.3.3：Agent prompt

**文件**：`src/knowmcp/config.py`

**改动位置**：`DEFAULT_AGENT_INSTRUCTIONS`（约 35 行）

**新增段落**：
```python
"For table data, use lookup_facts with row/column labels (supports partial match) "
"to get exact cell values with page/table/row/col citations. "
"Example: lookup_facts('docs', row='坏账', col='期末') finds cells matching both labels. "
```

### 验证

**手工测试**（MCP 调用）：
```bash
.venv/Scripts/python.exe scripts/mcp_call.py lookup_facts '{"collection":"test","row":"1年以内","col":"期末余额"}'
# 预期：返回 006.pdf 的单元格 {"value": "160,112,139.83", "citation": {...}}
```

### 完成标准

- [x] `services/facts.py` 实现查询逻辑（委托给 `SqliteVectorStore.lookup_facts`）
- [x] `server.py` 注册 `lookup_facts` 工具
- [x] `config.py` 更新 agent prompt
- [x] 手工测试：`lookup('1年以内','期末余额')` 返回 160,112,139.83（006.pdf 第 1 页）
- [x] ruff 通过；3 个 lookup_facts 单测通过

**Commit**: `588b8c3`

---

## Stage B.4：端到端评测

### 目标

对比 B.0 baseline，验证证据质量提升。

### 操作

1. 重新索引 `data/multimodal_table_recognition`（facts 表会填充）
2. 重跑 pilot 101 题查询
3. 统计：
   - `citation.location` 新增字段覆盖率（table_index、row_labels、col_labels）
   - 与 `evidence` 金标准的匹配率（page/row/col）
   - `lookup_facts` 工具调用成功率（随机抽 10 题手工调用）

### 产物

`docs/reppit/evidence-optimization/eval.md`：
```markdown
## Eval（方案 B 实施后）

### 检索性能（pilot 101 题）
- Hit@1: X/101 → Y/101 (Δ)
- Recall@5: ...

### 证据字段覆盖
- citation.location 有 page: 101/101 (100%)
- citation.location 有 table_index: Z/101 (Z%)  ← 新增
- citation.location 有 row_labels: W/101 (W%)  ← 新增

### 与金标准匹配
- Page 匹配: A/101 → A'/101 (ΔA)
- Row 标签匹配: B/50 → B'/50 (ΔB)  ← 关键指标
- Col 标签匹配: C/1 → C'/1 (ΔC)

### lookup_facts 工具
- 抽样 10 题手工调用，X/10 返回正确单元格
```

### 验证

- eval.md 存在且数字与 baseline 对比
- Row 标签匹配率显著提升（预期 B/50 → 40+/50）

### 完成标准

- [x] eval.md 产出
- [x] Row 标签匹配率 > baseline（25.7% → 40.0%，+14.3pp）
- [x] lookup_facts 工具可用（抽样 10 题：6/10 直接命中，2/10 需计算差值，1/10 排第 3，1/10 零命中）

---

## 验证汇总

所有阶段完成后：
- [x] B.0 baseline 记录 (Hit@1 96%, row text 25.7%)
- [x] B.1 schema 建表测试通过 (facts + facts_fts trigram)
- [x] B.2 facts 提取，006.pdf 验证通过（120 条 facts，全部关联到 chunks）
- [x] B.3 lookup_facts 工具可调用（短词 LIKE + 长词 trigram，标签 NFKC 去空格匹配）
- [x] B.4 eval 显示证据质量提升（row 匹配 +14.3pp；未达原定 40+/50，见 eval.md）

---

## 风险与回退

1. **facts 表膨胀**：一页 20×5 表 = 100 条 facts
   - 缓解：只提取 pdf_table，跳过 page block
   - 监控：索引时间、数据库大小
2. **trigram 召回噪声**：部分匹配返回多个候选
   - 缓解：限制 LIMIT 20，按相关度排序
   - 回退：如果噪声过多，改用精确匹配 + LIKE
3. **chunk_id 关联错误**：row_index 映射到错误 chunk
   - 验证：B.2 手工测试时检查 chunk_id
   - 回退：如果关联逻辑复杂，chunk_id 可留 NULL，只用 page+table 定位

---

## 偏离记录

### B.1 Schema 偏离
- **事实**：`facts_fts` 虚拟表从迁移移到启动时创建（与 `chunks_fts` 一致），避免不支持 trigram 的 SQLite 构建在迁移时失败。
- **原因**：SQLite 3.34+ 才支持 trigram tokenizer；trigram 缺失时只损失模糊查询能力，主表仍可用。

### B.2 Extract 偏离
- **事实**：facts 写入逻辑放在 `sqlite_store.upsert/delete` 而非 `pipeline.py`，从 chunk 文本解析单元格而非从 `PdfTable` 对象。
- **原因**：
  1. 在 store 层写可保证 chunk 和 facts 原子性更新（同一事务）；在 pipeline 写需要单独事务加重复错误处理。
  2. `PdfTable` 对象在 document.py 构建后不再向下传递；在 metadata 里附带完整单元格列表会膨胀 metadata。
  3. chunk text 是确定性生成的 Markdown，解析回单元格是可靠的（行数从 `table_rows` metadata 确定）。
- **验证**：单测覆盖了转义竖线、括号负数、百分号、CJK 括号、Unicode 减号的解析。

### B.3 Query 偏离
- **查询实现位置**：SQL 放在 `SqliteVectorStore.lookup_facts`（持 store 锁），`FactsService` 只做委托；计划里是 service 直接拿 `store._conn`。原因：不越过 store 的线程锁访问连接。
- **短词回退**：trigram 只能匹配 ≥3 字符的词，"坏账""期末"这类 2 字词用 LIKE。facts 表每文档约百行，LIKE 扫描代价可忽略。
- **标签规范化**：006.pdf 的行标签是 "1 年以内""1－2 年"（PDF 字间空格、全角减号），原样子串匹配查不到 "1年以内"。查询词与标签都过 `_label_key`（NFKC + 去空白）后再比较；facts_fts 存规范化后的标签，facts 表保留原文用于展示和引用。这是通用文本规范化，不针对特定文件。
- **排序**：按 row_label+col_label 长度升序（标签越短越接近查询词），再按文档位置。
