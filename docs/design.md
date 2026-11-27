# KnowMCP 详细设计文档（v0.2）

> 配套 `requirements.md`。本文档描述架构、模块接口、数据模型、关键流程、配置与部署
> （覆盖 M1–M6：纯 CPU 本地版，含 Web 控制台与本地优先离线加载）。

## 1. 总体架构

```
                  ┌──────────────────────────────────────────────────────┐
                  │                      MCP Clients                     │
                  │      Claude Desktop / Cursor / opencode / 自研 agent  │
                  └───────────────────────────┬──────────────────────────┘
                                              │  SSE / Streamable HTTP
                  ┌───────────────────────────▼──────────────────────────┐
                  │                    MCP Server (FastMCP)              │
                  │  tools: search / index_path / add_text / ...         │
                  └───────────────────────────┬──────────────────────────┘
                                              │
              ┌───────────────────────────────┼───────────────────────────────┐
              ▼                               ▼                               ▼
      ┌───────────────┐              ┌─────────────────┐             ┌────────────────┐
      │  Indexing     │              │   Retrieval     │             │  Collections   │
      │  Pipeline     │              │   Service       │             │  Manager       │
      └───────┬───────┘              └────────┬────────┘             └───────┬────────┘
              │                               │                              │
              ▼                               ▼                              ▼
      ┌───────────────┐   ┌───────────────┐   ┌────────────────────────────────────┐
      │   Parsers     │──▶│   Chunking    │──▶│            EmbeddingProvider        │
      │ md/code/text  │   │   Splitter    │   │   (BGE-M3 | Hashing | Qwen...)     │
      └───────────────┘   └───────────────┘   └────────────────┬───────────────────┘
                                                                │ vectors
                          ┌─────────────────────────────────────▼───────────────────┐
                          │                       VectorStore                       │
                          │   SqliteVectorStore（默认）    |    QdrantVectorStore     │
                          └──────────────┬──────────────────────────┬───────────────┘
                                         │                          │
                          ┌──────────────▼──────────────┐ ┌─────────▼───────────────┐
                          │ data/vectors.db（SQLite+FTS5）│ │ Qdrant（内嵌/内存/远程） │
                          │ + 内存 numpy 矩阵（检索）    │ │ STORE__BACKEND=qdrant   │
                          └─────────────────────────────┘ └─────────────────────────┘

      IndexState (SQLite manifest)  ← 增量判断：file_hash / indexed_at / chunk_count
```

设计原则：

1. **接口化**：`Parser`、`EmbeddingProvider`、`VectorStore`、`ChunkSplitter` 均为抽象基类，
   具体实现通过工厂按配置装配。
2. **可降级**：重型依赖（torch/sentence-transformers/tree-sitter 语法）全部惰性加载；
   缺失时自动退化为轻量实现，保证服务可启动、可测试。
3. **幂等**：chunk id 由 `collection + source + 内容 hash + 序号` 决定，重复索引结果一致。

## 2. 目录结构

```
KnowMCP/
├── pyproject.toml
├── requirements.txt / requirements-full.txt / requirements-dev.txt
├── .env.example
├── start.cmd / start.ps1        # Windows 一键启动
├── start-cpu.sh                 # Linux / macOS 一键启动
├── opencode.json                # 项目级 opencode MCP 配置（开箱即用）
├── .mcp/servers.json            # 通用 MCP 配置样例（非标准位置，仅供参考）
├── test_cpu.py                  # MCP 冒烟
├── docs/
│   ├── requirements.md
│   ├── design.md
│   ├── clients.md               # 各客户端接入 + 配置速查
│   └── agent-prompt.md          # 给 agent 的系统提示词
├── scripts/                     # mcp_call / smoke_client / index_pdf / force_index ...
├── src/knowmcp/
│   ├── __init__.py
│   ├── __main__.py              # python -m knowmcp
│   ├── app.py                   # App 装配（provider/store/state/pipeline/reranker/watcher）
│   ├── config.py                # pydantic-settings 配置
│   ├── logging.py               # 结构化日志（text/json）
│   ├── models.py                # Chunk / SearchResult / SearchFilter / IndexStats / HealthStatus
│   ├── quality.py               # 抽取质量自检（乱码启发式）
│   ├── filters.py               # 过滤表达式解析 + 合并
│   ├── text.py                  # 轻量中英文分词
│   ├── sync.py                  # 同步源登记 + 启动/定时/手动增量对账 + 自愈
│   ├── watcher.py               # watchdog 文件监听（防抖 + 删除同步）
│   ├── server.py                # MCP Server (SSE) + tools
│   ├── webui.py                 # 本地 Web 控制台（同进程：上传/集合/检索）
│   ├── embeddings/
│   │   ├── __init__.py          # build_embedding_provider（注册表）
│   │   ├── base.py              # EmbeddingProvider 抽象
│   │   ├── bge.py               # BGE-M3（dense + 单模型 sparse）
│   │   ├── llama_cpp.py         # GGUF via llama.cpp（Qwen3-Embedding 等，可选依赖）
│   │   ├── hashing.py           # 离线/测试用确定性 provider
│   │   └── cache.py             # 查询向量 LRU 缓存
│   ├── vectorstore/
│   │   ├── __init__.py          # build_vector_store（按 STORE__BACKEND 选择）
│   │   ├── base.py              # VectorStore 抽象 + SearchMode
│   │   ├── sqlite_store.py      # 默认实现：SQLite 持久化 + numpy 精确检索 + FTS5 + RRF
│   │   └── qdrant_store.py      # 可选实现：Qdrant（dense + sparse + RRF）
│   ├── parsers/
│   │   ├── __init__.py          # ParserRegistry + 二进制扩展名表
│   │   ├── base.py              # Parser 抽象 + TextBlock + read_text
│   │   ├── markdown.py / text.py / code.py / document.py / html.py / image.py
│   │   ├── spreadsheet.py        # Excel（.xlsx/.xls，表头随块重复）
│   │   └── office_legacy.py      # .doc/.ppt（LibreOffice 转换）
│   ├── ocr/                     # 本地 OCR（RapidOCR）
│   │   ├── __init__.py          # build_ocr（按配置装配，不可用则 None）
│   │   ├── base.py              # OcrEngine 抽象
│   │   ├── rapidocr.py          # RapidOCR 实现（懒加载）
│   │   └── cache.py             # CachingOcrEngine（LRU + SQLite 持久化）
│   ├── chunking/
│   │   └── splitter.py
│   ├── indexing/
│   │   ├── state.py             # SQLite manifest（增量判断）
│   │   └── pipeline.py          # 索引管线
│   ├── rerank/
│   │   ├── base.py / lexical.py / cross_encoder.py
│   └── services/
│       ├── retrieval.py         # 检索服务
│       └── web.py               # 网页抓取
└── tests/
    ├── conftest.py
    ├── test_chunking.py / test_parsers.py / test_embeddings.py
    ├── test_pipeline.py / test_quality.py / test_webui.py
```

## 3. 数据模型（`models.py`）

```python
class ContentType(StrEnum):
    MARKDOWN = "markdown"
    TEXT = "text"
    CODE = "code"
    DOCUMENT = "document"
    WEB = "web"
    IMAGE = "image"
    SPREADSHEET = "spreadsheet"

@dataclass(slots=True)
class SourceFile:
    path: str            # 规范化绝对路径
    relative_path: str
    content_type: ContentType
    file_hash: str       # sha256(content)
    mtime: float
    size: int

class Chunk(BaseModel):
    id: str              # uuid5(namespace, f"{collection}:{source}:{hash}:{index}")
    text: str
    collection: str
    source_path: str
    relative_path: str
    content_type: ContentType
    chunk_index: int
    file_hash: str
    metadata: dict       # heading / breadcrumb / symbol / start_line / end_line / lang ...
```

`Chunk` 与 `SearchResult` 实际使用 Pydantic BaseModel；上面的 SourceFile 是概念示意，不是当前公开类型。SearchResult 直接包含 id/text/source_path/relative_path/chunk_index/metadata、score、matched_by、rerank_score、truncated、时间和 computed citation 字段；上下文的 matched_by=context，score=0 不表示相关度。

## 4. 核心接口

### 4.1 EmbeddingProvider（`embeddings/base.py`）

