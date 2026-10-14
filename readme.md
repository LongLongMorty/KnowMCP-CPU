# KnowMCP（CPU 本地版）

本地优先（local-first）的**多源知识库检索服务**，统一以 **MCP Server（SSE）** 对外，
供多个 agent（Claude Desktop / Cursor / opencode / 自研 agent 等）接入复用。

> 本仓库是 **纯 CPU 本地版本**：**不需要 GPU**，也不需要任何外部服务，
> 使用本地模型 + 内嵌 SQLite 向量库即可跑通全链路。
>
> 核心链路：多源内容 → 分类解析 → 分块 → 向量化 → 统一索引 → 混合检索（只返回片段，不生成答案）。
> 详细设计见 [`docs/design.md`](docs/design.md)，需求分析见 [`docs/requirements.md`](docs/requirements.md)。

## 特性

- **纯 CPU 运行**：默认 `Qwen3-Embedding-0.6B`（GGUF Q4_K_M，经 llama.cpp）：检索质量高、体积约 0.4GB（需 Python 3.11/3.12 + `llama-cpp-python`；注意 **CPU 建库较慢**，见「真实业务测试集测试结果」）。零依赖回退用 `BAAI/bge-base-zh-v1.5`（768 维）；也可切 `BAAI/bge-m3`（dense+sparse）或 `microsoft/harrier-oss-v1-0.6b`，`EmbeddingProvider` 抽象还支持 Qwen 系列；无模型时用内置 `hashing` provider 降级。选型实测见「[检索质量实测](#检索质量实测cpu-模型选型)」。
- **内嵌向量库**：默认 SQLite + 内存 numpy 矩阵，单文件、零依赖，10 万块检索约 9ms；需要共享或超大规模时可一行切到远程 Qdrant。
- **多源分类解析**：Markdown / 纯文本 / 代码（tree-sitter：Python、Go、C++，精准捕获 class/function 与导入上下文）/ PDF / Word(`.docx`) / PowerPoint(`.pptx`) / **Excel(`.xlsx/.xls`，表头随块重复)** / 旧版 Office(`.doc/.ppt`，经 LibreOffice 转换) / **HTML 网页（先转 Markdown，保留表格/列表/代码/链接；`add_url`）** / **图片 OCR**。
- **本地 OCR**：图片、无文本层/扫描的 PDF 页，以及 docx/pptx/pdf 中的**嵌入图片**（图表/截图）都会 OCR
  （RapidOCR，ONNX Runtime + 自带模型，纯 CPU 离线）；结果按图片内容 hash 缓存（`data/ocr_cache.db`），
  重复索引不重复识别；不可用时自动跳过，不影响其它类型。
- **混合检索**：稠密语义 + 稀疏向量（`bge-m3`）或 SQLite FTS5 关键词（可选），RRF 融合。
- **过滤表达式**：`type=code AND lang=python AND path^=src/`，支持类型/语言/路径/source/元数据。
- **结果重排**：默认词法重排（无依赖），可切换交叉编码器 `bge-reranker-v2-m3`；支持跨库检索。
- **增量索引 + 去重**：基于内容 hash，仅重索引变更文件，删除同步清理；**同集合内相同内容的文件只入库一份**（副本/改名），**检索结果也按内容去重**（含跨库）。
- **抽取质量自检**：索引时统计替换符/异常脚本字符比例，疑似乱码的文件会在 `index_path` 返回的
  `low_quality_files` 中列出并告警（区分「真·抽取损坏」与「显示乱码」），可对扫描/CNKI 类 PDF 开 OCR。
- **自动保持同步**：通过 MCP / Web 索引过的文件夹会自动登记，服务启动时和之后每 10 分钟增量对账一次，
  把关机期间的修改、删除和之前失败的文件都补上；向量部分缺失的文件会自动重建（整库向量丢失时只告警，
  不静默全量重嵌）。1000 个文件没变化时对账约 0.16 秒。
- **文件监听**（可选）：watchdog 监听目录，变更防抖后自动增量更新，把改动生效的延迟从分钟级缩短到秒级。
- **多知识库隔离**：一个 collection = 一个知识库。
- **MCP 双传输 + REST**：同一端口（默认仅本机 `127.0.0.1:8001`）同时提供 HTTP+SSE（`/sse`）、
  Streamable HTTP（`/mcp`）与纯 HTTP REST（`/api/*`），覆盖原生 MCP 到“只能发 HTTP”的各种 agent。
- **Web 控制台**：内置本地网页（拖拽上传 → 自动增量索引 → 检索测试 + 集合管理），默认与 MCP 同端口（`http://127.0.0.1:8001/`）。

## 架构

```
MCP clients ──SSE──▶ MCP Server ──┬── Indexing Pipeline ──▶ Parsers ──▶ Chunking
                                  │                              │
                                  └── Retrieval Service ──▶ EmbeddingProvider (Qwen3-GGUF / bge-base / bge-m3 / Hashing)
                                                                 │
                                                 VectorStore (SQLite + numpy，默认 / Qdrant 可选)
```

## 快速开始（CPU 本地）

### 环境要求

- **Python 3.11+**（默认 embedder `llama-cpp`/GGUF 需 **Python 3.11/3.12**：`llama-cpp-python` 暂无 3.13/3.14 的 wheel；在更高版本上请改回 `sentence-transformers` 系模型）。
- 建议 16GB+ 内存、多核 CPU、SSD（首次索引较慢）
- **无需 GPU、无需外部服务**

### 一键启动（快捷脚本）

- **Windows**：双击 `start.cmd`，或在该目录执行 `.\start.ps1`
  （自动建 venv（**优先 Python 3.12**）、装依赖与 `llama-cpp-python`、生成 `.env`、启动服务并打开控制台）。
- **Linux / macOS**：`bash start-cpu.sh`。

可选参数：`.\start.ps1 -NoBrowser`（不自动开浏览器）、`.\start.ps1 -DryRun`（只检查环境）。

启动后：MCP `http://localhost:8001/sse`，Web 控制台 `http://127.0.0.1:8001/`（与 MCP 同端口）。

> 默认 embedder 是 `llama-cpp` 的 GGUF，需**先准备 GGUF 文件**放到 `MODEL_PATH`（见
> 「[检索质量实测](#检索质量实测cpu-模型选型)」的 GGUF 小节）。不想用 GGUF 就切到 `.env.example` 里的
> 「零依赖回退」`bge-base-zh-v1.5`。

### 1. 安装依赖（手动）

> 默认 embedder（`llama-cpp`）**不需要 torch/sentence-transformers**，用下面的精简安装更快（省 ~2.5GB）。

```powershell
# Windows PowerShell（用 Python 3.12）
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[docs,ocr,code,watch]"          # 解析 / OCR / tree-sitter / watchdog（不含 torch）
pip install llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
```

```bash
# Linux / macOS
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[docs,ocr,code,watch]"
pip install llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
```

> 需要 `bge-m3` / `harrier` / `bge-base-zh` 等 sentence-transformers 系（会装 torch）时：`pip install -e ".[all,llama]"`。
> 若在 Python 3.13/3.14（`llama-cpp-python` 无 wheel）或不想用 GGUF：装 `pip install -e ".[all]"`，
> 并把 `.env` 切到「零依赖回退」的 `bge-base-zh-v1.5`。

### 2. 配置 `.env`

```bash
cp .env.example .env
```

CPU 版本的关键配置（完整项见 [`.env.example`](.env.example)）：

```env
# 本地 CPU 模型（默认：Qwen3-Embedding-0.6B GGUF Q4_K_M，经 llama.cpp；质量最高、建库编码最快、约 0.4GB）
# 需 Python 3.11/3.12 且已 install llama-cpp-python；查询指令由 query_prompt_name=auto 自动套用。
KNOWMCP_EMBEDDING__PROVIDER=llama-cpp
KNOWMCP_EMBEDDING__MODEL_PATH=models/gguf/Qwen3-Embedding-0.6B.Q4_K_M.gguf
KNOWMCP_EMBEDDING__MODEL_NAME=Qwen3-Embedding-0.6B.Q4_K_M.gguf
KNOWMCP_EMBEDDING__DIMENSION=1024
KNOWMCP_EMBEDDING__SPARSE=false
KNOWMCP_EMBEDDING__N_THREADS=8

# 服务地址（安全默认仅本机；局域网访问再改为 0.0.0.0，服务无认证，慎用）
KNOWMCP_SERVER__HOST=127.0.0.1
KNOWMCP_SERVER__PORT=8001

# 存储：内嵌 SQLite 向量库（默认，持久化到 data/vectors.db）
KNOWMCP_STORE__BACKEND=sqlite
```

> GGUF 模型需自行准备（`models/` 不入库）：下载官方 `Qwen/Qwen3-Embedding-0.6B-GGUF` 的 `Q8_0`
> 或社区 Q4_K_M，放到 `MODEL_PATH`。
> **零依赖回退**（不装 llama.cpp 也能跑）：`PROVIDER=sentence-transformers`、`MODEL_NAME=BAAI/bge-base-zh-v1.5`、
> `DIMENSION=768`、`QUERY_PROMPT=为这个句子生成表示以用于检索相关文章：`，并清空 `MODEL_PATH`。
> 切换任意模型后都要**重建集合重新索引**（维度不同会报 `Recreate the collection and re-index after switching models`）。

存储的三种选择见下文「[存储](#存储)」。

### 3. 启动服务

```bash
python -m knowmcp.server
```

服务监听 `http://localhost:8001/sse`（端口由 `KNOWMCP_SERVER__PORT` 决定）。

> **离线 / 本地优先**：默认的 `llama-cpp` 直接读本地 `.gguf`，不联网。`LOCAL_FILES_ONLY=true`（仅对
> sentence-transformers 系生效）保证 ST 模型只从本地缓存加载；用 ST 系模型且首次需联网下载时，
> 设 `KNOWMCP_EMBEDDING__LOCAL_FILES_ONLY=false`。

### 4. 冒烟测试

```bash
python scripts/smoke_client.py http://127.0.0.1:8001/sse
```

脚本会依次调用 `list_tools` / `health` / `add_text` / `search` / `search_across` / `collection_stats`。

### 5. 索引与检索

推荐通过 MCP 工具完成：

```
index_path(collection="myproject", path="D:/code/myproject")
search(collection="myproject", query="混合检索是如何实现的", mode="hybrid")
```

查看集合统计：

```bash
python test_cpu.py
```

## MCP 工具

| Tool | 说明 |
|---|---|
| `search` | 检索片段，返回 `{count, results[]}`（含来源、分数、命中方式、重排分，以及 `modified_at` 文件修改时间 / `indexed_at` 索引时间）；支持 `filter` 表达式与 `rerank` |
| `search_across` | 跨多个集合检索并合并结果 |
| `index_path` | 索引入口文件/目录，增量、可 `force`；**异步返回 `task_id`**（`MCP_INDEX_ASYNC=false` 时同步返回统计） |
| `task_status` | 查询异步索引任务的状态与结果（IndexStats） |
| `sync` | 立即重新扫描已登记的文件夹，应用新增 / 修改 / 删除（后台执行，返回 `task_id`） |
| `sync_status` | 查看保持同步的文件夹，以及每个文件夹的上次同步时间、状态和错误 |
| `unsync` | 停止同步某个文件夹（已索引的内容保留） |
| `add_text` | 直接写入一段文本；超过 `ADD_TEXT_ASYNC_CHARS`（默认 50000 字）**转后台返回 `task_id`**，小文本同步返回 |
| `add_url` | 抓取网页并索引正文；**默认后台执行返回 `task_id`**（`MCP_INDEX_ASYNC=false` 时同步） |
| `list_collections` | 列出所有集合，返回 `{count, collections[]}` |
| `collection_stats` | 单个集合的文件 / 分块 / 向量统计 |
| `create_collection` / `delete_collection` | 创建/删除知识库 |
| `delete_document` | 按来源删除单个文档 |
| `health` | 组件健康状态 |

## 客户端接入

同一端口支持三种接入：**HTTP+SSE** `http://localhost:8001/sse`、**Streamable HTTP** `http://localhost:8001/mcp`、
**REST 兜底** `http://localhost:8001/api/*`。各客户端配置速查表与 MCP 配置见 [`docs/clients.md`](docs/clients.md)，
给 agent 的系统提示词见 [`docs/agent-prompt.md`](docs/agent-prompt.md)；命令行可用
`python scripts/mcp_call.py --list`（`--transport sse|http`）。
本仓库已内置项目级 [`opencode.json`](opencode.json)（opencode 重启即用）与 `.mcp/servers.json`（通用样例）。

```json
{
  "mcpServers": {
    "knowmcp": {
      "url": "http://localhost:8001/sse"
    }
  }
}
```

典型用法：

1. `index_path(collection="myproject", path="D:/code/myproject")`
2. `search(collection="myproject", query="...", mode="hybrid")`

## Web 控制台

服务启动时会**在同一进程**内附带一个本地网页控制台，**默认与 MCP 同端口**：`http://127.0.0.1:8001/`
（`KNOWMCP_UI__API_ON_MCP=true`，控制台页挂在该端口根路径）。无需额外安装，直接浏览器打开即可：

> 若想用独立端口（如 8002）跑控制台，设 `KNOWMCP_UI__ENABLED=true`（`__HOST`/`__PORT` 见配置表）。

- **上传资料**：拖拽**文件或整个文件夹**（或点按钮选择）→ 进入**待上传列表**（可增删、显示大小）→
  点「开始上传」→ **流式落盘**到 `data/corpus/<collection>/`（大文件不占内存）→ 上传完成后对整个集合
  目录做**一次批量索引**（增量、可 prune，避免逐文件开销），下方显示进度/结果。
  目标集合用**下拉框选择**（或选「＋ 新建集合…」输入新名字）；不存在会自动创建。
- **集合管理**：创建 / 删除集合，查看文件、分块、向量数量；列表每 5 秒自动刷新。
- **检索测试**：下拉选集合、输入查询，切换 `hybrid / dense / sparse`，查看命中片段、来源、`matched_by` 与 `rerank_score`。

多个文件可一次拖入，逐个增量索引且**互不影响**（每次只替换该文件自身的向量）。重复上传同一文件因内容 hash
不变会被自动跳过。接口响应带 `Cache-Control: no-store`，新建集合后无需手动刷新即可见。

> 控制台与 MCP 服务共用同一进程和同一个向量库（检索用的向量常驻在该进程内存里），因此
> **不要**再单独启动多个实例指向同一个 `data/vectors.db`，否则彼此看不到对方新写入的向量。默认仅监听 `127.0.0.1`；如需局域网访问，
> 改 `KNOWMCP_UI__HOST` 并自行评估风险（无认证）。

## 配置

所有配置通过环境变量（前缀 `KNOWMCP_`，嵌套用 `__`）或 `.env` 设置，详见 [`.env.example`](.env.example)。

常用项：

| 变量 | 默认 | 说明 |
|---|---|---|
| `KNOWMCP_SERVER__HOST` / `__PORT` | `127.0.0.1` / `8000`（CPU `.env` 用 `8001`） | 监听地址；局域网访问设 `0.0.0.0`（无认证，慎用） |
| `KNOWMCP_SERVER__ALLOWED_HOSTS` | `["localhost","127.0.0.1","::1"]` | 允许的 Host/Origin（防 DNS-rebinding / CSRF）；绑定 0.0.0.0 时需加入局域网 IP/主机名 |
| `KNOWMCP_SERVER__TOKEN` | 空 | Bearer 鉴权；空=不鉴权（仅限本机）。绑定非回环地址而无 token 时**拒绝启动** |
| `KNOWMCP_SERVER__ADD_TEXT_ASYNC_CHARS` | `50000` | `add_text` 超过该字符数转后台（返回 `task_id`）；`add_url` 始终后台 |
| `KNOWMCP_UI__ENABLED` / `__HOST` / `__PORT` | `false` / `127.0.0.1` / `8002` | 是否**额外**起独立控制台服务（默认关闭，控制台挂在 MCP 端口的 `/`） |
| `KNOWMCP_UI__API_ON_MCP` | `true` | 把控制台页与 REST API（`/api/*`）挂到 MCP 端口（8001） |
| `KNOWMCP_STORE__BACKEND` | `sqlite` | 向量库后端：`sqlite`（默认）/ `qdrant`（使用下面的 `QDRANT__*`） |
| `KNOWMCP_STORE__PATH` | 空 | SQLite 文件路径；空 = `<DATA_DIR>/vectors.db` |
| `KNOWMCP_STORE__KEYWORD_SEARCH` | `false` | hybrid 模式融合 FTS5 关键词结果（模型无 sparse 时生效） |
| `KNOWMCP_QDRANT__PATH` | 空 | 仅 `qdrant` 后端：内嵌本地目录（旧方案） |
| `KNOWMCP_QDRANT__LOCATION` | 空 | 仅 `qdrant` 后端：`:memory:` |
| `KNOWMCP_QDRANT__URL` | `http://localhost:6333` | 仅 `qdrant` 后端：远程 Qdrant 地址 |
| `KNOWMCP_EMBEDDING__PROVIDER` | `llama-cpp` | `llama-cpp`/`gguf`（GGUF，默认）/ `sentence-transformers`/`st`（通用 ST 模型）/ `bge-m3` / `hashing` |
| `KNOWMCP_EMBEDDING__MODEL_NAME` | `Qwen3-Embedding-0.6B.Q4_K_M.gguf` | 集合指纹用；换 GGUF 量化改此项，并同步 `DIMENSION` 后重建集合 |
| `KNOWMCP_EMBEDDING__MODEL_PATH` | 空 | 仅 `provider=llama-cpp`：`.gguf` 路径（空=用 `MODEL_NAME`） |
| `KNOWMCP_EMBEDDING__N_THREADS` | `0` | 仅 `provider=llama-cpp`：llama.cpp 线程（0=库默认；0.6B 约 4–8 足够） |
| `KNOWMCP_EMBEDDING__N_CTX` / `__N_BATCH` | `2048` / `0` | 仅 `provider=llama-cpp`：上下文长度 / 计算批（0=取 `N_CTX`；**须 ≥ 最长序列**，否则长文本向量失真） |
| `KNOWMCP_EMBEDDING__DIMENSION` | `1024` | 向量维度；换模型同步改（bge-base-zh=768、bge-small-zh=512、harrier/bge-m3=1024） |
| `KNOWMCP_EMBEDDING__QUERY_PROMPT` | 空（Qwen3 用 `auto` 自动套指令） | 查询指令前缀，**只作用于 query**；`llama-cpp`+Qwen3 用 `QUERY_PROMPT_NAME=auto`，`bge-*-zh-v1.5` 需手填 |
| `KNOWMCP_EMBEDDING__DEVICE` | `cpu` | `cpu` / `cuda` |
| `KNOWMCP_EMBEDDING__LOCAL_FILES_ONLY` | `true` | 只用本地模型缓存，禁止联网下载 |
| `KNOWMCP_EMBEDDING__PRELOAD` | `true` | 启动时在**后台线程**预热模型（不阻塞启动，首个检索不再等模型加载） |
| `KNOWMCP_EMBEDDING__NORMALIZE_TEXT` | `true` | embedding 前归一化（去 Emoji、折叠空白），文档与查询统一 |
| `KNOWMCP_EMBEDDING__DISK_CACHE` | `true` | 文档向量磁盘缓存（`data/embedding_cache.db`）；文本未变即复用，文件小改只重嵌变化的块 |
| `KNOWMCP_EMBEDDING__DISK_CACHE_SIZE` | `0` | 向量缓存条目上限（0=不限） |
| `KNOWMCP_EMBEDDING__SPARSE` | `false` | 启用稀疏向量（仅 `provider=bge-m3`；FlagEmbedding 单模型一次产出 dense+sparse） |
| `KNOWMCP_DATA_DIR` | `./data` | 数据目录（清单 SQLite + 上传落盘的 `corpus/`） |
| `KNOWMCP_INDEXING__ALLOWED_ROOTS` | `[]` | 限制 `index_path` 可索引的根目录（空=不限制；REST `/api/index` 默认仅允许 data 目录） |
| `KNOWMCP_INDEXING__SPREADSHEET_ROWS_PER_BLOCK` | `40` |  Excel 每块行数（表头在每块重复，保留列上下文） |
| `KNOWMCP_OFFICE__ENABLED` / `__SOFFICE_PATH` / `__TIMEOUT` | `true` / 空(自动探测) / `120` | 旧版 `.doc/.ppt` 经 LibreOffice 转换（需本机装 LibreOffice） |
| `KNOWMCP_INDEXING__CHUNK_SIZE` | `1200` | 分块长度（字符） |
| `KNOWMCP_INDEXING__CHUNK_OVERLAP` | `200` | 分块重叠（字符） |
| `KNOWMCP_INDEXING__MAX_WORKERS` | `4` | 并行解析线程数（CPU 内存紧张时调小） |
| `KNOWMCP_INDEXING__MAX_FILE_BYTES` | `2000000`（`.env.example` 用 `104857600`=100MB） | 单文件大小上限（字节）；越大越慢，见 [`项目审查报告1010.md`](项目审查报告1010.md) |
| `KNOWMCP_INDEXING__MAX_CHUNKS_PER_FILE` | `20000` | 单文件最大分块数（0=不限）；超出截断并告警，兜底超大文档耗时 |
| `KNOWMCP_INDEXING__PARSE_IN_SUBPROCESS` | `false`（`.env.example`/`.env` 用 `true`） | 每个文件在子进程解析：卡死可超时强杀、原生库崩溃不带走服务（P0 健壮性） |
| `KNOWMCP_INDEXING__PARSE_TIMEOUT` / `__PARSE_TIMEOUT_PER_MB` | `120` / `10` | 每文件解析超时 = 前者 + 后者 × 文件大小(MB) |
| `KNOWMCP_INDEXING__PARSE_MAX_TASKS_PER_CHILD` | `50` | 解析子进程每 N 个文件回收一次（归还内存、缩小崩溃影响面） |
| `KNOWMCP_INDEXING__LOW_PRIORITY` | `false`（`.env.example`/`.env` 用 `true`） | 索引期间降低本进程 CPU 优先级，建库时前台不卡（空闲时仍吃满核） |
| `KNOWMCP_INDEXING__DEDUP_BY_CONTENT` | `true` | 同集合内内容相同的文件只入库一份（副本/改名；`force` 时忽略） |
| `KNOWMCP_OCR__ENABLED` | `true` | 图片 / 扫描 PDF 页 OCR（RapidOCR，本地离线） |
| `KNOWMCP_OCR__PROVIDER` | `rapidocr` | `rapidocr` / `none` |
| `KNOWMCP_OCR__MIN_TEXT_CHARS` | `20` | PDF 页文本少于该值即触发 OCR |
| `KNOWMCP_OCR__PDF_DPI` | `150` | 渲染 PDF 页做 OCR 的 DPI |
| `KNOWMCP_OCR__EMBEDDED_IMAGES` | `true` | 是否 OCR docx/pptx/pdf 里的嵌入图片 |
| `KNOWMCP_OCR__EMBEDDED_IMAGES_MIN_PAGE_CHARS` | `100` | PDF 页文本层≥该字符数时跳过嵌入图 OCR（文字版页面冗余；0=总是 OCR） |
| `KNOWMCP_OCR__MIN_IMAGE_PIXELS` | `40000` | 小于该像素的嵌入图（图标/项目符号）跳过 |
| `KNOWMCP_OCR__MAX_IMAGE_ASPECT_RATIO` | `8` | 长宽比超过该倍数的图（装饰线/边框/横幅）OCR 前跳过；0=不按比例过滤 |
| `KNOWMCP_OCR__CACHE_ENABLED` | `true` | 按图片 hash 缓存 OCR 结果 |
| `KNOWMCP_SYNC__ENABLED` | `true` | 已登记文件夹自动保持同步（启动对账 + 定时对账） |
| `KNOWMCP_SYNC__INTERVAL_MINUTES` | `10` | 定时对账间隔（分钟），0 = 只在启动时和手动 `sync` 时对账 |
| `KNOWMCP_SYNC__REGISTER_ON_INDEX` | `true` | 通过 MCP / Web 索引文件夹时自动登记（MCP 可用 `keep_synced=false` 跳过） |
| `KNOWMCP_WATCH__ENABLED` | `false` | 是否启用文件监听 |
| `KNOWMCP_WATCH__TARGETS` | `[]` | JSON：`[{"path":"D:/corpus","collection":"default"}]` |
| `KNOWMCP_RERANK__ENABLED` | `true` | 是否启用重排 |
| `KNOWMCP_RERANK__PROVIDER` | `lexical` | `none` / `lexical` / `cross-encoder` |
| `KNOWMCP_RERANK__MODEL_NAME` | `BAAI/bge-reranker-v2-m3` | cross-encoder 模型 |
| `KNOWMCP_RERANK__CANDIDATE_MULTIPLIER` | `4` | 重排候选倍数 |
| `KNOWMCP_PARSERS__HTML_TO_MARKDOWN` | `true` | HTML 先转 Markdown（保留表格/列表/代码）；无 markdownify 自动回退纯文本 |
| `KNOWMCP_RETRIEVAL__MIN_SCORE` | `0` | 丢弃原始相似度低于阈值的片段（仅 dense/sparse；0=关） |
| `KNOWMCP_RETRIEVAL__MAX_PER_SOURCE` | `0` | 每个来源最多返回片段数（0=不限）；提升结果多样性 |
| `KNOWMCP_RETRIEVAL__MAX_LIMIT` | `20` | 单次检索返回条数硬上限（0=不限）；防 agent 传超大 `limit` |
| `KNOWMCP_RETRIEVAL__MAX_RESPONSE_CHARS` | `12000` | 单次响应文本总字符预算（0=不限）；超出丢弃，跨界片段截断并标 `truncated` |

> **稀疏向量 / 混合检索**：`KNOWMCP_EMBEDDING__SPARSE=true`（仅当 `provider=bge-m3` 才有意义；默认的
> `llama-cpp`/Qwen3 与 `bge-base-zh` 都是纯 dense，无需开启）时使用 `FlagEmbedding` 的
> `BGEM3FlagModel`——**同一个模型实例一次前向同时产出 dense + sparse**，不会额外再占一份内存；
> 直接从本地快照目录加载，**无需 ONNX 文件、无需联网**。若缓存缺失或 FlagEmbedding 不可用，
> 会自动禁用稀疏（`health.supports_sparse=false`），`mode=hybrid` 退化为纯 dense，服务不受影响。
> 设 `SPARSE=false` 则走更轻量的 sentence-transformers 纯 dense 模式。

### 切换到 Qwen Embedding

`EmbeddingProvider` 已解耦。只需两步，不影响主流程：

1. 在 `src/knowmcp/embeddings/` 下实现新 Provider（继承 `EmbeddingProvider`）。
2. 在 `embeddings/__init__.py` 的 `_REGISTRY` 注册，并设置
   `KNOWMCP_EMBEDDING__PROVIDER` / `KNOWMCP_EMBEDDING__MODEL_NAME`。

## 存储

向量库后端由 `KNOWMCP_STORE__BACKEND` 选择：

| 后端 | 配置 | 特点 |
|---|---|---|
| **SQLite（默认，推荐）** | `KNOWMCP_STORE__BACKEND=sqlite` | 一个文件 `data/vectors.db`，零外部依赖；检索时用内存 numpy 矩阵做精确匹配，10 万块约 9ms |
| 内嵌 Qdrant | `STORE__BACKEND=qdrant` + `QDRANT__PATH=qdrant_data` | 旧方案；纯 Python 实现，10 万块检索约 0.5 秒 |
| 内存 Qdrant | `STORE__BACKEND=qdrant` + `QDRANT__LOCATION=:memory:` | 进程退出数据丢失，适合冒烟测试 |
| 远程 Qdrant | `STORE__BACKEND=qdrant` + `QDRANT__URL=http://localhost:6333` | 可共享、超大规模（HNSW）；需另起 Qdrant 服务 |

```env
KNOWMCP_STORE__BACKEND=sqlite
KNOWMCP_STORE__PATH=              # 留空 = <DATA_DIR>/vectors.db
KNOWMCP_STORE__KEYWORD_SEARCH=false
```

SQLite 后端实测（1024 维，`scripts/bench_store.py`）：

| 规模 | 检索 | 写入 | 重启后载入 | 磁盘 |
|---|---|---|---|---|
| 2 万块 | 1.8ms | 0.17ms/块 | 0.5 秒 | 106MB |
| 10 万块 | 8.6ms | 0.32ms/块 | 4.9 秒 | 529MB |

- 向量常驻内存，约 4KB/块。50 万块以上建议改用远程 Qdrant。
- 重启后的载入在 `EMBEDDING__PRELOAD=true` 的后台预热中完成，不阻塞首次检索。
- `KEYWORD_SEARCH=true` 时，hybrid 模式会把 SQLite FTS5 关键词结果与 dense 结果做 RRF 融合（仅在模型没有 sparse 向量时生效）。
  实测和默认的词法重排叠加后效果变差，且 10 万块时较慢，所以默认关闭。

**从旧的内嵌 Qdrant 迁移**：先停服务，再运行下面的命令。脚本直接复制向量，不重新计算 embedding，也不修改 `qdrant_data`：

```bash
python scripts/migrate_qdrant_to_sqlite.py
```

不迁移的话，manifest 仍记着"已索引"，增量索引会跳过这些文件，集合一直是空的。服务启动时会对此打警告。

## 测试

```bash
pip install -r requirements-dev.txt
python -m pytest -q       # 使用 hashing provider + 临时 SQLite 向量库，无需 GPU、无需模型
python -m ruff check src tests scripts
```

## 性能

在 24 核 CPU、`Qwen3-Embedding-0.6B`（GGUF Q4_K_M，llama.cpp）、SQLite 向量库、默认词法重排下实测：

- **首次调用**：加载 GGUF 数秒（`harrier`/`bge-m3` torch 约十几秒）；`EMBEDDING__PRELOAD=true` 时在后台预热。
- **检索**：单次 `search` 约 70ms（查询 embedding 为主）；向量库本身 10 万块约 9ms。
- **索引**：CPU embedding 是主要开销，**真实块约 0.2–1.0 秒/块**（Qwen3 Q4 + llama.cpp，随块长显著变化：<300 字 ≈0.19s、≥700 字 ≈1.0s；加线程/批大小基本无效）；需要 OCR 的页每页 3.5–11 秒。真实语料实测见 [`真实业务测试集测试结果.md`](真实业务测试集测试结果.md)。
- **内存**：Qwen3 Q4 约 0.4GB（GGUF）+ 运行时；`bge-base-zh` 约 0.8GB、`harrier` 约 1.8GB、`bge-m3` 约 2.3GB。向量约 4KB/块。
- **规模**：SQLite 后端在 10 万块内检索保持毫秒级；50 万块以上建议远程 Qdrant。
- 各环节瓶颈与调优建议详见 [`项目审查报告1010.md`](项目审查报告1010.md)。

### 检索质量实测（CPU 模型选型）

同一语料（`test/`，9 个文件 / 320 块，中英混合）与同一份 168 条标注（[`scripts/eval_queries_test.json`](scripts/eval_queries_test.json)）、
默认词法重排、`limit=10`，在 24 核 CPU 上对比六组配置：

| 配置 | Hit@1 | R@5 | R@10 | MRR | 查询 ms/q | 索引 320 块 | 模型体积 |
|---|---|---|---|---|---|---|---|
| **bge-base-zh-v1.5**（dense，默认） | 0.685 | 0.911 | 0.946 | 0.787 | 19.7 | 56 s | 0.41 GB |
| bge-small-zh-v1.5（dense，极速档） | 0.649 | 0.905 | 0.946 | 0.764 | **7.8** | **17 s** | **0.10 GB** |
| harrier-oss-v1-0.6b（dense） | **0.756** | 0.946 | 0.952 | **0.843** | 68.0 | 238 s | 1.14 GB |
| Qwen3-Embedding-0.6B（dense，带查询指令） | 0.738 | 0.905 | 0.935 | 0.814 | 70.8 | 132 s | 1.14 GB |
| bge-m3（dense） | 0.714 | 0.946 | 0.958 | 0.817 | 43.1 | 158 s | 2.27 GB |
| bge-m3（+sparse，hybrid） | 0.679 | 0.940 | 0.958 | 0.798 | 77.8 | 264 s | 2.27 GB |

> 注：「索引 320 块」是 eval 对 `test/` 的**整体墙钟时间（含解析/OCR）**，不是纯 embedding；纯 embedding 速度见下方 GGUF 小节与
> [`真实业务测试集测试结果.md`](真实业务测试集测试结果.md)。

关掉词法重排（裸向量排序）时的 Hit@1：harrier 0.673、bge-m3 hybrid **0.708**、bge-m3 dense 0.643、
Qwen3-Embedding-0.6B 0.637、bge-base-zh **0.536**、bge-small-zh 0.524。即词法重排对除 `bge-m3` sparse 外的模型
都是正收益（bge-small **+0.125**、bge-base **+0.149**、Qwen3 **+0.101**），但与 `bge-m3` 的 sparse 融合相互干扰（−0.029）。

**选型结论**：**项目默认 = `Qwen3-Embedding-0.6B` GGUF Q4_K_M（llama.cpp）**——质量接近最高档（Hit@1 0.738）、
体积约 0.4GB、**无需 torch**；代价是需 Python 3.11/3.12，且 **CPU 嵌入建库较慢**（真实块 0.2–1.0 s/块，见真实测试报告）。
零依赖回退用 `bge-base-zh-v1.5`（768 维，torch，查询最快 ~20ms）；`bge-small-zh-v1.5` 是**极速档**（0.1GB、查询 ~8ms、
R@5 与 bge-base 接近，建库更快）。追求最高 top-1 用 `harrier`（0.756）；要更强关键词召回且能接受开销用 `bge-m3`（此时不要再叠词法重排）。复现：
`python scripts/eval_retrieval.py --corpus test --queries scripts/eval_queries_test.json --rebuild`。

### GGUF / llama.cpp（Qwen3-Embedding 量化）

decoder 架构的嵌入模型（如 Qwen3-Embedding）走 llama.cpp 的 GGUF 比 ONNX/torch 更合适：体积小、建库快、质量几乎无损。
设 `PROVIDER=llama-cpp` 即可（`llama-cpp-python` 为可选依赖）：

```env
KNOWMCP_EMBEDDING__PROVIDER=llama-cpp
KNOWMCP_EMBEDDING__MODEL_PATH=D:/models/Qwen3-Embedding-0.6B.Q4_K_M.gguf
# MODEL_NAME 用于集合指纹；GGUF 不同量化用不同值，避免混用向量
KNOWMCP_EMBEDDING__MODEL_NAME=Qwen3-Embedding-0.6B.Q4_K_M.gguf
KNOWMCP_EMBEDDING__DIMENSION=1024
KNOWMCP_EMBEDDING__QUERY_PROMPT=Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:
KNOWMCP_EMBEDDING__N_THREADS=8
```

Qwen3-Embedding-0.6B 量化前后（`test/`，168 条，默认词法重排）：

| 方案 | 体积 | Hit@1 | R@5 | MRR | 单查询 ms |
|---|---|---|---|---|---|
| torch fp32 | 1.14 GB | 0.738 | 0.905 | 0.814 | 65.3 |
| GGUF Q8_0（llama.cpp） | 639 MB | 0.738 | 0.905 | 0.814 | 94 |
| **GGUF Q4_K_M（llama.cpp）** | **396 MB** | 0.738 | 0.911 | 0.820 | 72 |

**结论**：质量与 torch 完全一致（Hit@1 0.738），体积降到 1/2~1/3；单条查询略慢（Q8 94ms、Q4 72ms）。
> ⚠️ **建库编码并不快**：早先“比 torch 快 2.4–3.8× / 22.8ms 块”是用**重复短文本**测的、不可信。**真实块上是
> 0.2–1.0 秒/块（随块长）**，是索引时间的主要瓶颈；详见 [`真实业务测试集测试结果.md`](真实业务测试集测试结果.md)。
GGUF 可用官方 `Qwen/Qwen3-Embedding-0.6B-GGUF`（Q8_0）或社区 Q4_K_M。
> ⚠️ **需 Python 3.11/3.12**：`llama-cpp-python` 目前无 CPython 3.14 的 wheel（本节实验在 3.12 完成）。
> ⚠️ 默认 `N_BATCH=512` 会让长序列（>512 token）向量失真（实测 cos 0.34）——本项目已自动取 `N_BATCH=N_CTX`。

## 状态与里程碑

- **M1（已完成）**：MCP Server(SSE) + Qdrant + `EmbeddingProvider` 抽象 + BGE-M3 +
  Markdown/文本/代码基础解析 + 增量索引 + 混合检索 + 集合管理。
- **M2（已完成）**：tree-sitter 精准定义捕获（class/function/imports，Go 接收者关联）；
  PDF（pymupdf）/ Word（python-docx）/ HTML（bs4）解析与 `add_url` 网页抓取。
- **M3（已完成）**：过滤表达式、结果重排（lexical / cross-encoder）、跨库检索。
- **M4（已完成）**：文件监听自动增量（watchdog + 防抖 + 删除同步）、并发索引
  （解析并行 + embedding 串行批量）。
- **M5（已完成）**：结构化日志（text/json）、Qdrant payload 索引、查询向量 LRU 缓存、
  响应耗时指标、优雅关闭、客户端接入文档（`docs/clients.md`）。
- **M6（已完成）**：本地 Web 控制台（同进程：上传 / 集合管理 / 检索）；本地优先离线加载
  （`LOCAL_FILES_ONLY`）；BGE-M3 稀疏改用单模型一次产出 dense+sparse（本地快照，无需 ONNX）；
  抽取质量自检（`low_quality_files` + 本地 `OCR`）；一键启动脚本（`start.cmd` / `start.ps1` / `start-cpu.sh`）。
- **M7（已完成）**：本地 OCR 与 Office 扩展——`.pptx` 解析（python-pptx）、图片 OCR（RapidOCR：
  `.png/.jpg/.jpeg/.bmp/.tif/.tiff/.webp`）、扫描/无文本 PDF 页自动 OCR 回退；新增 `ContentType.IMAGE`。
- **M8（已完成）**：docx/pptx/pdf **嵌入图片 OCR**（按最小像素过滤图标噪声）；OCR 结果按图片 hash
  缓存（内存 LRU + `data/ocr_cache.db` 持久化），重复索引不重复识别。
- **M9（已完成）**：Office 全格式——Excel `.xlsx/.xls`（openpyxl/xlrd，**表头随块重复**、`ContentType.SPREADSHEET`）；
  旧版 `.doc/.ppt` 经 **LibreOffice** 转换后解析（可配 `soffice` 路径，未装则跳过并记录错误）。
- **M10（已完成）**：自研 **SQLite + numpy** 向量库替换内嵌 Qdrant，并成为默认后端：
  10 万块检索从约 519ms 降到约 9ms，写入快 40 倍以上，删除旧向量走索引；可选 FTS5 关键词召回 + RRF；
  附 Qdrant → SQLite 迁移脚本（不重算向量）。
- **M11（已完成）**：知识库自动保持同步——索引过的文件夹自动登记为同步源，启动时和每 10 分钟增量对账
  （补上关机期间的改动、重试失败文件、重建缺失向量），新增 `sync` / `sync_status` / `unsync` 工具。
- **M12（已完成）**：embedding 模型选型实测（bge-base-zh / bge-small-zh / bge-m3 / harrier / Qwen3-Embedding，
  168 条标注）；新增 **`llama-cpp`/GGUF provider**（`LlamaCppEmbeddingProvider`），默认改为
  **Qwen3-Embedding-0.6B GGUF Q4_K_M**（质量与 torch 一致、体积约 0.4GB）；真实业务集测量表明 **CPU 嵌入建库较慢**
  （真实块 0.2–1.0 s/块），详见 [`真实业务测试集测试结果.md`](真实业务测试集测试结果.md)。

## 参考的开源项目

- qdrant-mcp（GitHub）
- mcp-rag-server（kwanLeeFrmVi / Daniel-Barta）
- knowledge-mcp（olafgeibig/knowledge-mcp）
- knowledge-base-mcp-server（jeanibarz/knowledge-base-mcp-server）— 面向本地 Markdown 笔记的 MCP 检索服务
- github_repo_rag（GitHub Repo RAG MCP Server）— 基于 AST 代码解析 + 向量检索的代码库 MCP 工具
