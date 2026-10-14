# KnowMCP 需求分析（v0.2）

> 状态：已与需求方确认关键决策，作为 `design.md` 与实现基线。

## 1. 项目定位

KnowMCP 是一套 **本地优先（local-first）** 的知识库检索服务，统一以 **MCP Server**
形式对外，供多个 agent（Claude Desktop / Cursor / opencode / 自研 agent 等）复用。

核心链路：

```
多源异构内容 → 分类解析 → 分块 → 向量化 → 统一索引 → 混合检索(SSE/MCP)
```

系统本身 **只做检索、返回片段**，不负责生成答案。

## 2. 用户与场景

- 使用者：本地开发 / 研究者，可能同时挂载多个 agent 客户端。
- 典型链路：文件写入 → 增量索引 → agent 调 `search` → 获得带来源元数据的片段 → agent 自行组织答案。
- 场景：查代码实现（Python/Go/C++）、查中英文 Markdown 笔记与文档、按项目隔离知识集合。

## 3. 已确认的关键决策

| 维度 | 决策 |
|---|---|
| 内容类型 | 四类全支持：Markdown/文本、代码仓库、PDF/Word 等文档、网页/其他；**分类处理** |
| 实现方式 | **自研**，参考现有开源项目 |
| 技术栈 | **Python 3.11+** |
| 向量库 | **自研 SQLite + numpy**（默认，单文件、零外部依赖）；可选 **Qdrant**（内嵌 / 内存 / 远程服务） |
| Embedding | **BGE-M3**（MVP），架构层抽象解耦，可切 Qwen3-Embedding / Qwen2.5-Coder-Embedding |
| 抽象要求 | 引入 `EmbeddingProvider` 抽象类，换模型只改配置，不破坏主流程 |
| 语言支持 | 中英文 Markdown / Code 检索优先 |
| 代码解析 | **tree-sitter** 统一解析，优先 Python、Go、C++，精准捕获 Class/Function，保留上下文 |
| 能力范围 | 纯检索、混合检索（语义+关键词）、增量索引/文件监听、多知识库/集合隔离 |
| 传输方式 | **SSE**（HTTP Server-Sent Events） |
| 算力 | CPU 本地（无需 GPU） |
| 交付物 | 详细设计文档 + M1 可执行骨架 |

## 4. 功能需求

### FR1 多源分类处理（Ingestion Pipeline）

按内容类型路由到不同 Parser，均为可插拔接口，新增类型只需实现 `Parser` 并注册。

| 类型 | 解析方式 | 分块策略 | 里程碑 |
|---|---|---|---|
| Markdown/纯文本 | front-matter 剥离 + 标题层级解析 | 按标题层级 + 长度/重叠 | M1 |
| 代码 | tree-sitter AST（Python/Go/C++） | 按 Class/Function 等定义节点，保留上下文头 | M1（骨架）/ M2（完善） |
| PDF/Word | 文档解析（可选 OCR） | 按页/段落 + 重叠窗口 | M2 |
| 网页/其他 | 正文抽取 | 按段落 | M2 |

### FR2 索引与存储

- 本地 embedding（CPU 推理）生成稠密向量。
- 向量库持久化向量 + payload 元数据（来源、路径、类型、位置、hash、时间戳）；默认 SQLite（`data/vectors.db`），可切 Qdrant。
- 可选稀疏向量用于混合检索（BGE-M3 原生支持 sparse）。
- 集合（collection）= 知识库，天然隔离。

### FR3 检索（MCP Tools）

- 语义检索（dense）与关键词检索（sparse 向量，或无 sparse 时可选 SQLite FTS5）融合，采用 RRF。
- 支持按集合、内容类型、路径前缀过滤。
- 返回 **片段 + 元数据 + 相似度分数**，不返回生成答案。

### FR4 增量索引 / 文件监听

- 基于文件内容 hash 判断变更，仅重索引变化文件。
- 文件删除同步清理向量。
- 支持手动全量重建（`force`）。
- 文件监听（watchdog）自动触发增量更新，防抖合并，删除同步清理（M4 已实现）。