```python
class EmbeddingProvider(ABC):
    @property
    def model_name(self) -> str: ...
    @property
    def dimension(self) -> int: ...
    @property
    def supports_sparse(self) -> bool: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...
    def embed_sparse(self, texts: Sequence[str]) -> list[SparseVector] | None: ...
    # 索引时一次拿到 dense (+ sparse)，可单次前向完成的 provider 覆写以避免跑两遍
    def embed_documents_full(
        self, texts: Sequence[str]
    ) -> tuple[list[list[float]], list[SparseVector] | None]: ...
    def health(self) -> dict: ...
```

- `BgeM3EmbeddingProvider`：支持通用 sentence-transformers 与 BGE-M3；当前默认模型 bge-small、512 维、dense。本地优先（`LOCAL_FILES_ONLY=true` 时不联网）。
  - `SPARSE=true`：用 `FlagEmbedding` 的 `BGEM3FlagModel`，从本地快照目录加载，
    **单个模型实例一次前向同时产出 dense + sparse**（无额外内存/无需 ONNX）。
  - `SPARSE=false`：dense 走 `sentence-transformers`。
  - 缓存缺失或 FlagEmbedding 不可用时 `supports_sparse=False`，检索自动退化为纯 dense。
- `HashingEmbeddingProvider`：确定性哈希向量 + BM25 风格稀疏权重，
  无需模型下载，用于单测与离线冒烟（`KNOWMCP_EMBEDDING__PROVIDER=hashing`）。
- Qwen3 GGUF 已有 LlamaCppEmbeddingProvider，选 provider=llama-cpp；其他新模型可注册新的 provider，
  或直接改 `KNOWMCP_EMBEDDING__MODEL_NAME`（当实现兼容 sentence-transformers 接口时）。

### 4.2 VectorStore（`vectorstore/base.py`）

```python
class VectorStore(ABC):
    def ensure_collection(self, name, *, dense_dim, sparse=False, recreate=False) -> None: ...
    def list_collections(self) -> list[str]: ...
    def delete_collection(self, name) -> None: ...
    def upsert(self, chunks, dense_vectors, sparse_vectors=None) -> int: ...
    def delete_by_source(self, collection, source_path) -> None: ...
    def count(self, collection) -> int: ...
    def read_context(self, collection, chunk_id, before, after) -> list[SearchResult]: ...
    def search(self, collection, *, query_dense, query_sparse, limit, mode,
               search_filter: SearchFilter | None = None,
               query_text: str | None = None) -> list[SearchResult]: ...
```

`query_text` 是查询原文，供有关键词索引的后端（SQLite FTS5）使用，纯向量后端忽略。

`SqliteVectorStore` 要点（默认后端，`vectorstore/sqlite_store.py`）：

- 为什么不用 qdrant-client 内嵌模式：它用纯 Python 打分、每个点单独提交，10 万点检索约 519ms；
  同样的向量用 numpy 矩阵乘法只要约 9ms。本项目规模（1e4–1e5 块）下精确暴力检索已经够快，不需要 ANN 索引。
- 存储：一个 SQLite 文件（默认 `data/vectors.db`，WAL），所有集合共用。
  - `collections`：集合名、维度、是否有 sparse。
  - `chunks`：payload、归一化 float32 向量（BLOB）、sparse（JSON）；`(collection, source_path)`、`(collection, content_type)` 建索引。
  - `chunks_fts`：FTS5，存预切分的文本（拉丁词按词、中文按单字）；查询时中文按相邻二字短语做 OR。
- 检索：每个集合一个内存 float32 矩阵，首次使用时载入（或在 `App` 后台预热时由 `store.warm()` 载入）；
  dense 为一次矩阵乘法，`argpartition` 取前 k。
- 过滤：`content_type`/`sources`/`metadata.*` 用 SQL 筛 rowid 后生成掩码；路径前缀/glob 在结果上过滤，
  不足 `limit` 时继续往下取，保证返回条数。
- 混合检索：有 sparse 时 dense + sparse 做 RRF；无 sparse 且 `STORE__KEYWORD_SEARCH=true` 时 dense + FTS5 做 RRF。
- 写入：每批 upsert 一个事务，提交成功后才改内存矩阵；stale-delete 走索引；删除过多时自动压缩矩阵。
- 维度不一致直接报错（提示重建集合），避免混入错维度向量。
- 并发：公开方法共用一把锁；写入很短（embedding 在 upsert 之前完成），检索只要毫秒级。
- 规模：原始 float32 向量 small 约 2KB/块、1024 维约 4KB/块，另有矩阵容量预留及文本开销；更大规模评估 `STORE__BACKEND=qdrant` + 远程服务。
- 迁移：`scripts/migrate_qdrant_to_sqlite.py` 直接复制向量；`App.bootstrap()` 发现 manifest 有记录而 SQLite 缺集合时告警。

`QdrantVectorStore` 要点（`STORE__BACKEND=qdrant`）：

- 命名向量：`dense`（Cosine）+ 可选 `sparse`（Dot）。
- 混合检索用 Qdrant **Query API**：`prefetch=[dense, sparse]`，`Fusion.RRF`。
- 过滤：服务端下推 `content_type`/`source_path`/`metadata.*`；路径前缀/glob 在客户端后置过滤。
- 检索降级：**hybrid 或 sparse 查询失败时自动回退 dense**（例如集合未启用稀疏向量），不报错。
- `upsert` 使用 `wait=True` 保证一致性。

### 4.3 Parser（`parsers/base.py`）

```python
class Parser(ABC):
    content_type: ContentType
    extensions: frozenset[str]

    def can_parse(self, path: Path) -> bool: ...
    def parse(self, path: Path) -> list[TextBlock]: ...

@dataclass(slots=True)
class TextBlock:
    text: str
    metadata: dict          # heading/breadcrumb/symbol/start_line/end_line/lang
```

- `MarkdownParser`：解析 ATX 标题构建 `breadcrumb`，按标题切块并保留层级；非 fenced code 内的连续 Markdown 表格识别为独立 `kind=table` block。
- `TextParser`：纯文本按空行段落聚合。
- `CodeParser`：tree-sitter 加载 `tree_sitter_python/go/cpp`，输出三类块——
  `file_context`（imports/includes，提供文件级语境）、`class`（类/类型声明头部）、
  `function`（函数/方法体，带 `# file | lang | symbol` 上下文头，Go 方法用接收者类型
  作为 enclosing）。语法包缺失时退化为整文件单块，交由分块器处理。
- `DocumentParser`：PDF（`pymupdf`，按页；文本为空/少于 `OCR__MIN_TEXT_CHARS` 且有 OCR 时，
  对该页渲染图做 OCR）、Word `.docx`（`python-docx`，段落 + 表格，Heading 作为 heading；
  表格首行作表头并输出 Markdown 独立 table block）、PowerPoint `.pptx`（`python-pptx`，
  每张幻灯片一块，含文本/表格/备注）；后端缺失时抛清晰错误，由索引管线记录而不中断整体任务。
  开启 `OCR__EMBEDDED_IMAGES` 时，docx/pptx/pdf 内**嵌入的图片**（图表/截图）也会 OCR 成独立块；
  小于 `OCR__MIN_IMAGE_PIXELS` 的图（图标/项目符号）跳过，扫描页（整页已 OCR）不再重复 OCR 其页面图。
- `SpreadsheetParser`：Excel（`.xlsx/.xlsm` 用 openpyxl、`.xls` 用 xlrd）与 CSV/TSV（`csv.reader`
  流式读取，首行表头），内容类型 `spreadsheet`；**按行分块且每块重复 Markdown 表头**
  （`SPREADSHEET_ROWS_PER_BLOCK`），元数据 `kind=table/table_source/table_id/table_header/table_rows`，
  并保留 `sheet/start_row/end_row`。
- `LegacyOfficeParser`：旧版 `.doc/.ppt` 无法被 python 库直接读取 → 调用 **LibreOffice** `soffice --headless --convert-to`
  转成 `.docx/.pptx` 后委托 `DocumentParser`；未安装时抛清晰错误（管线记录并跳过）。`OFFICE__SOFFICE_PATH` 可指定路径。
- `ImageParser`：图片（`.png/.jpg/.jpeg/.bmp/.tif/.tiff/.webp`）经**本地 OCR** 转文本，
  内容类型 `image`；OCR 关闭或不可用时返回空（跳过）；超过 `MAX_IMAGE_PIXELS` 的图跳过。
- `HtmlParser`：`beautifulsoup4` 清洗（剥离 script/style/nav 等）后，**优先 `markdownify` 转 Markdown**
  再交给 `MarkdownParser`（保留表格/列表/代码/链接与标题层级）——`PARSERS__HTML_TO_MARKDOWN`；
  HTML 表格因此成为独立 `kind=table` block；无 `<th>` 时把首个数据行提升为表头。未装 markdownify/
  关闭时回退 DOM 纯文本抽取，无 bs4 时正则降级；同时用于 `add_url`（该回退不纳入表格契约）。
- 注册表按扩展名路由；未知扩展名走 `TextParser`。

**统一表格契约**：PDF / DOCX / Excel / HTML / Markdown / CSV 的表格统一为 `kind=table`，
正文以 Markdown 表头 + 分隔行开头，metadata 至少包含：

- `table_source`：`pdf | pdf_scan | docx | xlsx | xls | html | markdown | csv`
- `table_id`：文件内逻辑表格身份；`parent_key` 直接使用它（PDF 保留 `page:N:table:M` 形状，
  使 page 父块仍能匹配其子表）
- `table_index`：容器内序号（0 基）
- `table_header` / `table_header_rows` / `table_columns`
- `table_rows`：block/chunk 的数据行范围（左闭右开）
- `row_labels` / `col_labels`：chunk 级行列标签
- `table_context`：单位/币种/脚注等可选结构化上下文
- `table_bbox` / `image_size`（图片表）：表格区域在原图中的像素坐标 `[x0, y0, x1, y1]`
  与原图 `[width, height]`，随 `citation.location` 暴露给 `search` / `read_context`，
  客户端可据此裁剪原图；`table_grid.bbox` 保存同一区域
- `table_bbox` / `page_size`（原生 PDF）：表格区域在页面中的点坐标 `[x0, y0, x1, y1]`
  与页面尺寸，用于定位原页区域
- `table_raw`（原生 PDF，<= 6000 字符）：表格区域内**原始词流**，按阅读顺序逐行输出，
  不做单元格归属；`read_table_source` 把它和 `parsed` Markdown 一起返回，供复核
  `review` / `abstain` 表格。图片表的 `raw` 直接返回 OCR 文本，视觉复核用 `table_bbox`

旧索引里的 `pdf_table/table/sheet` 通过 `is_table_metadata()` 兼容读取；新字段只对重新解析的文档生效，
不自动重建。DOCX/Excel 的章节/工作表上下文放 `table_lead`，不再作为正文前缀。

原生 PDF 的物理行合并有一个保护：`merge_wrapped` 只在**两行不同时含金额**时合并。换行文本和
多行表头没有金额，仍可合并；紧凑财报里相邻的数据行都有金额，不再被拼成一行（077/060/063）。

**扫描版 PDF 表格**（`table_source=pdf_scan`）：OCR 行框先经 `scan_table.trim_scan_lines`
裁到表格区域（首个多列金额行为数据起点，向上找 ≥3 单元格的行为表头，丢弃单单元格分节行），
再 `parse_grid(merge=False, row_tolerance=0.5×行高)` 聚类；`render_grid_markdown` 把
rowspan/colspan 展开成矩形 Markdown（覆盖位置填满值），复用 `render_markdown_table`。
质量一律 `review`，带 `table_bbox`/`page_size`/`table_raw`；页面文本暂不扣除表格区域，
因此同一页会出现“页面文本 + 表格块”两份内容。已知限制：列头若与行标签左边界差异较大，
grid 可能多出一个空的左侧列，但行列查找仍可用。

**表格质量与证据降级**：每个表格 block 可携带 `table_quality`：

```json
{
  "status": "ok | review | abstain | unknown",
  "reasons": ["low_confidence", "low_row_density", "needs_review", "image_table_review_policy",
              "empty_data_column", "structured_source", "pdf_table_review_policy",
              "low_header_coverage", "inconsistent_columns", "low_fill_rate",
              "low_label_coverage", "long_cell", "long_header",
              "duplicate_headers", "too_few_rows"],
  "confidence": 0.792,
  "strategy": "box",
  "coverage": 0.93,
  "row_density": 0.31,
  "source": "image_grid | pdf | docx | xlsx | html | csv | markdown"
}
```

- 图片表从 `table_grid` 的 confidence/strategy/needs_review/row_density/coverage 推导：
  图片表**一律 `review`，不授予 `ok`**；`confidence < 0.3` 或空 grid 为 `abstain`
  （reason `low_confidence` / `no_grid`）；其余为 `review`，reason
  `image_table_review_policy` 加上命中的诊断项（`empty_data_column`、
  `low_row_density`、`needs_review` 等）。
  65 张图的盲测中唯一一张 `confidence=1.0` 的 `ok` 表存在两列合并，说明现有廉价信号
  无法可靠识别列漂移，因此不再对图片表授予 `ok`。
- 图片表无法恢复 grid 时：文本像表格 → `abstain`（`no_grid`）；不像表格 → `unknown`
  （`no_table_detected`，不触发复核）。旧索引里无 grid 的图片 chunk 为 `unknown`。
- 结构化来源（CSV/TSV/Markdown/HTML/XLSX/XLS/DOCX）直接读取源网格，没有重建步骤，
  标为 `ok` + `structured_source`；`ok` 表示“网格就是源网格”，不代表源数据真实。
- 原生 PDF 表格由词坐标重建，默认 `review`（reason `pdf_table_review_policy`）。
  只有在四个几何信号全满（header/row/label 覆盖率 1.0、fill_rate >= 0.8）、
  表头短（<= 24 字符）且唯一、行数 >= 3、无长单元格（> 80 字符）时才为 `ok`。
  该规则在行合并修复后的 37 张表上验证：7 张干净财报为 `ok`；077/060/063 以及
  表头吸进数据行的表（058/077 p2）全部排除。
- 不满足 `ok` 时，诊断 reason 为 `low_header_coverage`、`inconsistent_columns`、
  `low_fill_rate`、`low_label_coverage`、`long_cell`、`long_header`、
  `duplicate_headers`、`too_few_rows` 中命中的项。
- 扫描版 PDF 不产生表格块（OCR 页面只保留文本），因此没有表格质量状态。
- 旧索引的 PDF 表格没有存储信号，仍为 `unknown`；重新索引后生效。
- `citation.location.table_quality` 暴露给 agent；`lookup_facts` 返回 `review_required` 和
  `table_quality`。`review` 仍返回 facts 但要求核对原文；`abstain` 默认不返回 facts，
  `include_abstain=true` 可诊断。旧 facts 行为 NULL，视为 unknown。
- **控制台可见**：搜索结果与上下文的引用行显示 `表格需复核` / `表格不可用` 徽标
  （hover 显示 reasons），并附带 `table_id` 与行列标签，人工复核不再需要自己拼元数据。
- **文本级强制**：`search` / `search_across` 返回 `review` / `abstain` 表格时，会把
  `REVIEW_WARNING` 前置到 `result.text`，要求先核对 raw OCR 再引用数字。只放 metadata
  不够——受控实验里 reader 在 metadata 条件下 3/20 答对，在文本条件下 20/20 答对。
- **facts 默认不返回未核对值**：`lookup_facts` 命中 `review` / `abstain` fact 时，
  `value` / `value_num` 默认为 `null`，`suppressed=true`，payload 顶部带
  `FACTS_REVIEW_WARNING`，要求先用 `search` / `read_context` 核对原文；调用方明确传
  `include_review=true` 才返回原始值。实测仅加 warning 时 9/10 仍直接引用错误值，
  只有把数字拿掉才能确定性阻止误引用。
- 这是风险提示，不是准确率承诺；阈值需在新 blind set 上验证。

### 4.4 ChunkSplitter（`chunking/splitter.py`）

在 `TextBlock` 内部按字符长度切分，带重叠（管线默认 `chunk_size=480`、`overlap=166`），
优先在段落/空行边界断开，避免破坏语义。`kind=function` 的代码块配额翻倍（2×chunk_size），
超过才继续切分。所有表格 block（新 `kind=table` 与旧 `pdf_table/table/sheet`）通过
`is_table_metadata()` 走整行打包：每个 chunk 重复 `table_header`，并从 block 的
`table_rows` 起始偏移计算自己的 `[start, end)` 范围，Excel/CSV 的第 2+ 块不会把行号重置为 0。