### FR5 多知识库 / 集合隔离

- 一个知识库 = 一个 Qdrant collection。
- 支持创建 / 列出 / 删除 / 统计；工具可指定目标知识库。
- 预留跨库检索能力。

### FR6 MCP 接口

- 以 **MCP**（HTTP+SSE / Streamable HTTP）与 REST 对外暴露，默认仅本机监听 `127.0.0.1:8001`。
- 工具集：`list_collections`、`create_collection`、`delete_collection`、
  `index_path`、`add_text`、`add_url`、`search`、`search_across`、`collection_stats`、`delete_document`、`health`。

## 5. 非功能需求

- **离线**：模型、解析及 OCR 资源准备好后，embedding、OCR 与 SQLite 全本地运行；本服务不生成答案。安装依赖、下载模型和 add_url 抓取网页属于联网步骤。
- **性能**：CPU 批处理 embedding；中小规模检索可用（约百毫秒级）。
- **可靠**：索引任务幂等、可重入；失败可重试；不丢数据。
- **可观测**：结构化日志 + 索引状态统计（文件数、chunk 数、耗时）。
- **可扩展**：`Parser` / `EmbeddingProvider` / `VectorStore` 全部接口化，便于替换。
- **跨平台**：Windows / Linux / macOS 本地运行（纯 Python 环境）。

## 6. 参考项目借鉴点

| 项目 | 借鉴点 |
|---|---|
| qdrant-mcp | Qdrant 接入、MCP 工具封装范式 |
| mcp-rag-server (kwanLeeFrmVi / Daniel-Barta) | 通用 RAG 管线与 chunk 策略 |
| knowledge-mcp (olafgeibig) | 知识库组织与元数据设计 |
| knowledge-base-mcp-server (jeanibarz) | 面向本地 Markdown 的轻量检索结构 |
| github_repo_rag | AST 代码分块 + 代码检索方案 |

## 7. 里程碑

| 里程碑 | 内容 |
|---|---|
| **M1（已完成）** | MCP Server(SSE) + Qdrant + `EmbeddingProvider` 抽象 + BGE-M3 + Markdown/文本/代码基础解析 + 增量索引 + 混合检索 + 集合管理 |
| **M2（已完成）** | 完善 tree-sitter（Python/Go/C++ 精准定义捕获）；接入 PDF/Word（pymupdf / python-docx）与网页（bs4 + `add_url`） |
| **M3（已完成）** | 检索质量增强：过滤表达式、结果重排、跨库检索 |
| **M4（已完成）** | 文件监听自动增量（watchdog + 防抖 + 删除同步）、并发索引（解析并行 + embedding 串行批量） |
| **M5（已完成）** | 性能/日志打磨（结构化日志、payload 索引、查询缓存、耗时指标、优雅关闭）+ 客户端接入文档 |
| **M6（已完成）** | 本地 Web 控制台（同进程上传/集合/检索）、本地优先离线加载（`LOCAL_FILES_ONLY`）、BGE-M3 稀疏单模型一次产出 dense+sparse、抽取质量自检（`low_quality_files`）、一键启动脚本 |
| **M7（已完成）** | 本地 OCR 与 Office 扩展：`.pptx` 解析、图片 OCR（RapidOCR）、无文本 PDF 页 OCR 回退、`ContentType.IMAGE` |
| **M8（已完成）** | docx/pptx/pdf 嵌入图片 OCR + OCR 结果缓存（内存 LRU + `data/ocr_cache.db` 持久化） |
| **M9（已完成）** | Office 全格式：Excel `.xlsx/.xls`（表头随块重复、`ContentType.SPREADSHEET`）、旧版 `.doc/.ppt`（LibreOffice 转换） |
| **M10（已完成）** | 自研 SQLite + numpy 向量库替换内嵌 Qdrant 成为默认后端（10 万块检索约 9ms）、可选 FTS5 关键词召回 + RRF、Qdrant → SQLite 迁移脚本 |