`IndexPipeline._build_chunks` 在生成 chunk ID 前调用 `EmbeddingProvider.split_documents`，检查完整结构分块。dense sentence-transformers 复用已加载模型的 tokenizer，按归一化后的文本、默认文档 prompt 及特殊 token 计算实际长度，关闭计数截断；仅对超过模型有效 `max_seq_length` 的块继续切分，优先换行或句末边界，切片始终来自原文，不经过 token decode。二次切分的字符重叠最多为当前片段的一半，保证前进；元数据保留，并增加 `token_part/token_parts`，最后统一分配连续 chunk_index 和 ID。

查询缓存、文档磁盘缓存及优先级包装器均透传该接口。解析子进程不加载 tokenizer；检查在主服务进程内完成（可能位于其解析线程）。不支持该检查的后端默认原样透传，目前不覆盖 FlagEmbedding sparse 和 llama.cpp。结构分块与 token 限长是两步，480 字符不等于 480 tokens。

更新分块设置后需对旧索引执行 `force=True`；内容哈希不变的文件不会因修改分块配置自动重建。2026-10-16 全量评测结果及边界见 [tokenizer 检查报告](token-guard-benchmark-2026-10-16.md)。

### 4.5 OCR（`ocr/`）

- `OcrEngine` 抽象：`image_to_text(bytes) -> str`；`build_ocr()` 按 `OCR__*` 装配，
  未安装/禁用时返回 `None`（调用方跳过，不影响其它类型）。
- `RapidOcrEngine`：`rapidocr-onnxruntime`（ONNX + pip 自带 PP-OCR 模型），纯 CPU、离线，首次懒加载。
- `CachingOcrEngine`：按图片 `sha256` 做内存 LRU + `data/ocr_cache.db`（SQLite）持久化缓存，
  重复图片只识别一次；`App.close()` 时关闭连接。
- 使用点：`ImageParser`（独立图片）、`DocumentParser`（无文本 PDF 页 + 嵌入图片）。

## 5. 索引管线（`indexing/pipeline.py`）

```
index_path(collection, path, globs, content_types, force, base):
  1. ensure_collection(collection)
  2. discover files (rglob + include/exclude globs + extension 白名单)
  3. prepare: hash = sha256(content); 跳过未变更/超限/类型不符的文件
  4. 阶段一（并发）：线程池 parse + split 每个变更文件 -> _FileWork(chunks)
  5. 阶段二（串行）：收集全部 chunk，按 BATCH_SIZE 批量 embedding
       delete_by_source（全部来源）-> upsert（批量）-> state.record
  6. 仅当扫描的是目录时：清理 base 下已删除文件对应的向量（单文件索引不 prune）
  7. 返回 IndexStats(files_scanned, files_indexed, files_skipped, files_removed,
                     chunks_written, elapsed, low_quality_files)
```

**单文件 vs 目录**：`index_path` 可作用在单个文件或整个目录。

- **目录**：会做 prune（删除已从目录中移除的文件的向量，保持与目录一致）。
- **单文件**：**不 prune**，只替换该文件自身的向量——保证「逐个上传多个文件互不影响」，
  也避免文件监听重索引单个文件时误删同目录其它文件。
- 二进制文件（按扩展名）在两种模式下都会跳过；大小超过 `MAX_FILE_BYTES` 的先用 `stat` 判掉再读取。

**抽取质量自检**：解析后对整份文件的文本调用 `quality.assess_text()`，统计替换符
（`U+FFFD`）与异常脚本字符（IPA / 印度系 / 藏文 / 阿拉伯等）占比，命中阈值即计入
`IndexStats.low_quality_files` 并告警——用于识别字体缺 ToUnicode 的 PDF（真·抽取损坏），
仅提示不丢弃数据；可保持 `KNOWMCP_OCR__ENABLED=true` 对这类 PDF（无文本页）走 OCR 回退。

**大文件流式（防 OOM）**：`.xlsx/.xls/.csv/.tsv` 由 `SpreadsheetParser` **逐行流式**读取
（Excel 用 `read_only=True` 的 `iter_rows`，CSV 用 `csv.reader`；不再整表物化），
每 `SPREADSHEET_ROWS_PER_BLOCK` 行成一块（Markdown 表头重复），产出块数达到
`MAX_CHUNKS_PER_FILE` 即停止；`.txt` 等按行流式读取（`parsers/base.py:iter_text_lines`，
编码探测顺序与 `read_text` 一致）。

**表格事实索引**：`kind=table`（含旧 `pdf_table`）的 chunk 写入时由
`vectorstore/facts.py:facts_from_chunk()` 解析 Markdown 单元格，写入 `facts` 表
（`page/table_index/table_id/table_source/sheet/row_index/row_label/col_index/col_label/value/unit`）；
`lookup_facts` 继续用 trigram FTS + 标签标准化查询。新列是 additive migration，旧 facts 行保留。

**并发策略**：解析/分块是纯 CPU 且线程安全，用 `ThreadPoolExecutor`
（`KNOWMCP_INDEXING__MAX_WORKERS`，默认 4）并行；`CodeParser` 的 tree-sitter
`Parser` 为线程局部实例，避免共享状态。embedding 阶段串行执行，以保证本地模型
与批处理的安全与效率。`base` 用于确定 `relative_path`（监听场景下传入监视根目录）。

**解析隔离（P0 健壮性）**：`KNOWMCP_INDEXING__PARSE_IN_SUBPROCESS=true`（分发的 `.env` 默认开）
时，解析改在**子进程池**（`indexing/parser_pool.py`，`multiprocessing` spawn）里执行：

- 每个文件有超时预算 `PARSE_TIMEOUT + PARSE_TIMEOUT_PER_MB × 文件大小(MB)`；超时即
  `terminate` 并回收池，该文件记入 `IndexStats.errors`，其余文件继续。
- 原生库（pymupdf / openpyxl / onnxruntime / lxml）崩溃只终止该 worker，不影响主进程；
  池随即重建继续。
- 子进程按 `PARSE_MAX_TASKS_PER_CHILD` 定期回收，把内存归还 OS；OCR 模型每 worker 只加载一次。
- 分块/质检仍在主进程（`_assemble_work`），embedding 仍在主进程串行执行。
- 关闭该开关（默认 `false`，测试/库用法）或注入自定义 `ParserRegistry` 时，回退到进程内线程池。

**宿主友好（P1）**：`KNOWMCP_INDEXING__LOW_PRIORITY=true` 时，整次 `index_path` 期间把本进程
CPU 优先级降到低档（Windows `BELOW_NORMAL_PRIORITY_CLASS`；POSIX `nice=10`），结束后尽力恢复
（引用计数，多个库并发索引时最后一个结束才恢复）。系统空闲时优先级无影响、照样吃满核，前台
一要算力就让出来。不依赖 `psutil`（`indexing/cpu_priority.py`）。解析子进程同样降级。

**文件监听（`watcher.py`）**：

- 基于 `watchdog` 监视 `KNOWMCP_WATCH__TARGETS` 配置的目录（path → collection）。
- 事件去抖（`DEBOUNCE_SECONDS`）并合并，随后：存在文件走增量 `index_path`，
  删除文件走 `delete_document`。
- 事件路径先 `resolve()` 规范化，保证删除时能匹配 manifest 中记录的 `source_path`
  （否则会残留向量）。
- 未安装 watchdog 或目标不存在时记录日志并自动禁用，不影响服务启动。
- 在 MCP Server 启动时挂载，关闭时停止。

**保持同步（`sync.py`，`SyncService`）**：

watcher 只能收到服务运行期间的事件，而且处理失败不会重试。因此以"定期增量对账"作为正确性兜底，
watcher 只负责把改动生效的延迟从分钟级缩短到秒级。

- **同步源登记**：manifest 库新增 `sync_sources` 表，字段为集合、文件夹路径、include / exclude / content_types，
  以及上次同步的时间、状态、错误和计数。
  - 登记时机：MCP `index_path` 和 Web 索引文件夹时自动登记（`SYNC__REGISTER_ON_INDEX`，MCP 可用 `keep_synced=false` 跳过）。
  - 启动时还会导入 `WATCH__TARGETS`，以及 Web 上传目录中已有集合的 `data/corpus/<集合>`。单个文件不登记。
- **对账**：直接复用 `index_path`（大小和修改时间没变就跳过，内容变了才重新解析；分块向量走缓存），
  并对文件夹执行 prune 删除已不存在的文件。1000 个文件无变化约 0.16 秒。
  - 触发时机：启动时一次（`SYNC__ON_STARTUP`）、每 `SYNC__INTERVAL_MINUTES`（默认 10）分钟一次、MCP `sync` 手动触发。
  - 对账任务提交到共享 `TaskManager`，与其它索引任务串行；队列里最多保留一个待执行的定时对账，长任务期间不会堆积。
- **失败重试**：解析失败的文件不会写入 manifest，下次对账时被当作新文件重新处理，所以不需要单独的重试队列。
- **自愈**（`IndexPipeline.heal_missing`）：对账前比较 manifest 记录的分块数与向量库实际数量（`VectorStore.source_counts`，
  SQLite 用一次 GROUP BY）。不一致的条目从 manifest 中移除，于是这次对账会重新索引这些文件。
  Qdrant 后端返回 `None`，跳过这一步。
- **安全**：
  - 文件夹不存在时只记为 `missing`，不会 prune，避免移动硬盘未接时把内容全删掉。
  - 删除集合时同时删除它的同步源，避免下次对账又把集合建出来。
- **可见性**：`sync_status` 工具和 `health.sync`（源数量、处于 error / partial / missing 的源）。

## 6. 增量状态（`indexing/state.py`）

SQLite `manifest` 表：

| 列 | 说明 |
|---|---|
| collection | 知识库 |
| source_path | 文件绝对路径 |
| file_hash | 内容 sha256 |
| chunk_count | 写入块数 |
| content_type | 类型 |
| indexed_at | 时间戳 |
| mtime / size | 辅助判断 |

DB 默认位于 `KNOWMCP_DATA_DIR/manifest.db`。`unchanged()` 仅比较 `file_hash`。

## 7. 检索服务（`services/retrieval.py`）

```python
search(collection, query, *, limit, mode, content_types, path_prefix,
       search_filter, filter_expr, rerank) -> list[SearchResult]
search_many(collections, query, *, ...) -> list[SearchResult]
```

- `mode=dense`：仅 dense。
- `mode=sparse`：仅 sparse（若 provider 不支持则退化为 dense）。
- `mode=hybrid`：有 sparse 时 dense+sparse RRF；无 sparse 且 SQLite 关键词搜索开启时融合 FTS5。默认 small 无 sparse、关键词搜索关闭，实际为 dense。
- 查询向量由 provider 计算，与索引侧同一 provider，保证向量空间一致。

**结果预算（`RETRIEVAL__*`）**：返回前统一收敛，避免撑爆 agent 上下文：

- `MAX_LIMIT`（默认 20）：对客户端 `limit` 取 `min(limit, MAX_LIMIT)`（0=不限）。
- `MAX_RESPONSE_CHARS`（默认 12000）：按排名累加 `text` 长度，超出预算的**结果直接丢弃**；
  跨界的那条**截断**并置 `SearchResult.truncated=true`。MCP/REST 响应顶层另带 `truncated` 汇总字段。
- 另有 `MIN_SCORE`（低于该分不返回）与 `MAX_PER_SOURCE`（每来源片段上限）。

**过滤（`filters.py`）**：`SearchFilter` 为结构化过滤模型，可由
`filter_expr` 字符串解析而来，也可与显式参数合并：

```
type=code AND lang=python
type=markdown,code AND path^=docs/
source!=build.log AND path~src/**/*.py
```

- 服务端下推（SQLite `WHERE` / Qdrant `must`/`must_not`）：`content_type`、`sources`、`metadata.*`。
- 客户端后置：`path_prefix`(`^=`)、`path_glob`(`~`)、`exclude_path_glob`(`!=`)。
- 字段别名：`type`→content_type，`lang/kind/heading/symbol/title/meta.<k>`→`metadata.<k>`。

**重排（`rerank/`）**：`Reranker` 抽象。

- `LexicalReranker`（默认，无依赖）：`alpha * 归一化检索分 + (1-alpha) * 查询词覆盖率`。
- `CrossEncoderReranker`：sentence-transformers 交叉编码器（如 `BAAI/bge-reranker-v2-m3`），惰性加载。
- 检索时先取 `limit * candidate_multiplier` 个候选，再重排取 `limit`；分数写入 `rerank_score`。

**跨库检索**：`search_many` 对各 collection 分别检索后合并、统一重排，结果保留 `collection` 字段。

## 8. MCP Server（`server.py`）

基于 `mcp` SDK 的 FastMCP，同端口提供 SSE 与 Streamable HTTP。

| Tool | 参数 | 说明 |
|---|---|---|
| `search` | collection, query, limit=5, mode=hybrid, content_types, path_prefix, filter, rerank | 返回片段+分数+元数据+重排分 |
| `search_across` | collections, query, limit=5, mode, content_types, path_prefix, filter, rerank | 跨库检索并合并 |
| `index_path` | collection, path, include, exclude, content_types, force | 异步：返回 `task_id`（`SERVER__MCP_INDEX_ASYNC=false` 时同步返回统计） |
| `task_status` | task_id | 查询状态、outcome、summary.errors、轮询间隔与耗时 |
| `read_context` | collection, chunk_id, before=1, after=1, max_chars=6000 | 同文档同版本上下文，字符预算，中心块优先 |
| `sync` / `sync_status` / `unsync` | collection, path（按工具） | 立即同步、查询状态、停止同步 |
| `add_text` | collection, text, source, metadata | 直接写入一段文本 |
| `add_url` | collection, url, metadata | 抓取网页并索引正文 |
| `list_collections` | — | 列出集合及点数，返回 `{count, collections[]}` |
| `create_collection` | name, recreate | 建集合 |
| `delete_collection` | name | 删集合 |
| `delete_document` | collection, source | 按来源删除 |
| `collection_stats` | collection | 文件数/chunk 数 |
| `health` | — | 各组件健康状态 |

启动：`python -m knowmcp.server`；`KNOWMCP_SERVER__HOST/PORT` 控制监听地址（默认仅本机 `127.0.0.1:8001`；需局域网访问再设 `0.0.0.0`，
非回环监听必须设置 SERVER__TOKEN 和 ALLOWED_HOSTS）。
**同一端口同时提供** HTTP+SSE（`/sse` + `/messages/`）、Streamable HTTP（`/mcp`），以及可选的
纯 HTTP REST（`/api/*`）。`build_mcp_app(rest_app)` 把 `sse_app()` 与 `streamable_http_app()`
（后者带 session-manager lifespan）路由合并，并把 `rest_app` 以 `Mount("/")` 挂在最末以便同端口兜底。
命令行客户端：`scripts/mcp_call.py`（`--transport sse|http`）。接入配置速查见 `docs/clients.md`，
给 agent 的系统提示词见 `docs/agent-prompt.md`；本仓库内置项目级 `opencode.json`
（`mcp.knowmcp` → `http://localhost:8001/mcp`），opencode 重启即可用。

**安全（默认仅本机，可配置 Bearer token）**：
- 默认仅监听 `127.0.0.1`；所有 HTTP 请求经 `HostGuard`（**纯 ASGI 中间件**，不缓冲、兼容 SSE）
  校验 `Host` 及存在的 `Origin` 是否在 `SERVER__ALLOWED_HOSTS` 内，否则 403——缓解 DNS-rebinding / CSRF。
- `index_path` 可用 `INDEXING__ALLOWED_ROOTS` 限制可索引根目录；REST `/api/index` 未配置白名单时
  **默认仅允许 `data/` 目录**，避免通过 HTTP 索引任意本地文件后检索。
- 索引写入按 collection 加锁串行化（MCP 工具 / Web 任务 / 文件监听并发时的数据一致性）。

> 说明：MCP 工具若返回顶层 `list`，会被拆成多个 content block（客户端只取第一个）；
> 因此所有工具统一返回**对象**（如 `list_collections` 用 `{count, collections}`）。

### 8.1 Agent 证据读取与任务协议

`citation` 在结果序列化时生成，包含 chunk_id、集合、路径、已有位置元数据及时间，不新增数据库列。片段 ID 对相同内容版本稳定；版本更新后旧 ID 可能失效。

`search` / `search_across` 还会在 `citation` 里返回**查询相关引文**：`quote` 是 chunk 内与 query 词面最匹配的句子/表格行，`quote_span` 是它在 `text` 中的字符区间。选择在查询时完成（`quotes.select_quote`），不需要重建索引；CJK 按二元组匹配，Markdown 表头行降权，`read_context` 没有 query 因而没有 quote。这是“证据在哪一句”，与 `location` 的“证据在哪一页/表”互补。

选句前会把硬换行续行拼成“逻辑文本”（当前行不以标点结尾、下一行是 CJK/小写/数字、且不是表格/标题/列表），再把选中的 span 映射回原文取切片；`quote` 因此保留原始换行，且 `text[start:end] == quote`。表格型文本（双空格列、多数字行、短单元格行占比高）不做拼接，避免把表格行并成一段；tabular 文本里优先匹配含数字的数据行。打分用 span 内 IDF（`len(term)/freq(term)`），降低常见词权重。

**答案级归因**：服务端不生成答案，归因只能显式提交。`submit_answer(collection, question, answer, citations, claims=None)` 校验每个 chunk 存在、可选 `quote` 出现在 chunk 文本中（NFKC + 空白折叠 + 大小写折叠），按单条 `ok` / `chunk_not_found` / `quote_mismatch` 汇总引用状态。`claims` 可显式给出 `[{text, citations}]`（`text` 必须是答案中的原句/行）；不传时服务端按句子/列表项自动拆分，并对顶层 `citations` 检查。claim 支持使用本地确定性的 `lexical_numeric_v2`：数字必须出现（Decimal 归一）、单位不能冲突（元/万元/亿元/美元/%/‰ 等）、IDF 词面覆盖（`>=0.8` supported、`0.5~0.8` partial、`<0.5` unsupported），claim 含否定线索而最佳证据句没有时标 `partial`，claim 与最佳证据句出现方向词冲突（增长/下降、流入/流出、高于/低于等）时也标 `partial`。结果返回 `support.status`、逐 claim 的 `quote/quote_span` 与 `missing_numbers/missing_terms`；`status` 是总体结论（引用合法且无 `partial/unsupported` claim 才 `ok`），`partial/unsupported` 时顶层带 `warning`。`support` 与 `claims` 写入 `answer_audits.support` JSON；旧记录为 `None`。这套检查只证明词面/数字支持，不证明语义蕴含：同义改写、反义、未覆盖的单位换算会保守误报；没有调用就没有记录。离线 LLM judge 在 36 例校准集上 supported 13/13、contradiction 20/20、false positive 0、平均 9.13s/claim；由于延迟和外部模型依赖，judge 不进入默认路径，Agent 协议改为在提交前用自身模型逐 claim 做语义自检，服务端词面检查继续作为默认安全网。

**提交反馈与重试**：`submit_answer` 返回 `feedback` 和 `retry`。`feedback` 把 `claims` 里的 reason 转成可执行消息：缺失数字/单位、否定/方向冲突、表格歧义、quote 最相近原文、`suggested_action`；`retry` 给出 `attempt/max_attempts/retryable/do_not_retry/next_action`。attempt 由服务端按 client scope + collection + question 记录（30 分钟 TTL、最多 3 次，成功清零），避免 agent 谎报或无限重试；本阶段不改变 `status` 语义，也不对非致命告警放行。`feedback/retry` 写入 `answer_audits.support` JSON，旧记录为空。

**Table-aware claim**：`submit_answer` 的 claim 可带 `table: {table_id?, row, col, value?}`。服务端从 facts（`row_label/col_label/value/table_quality`）按 `table_id` 精确取单元格，`table_id` 可从单一 table citation 推断；值/单位匹配且 `table_quality=ok` 才 `supported`，`review` 为 `partial`，`abstain` 为 `unsupported`，`unknown` 为 `partial`；无匹配格为 `cell_not_found`，多候选为 `ambiguous_cell`，值不符为 `cell_value_mismatch`。引用 table chunk 但没给 row/col 时降为 `partial/unverified_cell`；图片表没有 facts，走文本/质量策略。该检查只覆盖 `kind=table` 且有 facts 的 chunk，不做自动坐标推断或单位换算。

**客户端证据账本**：读工具（`search` / `search_across` / `search_reports` / `read_context` / `read_context_by_parent` / `read_table_source` / `lookup_facts`）把返回的 chunk_id 记入 `EvidenceLedger`。App 使用 `EvidenceLedger(self.state)`：能拿到 MCP `clientInfo.name/version`（以及可选 `_meta.client_id`）时，以它们的 SHA-256 作为 scope，记录写入 manifest SQLite 的 `evidence_ledger(scope, chunk_id, retrieved_at)`，TTL 2 小时、每 scope 上限 500 条；服务重启/重连后同一客户端 app 仍可验证。拿不到 clientInfo 时退回进程内 `ctx.session` 对象，仍按连接隔离。`submit_answer` 要求引用是该 scope 在 TTL 内检索过的 chunk，否则单条状态为 `not_retrieved`；直接调用没有 `Context` 时跳过子集校验并标 `session_unavailable`。它不是严格 per-conversation：同一客户端的多个会话共享最近检索集合；它也只证明引用被检索过，claim 是否支持由上一段的 `support` 检查负责。

`RetrievalService.read_context` 接受 before/after 各 0–5 块、max_chars 1–12000，并受全局字符预算约束。中心块优先，然后取最近邻居，最后按 chunk_index 排序；必要时截断并标记 truncated。SQLite 持锁按 collection/source_path/file_hash 限定读取；Qdrant retrieve 中心块后 scroll 同来源同版本邻居，两步不是原子快照。中心块消失时返回 not_found；重新搜索后再读取。MCP 工具与 REST GET /api/context 共用读取服务。

TaskManager 默认单 worker，共享于 MCP、Web、监听与同步；构造时可传 state_path，默认单例使用数据目录 tasks.json。状态保留 queued/running/done/error，增加 interrupted。done 后必须看 outcome=success/partial_success/failed 及 summary.errors；result 保留原始结果。poll_after_seconds 在活动任务为 2、终态为 0。elapsed_seconds 是执行耗时，未开始任务显示等待耗时。

历史通过临时文件替换写盘，进度写盘节流约 2 秒，状态变更立即尝试保存。默认保留目标 200 条，不淘汰活动任务；超过目标时优先清理终态记录。重启时 queued/running 标记 interrupted，不恢复函数执行；不构成持久执行队列。写盘失败记录日志，任务仍继续。

IndexStats.phase_seconds 由管线记录 scan、parse_chunk、embed_store 的墙钟时间，不依赖 progress 回调。进度百分比属于当前阶段，不能视为全任务百分比。

### 8.2 Web 控制台（`webui.py`，同进程）

控制台页面与 REST **默认挂在 MCP 端口的 `/`**（`KNOWMCP_UI__API_ON_MCP=true`）：MCP 应用把
`create_web_app()` 的 Starlette 应用 `Mount("/")`，于是 `http://127.0.0.1:8001/` 是控制台、
`/api/*` 是 REST，与 MCP 共用同一进程、同一 `TaskManager`，**不额外起端口/进程**。
若设 `KNOWMCP_UI__ENABLED=true`，另在同一进程内以守护线程起一个独立 uvicorn 监听 `UI__HOST:PORT`
（默认 `127.0.0.1:8002`）。**必须同进程**：检索用的向量矩阵常驻进程内存，另起进程看不到彼此新写入的向量。

- 复用进程内单例 `App`（同一 `pipeline`/`retrieval`/`store`，模型只加载一次）。
- 路由：`/` 单页；`/api/health`、`/api/collections`(GET/POST)、`/api/collections/{name}`(DELETE)、
  `/api/collections/{name}/stats`、`/api/upload`(POST raw body)、`/api/index`(POST)、
  `/api/tasks/{id}`、`/api/search`。
- 上传：**流式落盘**到 `data/corpus/<collection>/<relative>`（分块写入 `.part` 再 `replace`，
  内存有界；`_safe_relative` 过滤 `..`/盘符/ADS 并校验 resolve 后仍在目标目录内）。
  `?index=0` 只落盘不建索引；上传完成后由 `/api/reindex` 对**整个集合目录**做一次批量索引
  （增量 + prune，避免逐文件开销）。
- 前端上传区：拖拽 / 选择（**支持拖入文件夹**，经 `webkitGetAsEntry` 递归展开）→ 进入待上传列表
  （可增删、显示大小）→「开始上传」逐个流式上传，全部完成后触发一次目录级索引并显示进度。
- `add_text`：纯文本块直接走 `_write_blocks`；≥ `ADD_TEXT_ASYNC_CHARS` 的走后台任务返回 `task_id`。
- `add_url`：抓取网页并解析，默认走后台任务（`MCP_INDEX_ASYNC=false` 时同步）。
- 长任务：单个 worker 的 `TaskManager` 串行执行，返回 `task_id`，前端轮询进度。
  文件监听（`watcher.py`）产生的索引也**提交到同一个 `TaskManager`**，不与 MCP/Web 任务并发跑 embedding。
- 阻塞调用通过 `anyio.to_thread.run_sync` 下放，避免阻塞事件循环。
- 所有 API 响应带 `Cache-Control: no-store`；前端集合列表每 5s 自动刷新。
- 默认仅监听 `127.0.0.1`。绑定**非回环地址**时**必须**设 `KNOWMCP_SERVER__TOKEN`，否则
  `validate_binding()` 直接 `SystemExit` 拒绝启动；此时所有 HTTP 请求需带
  `Authorization: Bearer <token>`（`http_guards.AuthGuard`，`hmac.compare_digest` 比较）。
- `HostGuard` 同时加到 MCP 应用与 Web 控制台，按 `KNOWMCP_SERVER__ALLOWED_HOSTS` 校验
  `Host`/`Origin`（防 DNS-rebinding / CSRF）；`allowed_roots` 为空时启动会告警（可索引任意本地文件）。

## 9. 配置（`config.py`）

`pydantic-settings`，前缀 `KNOWMCP_`，嵌套用 `__`，例如：

```
KNOWMCP_SERVER__HOST=127.0.0.1              # 仅本机；局域网改 0.0.0.0 并必须设 TOKEN
KNOWMCP_SERVER__PORT=8001
KNOWMCP_SERVER__TOKEN=                     # Bearer 鉴权；空=仅限本机（绑定非回环地址时必需）
KNOWMCP_SERVER__ALLOWED_HOSTS=["localhost","127.0.0.1","::1"]   # Host/Origin 白名单（防 rebinding/CSRF）
KNOWMCP_SERVER__ADD_TEXT_ASYNC_CHARS=50000   # add_text 超此字数转后台；add_url 始终后台
KNOWMCP_UI__ENABLED=false                  # 默认关：控制台挂在 MCP 端口；true 才另起独立控制台
KNOWMCP_UI__HOST=127.0.0.1                 # 仅 UI__ENABLED=true 时生效
KNOWMCP_UI__PORT=8002
KNOWMCP_UI__API_ON_MCP=true                # 控制台页与 REST /api/* 挂到 MCP 端口
KNOWMCP_STORE__BACKEND=sqlite             # sqlite（默认）| qdrant
KNOWMCP_STORE__PATH=                      # 空 = <DATA_DIR>/vectors.db
KNOWMCP_STORE__KEYWORD_SEARCH=false       # hybrid 融合 FTS5 关键词（模型无 sparse 时）
KNOWMCP_QDRANT__PATH=                     # 以下仅 qdrant 后端：内嵌目录（优先级最高）
KNOWMCP_QDRANT__LOCATION=                 # 或 :memory:
KNOWMCP_QDRANT__URL=                      # 或远程 Qdrant 地址
KNOWMCP_EMBEDDING__PROVIDER=sentence-transformers # 当前默认；也支持 bge-m3 / llama-cpp / hashing
KNOWMCP_EMBEDDING__MODEL_PATH=                    # 仅 llama-cpp 使用 GGUF 路径
KNOWMCP_EMBEDDING__MODEL_NAME=BAAI/bge-small-zh-v1.5
KNOWMCP_EMBEDDING__DIMENSION=512
KNOWMCP_EMBEDDING__QUERY_PROMPT_NAME=auto
KNOWMCP_EMBEDDING__QUERY_PROMPT=为这个句子生成表示以用于检索相关文章：
KNOWMCP_EMBEDDING__NUM_THREADS=0                  # torch 线程；0=运行时默认
KNOWMCP_EMBEDDING__N_THREADS=0                    # 仅 llama-cpp
KNOWMCP_EMBEDDING__DEVICE=cpu
KNOWMCP_EMBEDDING__LOCAL_FILES_ONLY=true    # 仅对 ST 系生效；llama-cpp 直接读本地 GGUF
KNOWMCP_EMBEDDING__PRELOAD=true             # 启动后台线程预热模型（不阻塞启动）
KNOWMCP_EMBEDDING__NORMALIZE_TEXT=true      # 去 Emoji/折叠空白后再 embedding
KNOWMCP_EMBEDDING__SPARSE=false             # 仅 provider=bge-m3 时开启（dense+sparse）
KNOWMCP_INDEXING__CHUNK_SIZE=480
KNOWMCP_INDEXING__CHUNK_OVERLAP=166
KNOWMCP_INDEXING__BATCH_SIZE=32
KNOWMCP_INDEXING__MAX_WORKERS=4
KNOWMCP_INDEXING__MAX_FILE_BYTES=104857600   # 单文件上限 100MB
KNOWMCP_INDEXING__MAX_CHUNKS_PER_FILE=20000  # 单文件分块上限（0=不限；超出截断+告警）
KNOWMCP_INDEXING__INDEX_BATCH_FILES=64       # 分批解析+嵌入：每窗口文件数（0=不限）
KNOWMCP_INDEXING__INDEX_BATCH_BYTES=64000000 # 分批解析+嵌入：每窗口源字节（0=不限）
KNOWMCP_INDEXING__PARSE_IN_SUBPROCESS=true    # 子进程解析：超时可杀、崩溃不带走服务
KNOWMCP_INDEXING__PARSE_TIMEOUT=120           # 每文件超时 = 此值 + PER_MB × 大小(MB)
KNOWMCP_INDEXING__PARSE_TIMEOUT_PER_MB=10
KNOWMCP_INDEXING__PARSE_MAX_TASKS_PER_CHILD=50
KNOWMCP_INDEXING__LOW_PRIORITY=true          # 索引期间降本进程 CPU 优先级（宿主不卡）
KNOWMCP_INDEXING__DEDUP_BY_CONTENT=true      # 同库相同内容只入库一份
KNOWMCP_INDEXING__ALLOWED_ROOTS=[]           # 限制可索引根目录（空=不限制）
KNOWMCP_INDEXING__SPREADSHEET_ROWS_PER_BLOCK=40
KNOWMCP_OFFICE__ENABLED=true                 # 旧版 .doc/.ppt 经 LibreOffice 转换
KNOWMCP_OFFICE__SOFFICE_PATH=                # soffice(.exe)；留空自动探测
KNOWMCP_OCR__ENABLED=true                    # 本地 OCR（图片 / 扫描 PDF 页）
KNOWMCP_OCR__PROVIDER=rapidocr               # rapidocr | none
KNOWMCP_OCR__MIN_TEXT_CHARS=20               # PDF 页文本低于此值触发 OCR
KNOWMCP_OCR__PDF_DPI=150
KNOWMCP_OCR__EMBEDDED_IMAGES=true            # OCR docx/pptx/pdf 里的嵌入图片
KNOWMCP_OCR__EMBEDDED_IMAGES_MIN_PAGE_CHARS=100  # 页文本层≥该值则跳过嵌入图 OCR（0=总是 OCR）
KNOWMCP_OCR__MIN_IMAGE_PIXELS=40000          # 小于此像素的嵌入图跳过
KNOWMCP_OCR__CACHE_ENABLED=true              # 按图片 hash 缓存 OCR 结果
KNOWMCP_WATCH__ENABLED=false
KNOWMCP_WATCH__TARGETS=[]                   # [{"path":"D:/corpus","collection":"default"}]
KNOWMCP_PARSERS__HTML_TO_MARKDOWN=true       # HTML→Markdown（无 markdownify 自动回退）
KNOWMCP_RETRIEVAL__MIN_SCORE=0              # 低于该相似度不返回（dense/sparse）
KNOWMCP_RETRIEVAL__MAX_PER_SOURCE=0         # 每来源最多片数（0=不限）
KNOWMCP_RETRIEVAL__MAX_LIMIT=20             # 单次返回条数硬上限（0=不限）
KNOWMCP_RETRIEVAL__MAX_RESPONSE_CHARS=12000 # 单次响应文本字符预算（0=不限）
KNOWMCP_RERANK__ENABLED=true
KNOWMCP_RERANK__PROVIDER=lexical          # none | lexical | cross-encoder
KNOWMCP_RERANK__CANDIDATE_MULTIPLIER=4
KNOWMCP_WEB__TIMEOUT=20
KNOWMCP_WEB__MAX_BYTES=5000000
KNOWMCP_DATA_DIR=./data
```

## 10. 部署（纯 CPU 本地）

不涉及容器：在本地 Python 3.11+ 环境直接运行。

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[all]"
cp .env.example .env               # 设置 KNOWMCP_EMBEDDING__DEVICE=cpu
python -m knowmcp.server           # 监听 http://localhost:8001/sse
```

向量库默认使用内嵌 SQLite（`data/vectors.db`，持久化）；需要时可切 `KNOWMCP_STORE__BACKEND=qdrant`
并配置内嵌目录、内存模式或远程 Qdrant（`KNOWMCP_QDRANT__URL`）。
`KNOWMCP_DATA_DIR` 存放索引清单、向量库和各类缓存（均为 SQLite）。

## 11. 测试

- 单元：chunking / parsers / embeddings(hashing) / state / quality（乱码启发式）。
- 集成：用 `HashingEmbeddingProvider` + 临时 SQLite 向量库跑通「索引 → 检索」，
  含单文件不 prune、二进制跳过、过滤表达式、跨库检索。
- 向量库：`test_sqlite_store.py` 覆盖读写、持久化、过滤、删除与压缩、FTS5、sparse/RRF、并发读写，
  并与 `QdrantVectorStore` 比对 dense 排序一致。
- Web：`starlette.testclient` 覆盖上传 / 集合 / 检索 / 路径穿越防护（`test_webui.py`）。
- 真实语料回归：`scripts/table_quality_regression.py` 固定解析 22 个原生 PDF、`tests.xlsx`
  与 6 个扫描/图片样本，比对每张表的质量状态、行列数、表头与整表文本哈希；基线在
  `tests/fixtures/table_quality/expected.json`。fast 层秒级、随 pytest 默认运行；slow 层
  OCR 约 2 分钟，需 `KNOWMCP_TABLE_REGRESSION=1`。源文件或解析结果变化后必须审查 diff
  再 `--update`；数据目录缺失时跳过。
- 真实答案 claim 评测：`scripts/eval_real_claim_support.py` 在 31 道 table benchmark 题上生成
  reader 答案 + 引用，并用 raw OCR 做 claim support。30 题有效：correct 25 / wrong 5；
  correct supported 19/25；wrong rejected 3/5；wrong but supported 2（值在表中重复或 raw OCR
  本身错字）；correct but cited raw text unsupported 6（raw 片段缺值/缺实体）。结论：表格
  单元格答案需要 table-aware 校验，纯文本 claim support 无法验证行列关系。
- Table-aware claim 复测：`scripts/eval_table_claim_support.py` 用 gold 结构重放 25 道有
  行/列标签的题。exact 20/20 correct supported、2/2 wrong rejected（均
  `cell_value_mismatch`）；lookup 19/20 correct supported、2/2 wrong 不再 supported
  （1 个 mismatch、1 个 `ambiguous_cell`），0 wrong supported。011/084 无法用当前
  row/col claim 覆盖；图片表仍无 facts；024 的合并表头会让同一列名命中 3 个子列。详见
  `docs/reppit/table-aware-claim/evaluation.md`。
- 命令：`python -m pytest -q`（无需 GPU/网络）、`python -m ruff check src tests scripts`。
- 冒烟：`python -m knowmcp.server` + `curl` SSE 端点。

## 12. 范围与后续

**M1 交付**：核心模块，Markdown/Text 完整、Code 为 tree-sitter 骨架（可用，
语法包缺失自动降级）、混合检索、增量索引、集合管理、测试。

**M2 交付（已完成）**：

- `CodeParser` 完善：`file_context` / `class` 头部 / `function` 分离，Python/Go/C++
  精准定义捕获，Go 方法与接收者类型关联。
- 新增 `DocumentParser`（PDF via pymupdf、Word via python-docx）与可选 OCR 钩子。
- 新增 `HtmlParser`（bs4 + 正则降级）与 `add_url` 工具（httpx 抓取 + 正文抽取）。
- 依赖分层 extra：`code` / `docs`，缺失即降级，不影响主流程。

**M3 交付（已完成）**：

- 过滤表达式：`SearchFilter` + `filters.py` 解析器（`type/source/path/lang/kind/meta.*`，
  支持 `=`、`!=`、`~`、`^=`，AND 组合，逗号表示 any-of）。
- 重排：`Reranker` 抽象 + `LexicalReranker`（默认，无依赖）与 `CrossEncoderReranker`（可选）。
- 跨库检索：`RetrievalService.search_many` 与 MCP 工具 `search_across`。

**M4 交付（已完成）**：

- 并发索引：两阶段管线（解析/分块并行 + embedding 串行批量），
  `KNOWMCP_INDEXING__MAX_WORKERS`；`CodeParser` 线程局部 parser 保证安全。
- 文件监听：`watcher.py`（watchdog + 防抖 + 删除同步），启动时挂载；
  `index_path` 新增 `base` 以保证监听场景下 `relative_path` 一致。

**M5 交付（已完成）**：

- 结构化日志：`KNOWMCP_SERVER__LOG_FORMAT=text|json`（`logging.py`）。
- Qdrant payload 索引（`content_type` / `source_path` / `metadata.*`），加速过滤；
  本地嵌入式模式自动跳过并记录。（M10 起默认改用 SQLite 后端，过滤字段由 SQLite 索引承担。）
- 查询向量 LRU 缓存（`CachedEmbeddingProvider`，`EMBEDDING__CACHE_SIZE`）。
- 可观测：`search`/`search_across` 返回 `elapsed_ms`；`health` 含 `version`。
- 优雅关闭：`App.close()` 停止监听、关闭 manifest 与向量库连接。
- 客户端接入文档：`docs/clients.md`（Cursor / opencode / Claude Desktop / 通用）。

**M6 交付（已完成）**：

- 本地 Web 控制台（`webui.py`，同进程）：拖拽/文件夹上传、集合管理、检索测试、
  后台任务与进度、`no-store` + 自动刷新、上传路径穿越防护。
- 本地优先离线加载：`LOCAL_FILES_ONLY`（默认 true）→ 设 `HF_HUB_OFFLINE` 并把
  `local_files_only` 传给 sentence-transformers，避免无外网时连接重试卡死。
- BGE-M3 稀疏改用 `FlagEmbedding.BGEM3FlagModel`，**单模型一次前向产出 dense+sparse**，
  从本地快照目录加载（无需 ONNX）；`embed_documents_full` 让索引阶段一次算完。
- 抽取质量自检（`quality.py`）：`IndexStats.low_quality_files`，并可保持 `KNOWMCP_OCR__ENABLED=true` 走 OCR 回退。
- 修复：单文件索引不再 prune 同级（Web 逐个上传 / 监听单文件重索引安全）；
  `list_collections` 返回对象；sparse 检索失败回退 dense；监听路径规范化。
- 一键启动：`start.cmd` / `start.ps1`（含“已在运行则不再启动”防呆）/ `start-cpu.sh`。

**M7 交付（已完成）**：

- 本地 OCR 抽象（`ocr/`，`OcrSettings`）：`rapidocr`（ONNX + 自带 PP-OCR 模型，纯 CPU 离线）/
  `none`；不可用自动降级并告警。
- `.pptx` 解析（`python-pptx`，逐幻灯片，含表格/备注）；`ContentType.IMAGE` 新增。
- `ImageParser`：图片 OCR 入库；`DocumentParser`：无文本/低文本 PDF 页自动 OCR 回退。
- 二进制黑名单调整：移出图片扩展名与 `.pptx`（其余仍跳过）；OCR 结果与页面/图片一并入库并标记 `metadata.ocr`。

**M8 交付（已完成）**：

- docx/pptx/pdf 内**嵌入图片** OCR（`OCR__EMBEDDED_IMAGES`，按 `MIN_IMAGE_PIXELS` 过滤图标噪声，
  扫描页不重复 OCR）。
- OCR 结果缓存：`CachingOcrEngine`（内存 LRU + `data/ocr_cache.db` 持久化），按图片 hash 去重；
  `App.close()` 关闭连接。

**M9 交付（已完成）**：

- Excel：`SpreadsheetParser`（openpyxl/xlrd），`ContentType.SPREADSHEET`，**按行分块 + 每块重复表头**。
- 旧版 Office：`LegacyOfficeParser` 经 LibreOffice 转换 `.doc/.ppt` → `.docx/.pptx` 后解析；
  `OFFICE__SOFFICE_PATH` 可配置，未安装时跳过并记录错误。
- 二进制黑名单移出 `.doc/.xls/.xlsx/.ppt`。
