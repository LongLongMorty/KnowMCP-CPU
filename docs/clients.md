# 客户端接入指南

KnowMCP 对外提供 MCP，任何支持 MCP 的客户端都可接入。同一端口同时支持两种传输：

- **HTTP+SSE**：`http://localhost:8001/sse`（`GET` 建流 + `POST /messages/`）
- **Streamable HTTP**：`http://localhost:8001/mcp`（MCP 新版 HTTP 传输，适合只支持它的客户端）
- **REST（HTTP 兜底）**：`http://localhost:8001/api/*`（默认与 MCP 同端口，`KNOWMCP_UI__API_ON_MCP`；
  给完全不支持 MCP、但能发 HTTP 的 agent/工具用，例如 `GET /api/search?collection=default&q=...&mode=hybrid`）
- 认证：默认仅本机、不鉴权；绑定非回环地址时必须设 `KNOWMCP_SERVER__TOKEN`，否则服务拒绝启动。
  设了 token 后，所有请求需带 `Authorization: Bearer <token>`（见 §2.3）。
- 端口由 `KNOWMCP_SERVER__PORT` 决定（默认 CPU 本地版为 `8001`）。

> 给出 agent 的“系统提示词”见 [`agent-prompt.md`](agent-prompt.md)（管理员配置一次，用户只说人话）。

## 本地 Agent 调用协议

先启动 KnowMCP，再让客户端连接 `/mcp` 或 `/sse`。服务增加工具后重新连接客户端，刷新工具列表。默认 bge-small 模型必须存在于本地缓存；首次安装/下载与后续离线运行是两个步骤。

典型流程：`list_collections` → `collection_stats` → `search` → 按需 `read_context` → 基于证据回答。搜索结果 `citation` 包含片段 ID、来源位置和时间；`read_context` 参数为集合、结果 id、前后块数（各 0–5）与字符预算（1–12000）。检查 `truncated`，ID 失效时重新搜索。

授权导入后，`index_path` 通常返回 `task_id`。调用 `task_status` 并遵循 `poll_after_seconds`，`done` 后检查 `outcome` 和 `summary.errors`。部分成功不能当作全文已入库；`interrupted` 表示重启中断，不自动续跑，按需增量重试。`not_found` 可能是历史淘汰，不能当作导入成功。

`citation` 同样出现在 REST 搜索结果中；`read_context` 也可通过 REST GET /api/context 调用；失败文件可通过 MCP retry_failed 或 REST POST /api/tasks/{task_id}/retry 重试。检索分数不是答案置信度，顶层健康状态也不保证模型加载成功，应检查组件状态。

> 附带的**本地 Web 控制台**（浏览器上传资料、管理集合、检索测试）默认与 MCP **同端口**：
> `http://127.0.0.1:8001/`（`KNOWMCP_UI__API_ON_MCP=true`）。如需独立端口（8002），设 `KNOWMCP_UI__ENABLED=true`。

命令行快速调用（可复用，无需每次生成脚本）：

```bash
python scripts/mcp_call.py --list
python scripts/mcp_call.py health
python scripts/mcp_call.py search '{"collection":"default","query":"混合检索","limit":3}'
# Streamable HTTP：
python scripts/mcp_call.py health --transport http --url http://127.0.0.1:8001/mcp
```

## 1. 启动服务

```bash
python -m knowmcp.server      # 启动 MCP Server(SSE)
```

验证端点是否可用：

```bash
curl -N http://localhost:8001/sse
# 立即返回: event: endpoint / data: /messages/?session_id=...
```

或运行仓库自带冒烟客户端（会实际调用工具）：

```bash
python scripts/smoke_client.py http://localhost:8001/sse
```

## 2. 客户端配置

> 不同客户端对 SSE 的支持程度不同。**原生支持**的直接填 `url`；
> **仅支持 stdio** 的用 `mcp-remote` 桥接。

### 2.1 原生支持 SSE 的客户端（Cursor / opencode / 通用）

**Cursor**（`.cursor/mcp.json` 或全局 `mcp.json`）：

```json
{
  "mcpServers": {
    "knowmcp": {
      "url": "http://localhost:8001/sse"
    }
  }
}
```

**opencode**（`opencode.json`）：

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "knowmcp": {
      "type": "remote",
      "url": "http://localhost:8001/sse",
      "enabled": true
    }
  }
}
```

**通用 MCP 客户端**：选择 "SSE" 传输并填写 `http://localhost:8001/sse`。

**Streamable HTTP 客户端**：选择 "Streamable HTTP"（或 "HTTP"）传输并填写
`http://localhost:8001/mcp`（与 SSE 同端口）。

### 2.2 仅支持 stdio 的客户端（Claude Desktop 等）

用 [`mcp-remote`](https://www.npmjs.com/package/mcp-remote) 把 SSE 桥接为 stdio：

```json
{
  "mcpServers": {
    "knowmcp": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:8001/sse"]
    }
  }
}
```

> 若服务监听在其他主机或端口，请将地址替换为实际地址。

### 2.3 设置了访问令牌（`KNOWMCP_SERVER__TOKEN`）

默认只监听 `127.0.0.1`、无需令牌。若要通过局域网/远程访问，必须设 `HOST` 与 `TOKEN`，
此时**每个请求都要带** `Authorization: Bearer <token>`：

```jsonc
// Cursor / 通用（原生 SSE/HTTP 客户端都支持 headers）
{
  "mcpServers": {
    "knowmcp": { "url": "http://<host>:8001/mcp",
                 "headers": { "Authorization": "Bearer <token>" } }
  }
}
```

```jsonc
// opencode
{ "mcp": { "knowmcp": { "type": "remote", "url": "http://<host>:8001/mcp",
                        "headers": { "Authorization": "Bearer <token>" }, "enabled": true } } }
```

```bash
# 仅 stdio 的客户端用 mcp-remote 桥接时加 --header
npx -y mcp-remote http://<host>:8001/sse --header "Authorization: Bearer <token>"
# REST / curl
curl -H "Authorization: Bearer <token>" "http://<host>:8001/api/search?collection=default&q=关键词"
```

> 未带 token / token 错误返回 `401`；Host/Origin 不在白名单返回 `403`。

## 3. 典型工作流

```
# 1) 索引一个项目目录
index_path(collection="myproject", path="D:/code/myproject")

# 2) 检索
search(collection="myproject", query="向量检索是如何实现的", limit=5)
search(collection="myproject", query="class QdrantVectorStore", filter="type=code AND lang=python")

# 3) 跨库检索
search_across(collections=["myproject","notes"], query="混合检索 RRF", limit=5)

# 4) 网页入库
add_url(collection="notes", url="https://example.com/article")

# 5) 维护
collection_stats(collection="myproject")
delete_document(collection="myproject", source="D:/code/myproject/old.py")
```

`search` 返回：

```json
{
  "collection": "myproject",
  "query": "...",
  "mode": "hybrid",
  "count": 3,
  "elapsed_ms": 42.7,
  "truncated": false,
  "results": [
    {
      "id": "...",
      "score": 0.83,
      "text": "...chunk...",
      "source_path": "D:/code/myproject/src/x.py",
      "relative_path": "src/x.py",
      "content_type": "code",
      "chunk_index": 2,
      "metadata": {"lang": "python", "kind": "function", "symbol": "X.run"},
      "matched_by": "hybrid",
      "rerank_score": 0.91,
      "truncated": false
    }
  ]
}
```

> **返回预算**：`limit` 会被 `KNOWMCP_RETRIEVAL__MAX_LIMIT`（默认 20）截断；单次响应文本总量受
> `KNOWMCP_RETRIEVAL__MAX_RESPONSE_CHARS`（默认 12000 字符）约束——超出的结果被丢弃，跨界的那条
> 会被截断并把 `truncated` 置为 `true`（顶层与片段级都有）。要拿完整片段可减小 `limit`/缩小查询范围。

## 4. 过滤表达式速查

| 表达式 | 含义 |
|---|---|
| `type=code` | 仅代码（`markdown`/`text`/`code`/`document`/`web`/`image`/`spreadsheet`） |
| `type=markdown,code` | 多类型（any-of） |
| `lang=python` | 代码语言（元数据） |
| `kind=function` | 代码块类型（`function`/`class`/`file_context`） |
| `path^=src/` | 相对路径前缀 |
| `path~**/*.py` | 相对路径 glob |
| `source!=build.log` | 排除来源 |
| `heading="Getting Started"` | 元数据精确匹配 |
| `A AND B` | 组合（当前仅支持 AND） |

## 5. 保持更新（自动同步 + 文件监听）

**默认就会自动同步，不用额外配置。** 用 `index_path` 或 Web 控制台索引过的文件夹会登记为同步源，之后：

- 服务启动时对账一次：补上关机期间的新增、修改、删除；
- 之后每 10 分钟对账一次（`KNOWMCP_SYNC__INTERVAL_MINUTES`），顺带重试之前失败的文件（如当时被 Word 占用）；
- 向量缺失的文件（迁移、崩溃、手动删除导致）会被自动重新索引；
- 文件夹暂时找不到时只标记为 `missing`，不会删除已索引的内容。

对账是增量的：没变的文件只比较大小和修改时间，1000 个文件约 0.16 秒。相关工具：

```
sync(collection="myproject")          # 立即同步（后台执行，返回 task_id）
sync_status()                         # 各文件夹上次同步时间、状态（ok / partial / error / missing）和错误
unsync(collection="myproject")        # 停止同步（已索引的内容保留）
index_path(..., keep_synced=false)    # 一次性导入，不登记
```

**想让改动在几秒内生效**，再开启文件监听（这里配置的目录也会自动登记为同步源）：

```env
KNOWMCP_WATCH__ENABLED=true
KNOWMCP_WATCH__TARGETS=[{"path":"D:/code/myproject","collection":"myproject"}]
```

写入/修改文件后会自动重索引，删除文件会同步清理向量。

## 6. 常见问题

| 现象 | 排查 |
|---|---|
| 连接被拒绝 | 确认服务已启动、端口 `8001` 未被占用；`health` 工具应返回 `status: ok` |
| 返回 `401 Unauthorized` | 服务设了 `KNOWMCP_SERVER__TOKEN`，客户端未带 `Authorization: Bearer <token>`（见 §2.3） |
| 返回 `403 forbidden: host not allowed` | 绑定 0.0.0.0 但该 IP/主机名不在 `KNOWMCP_SERVER__ALLOWED_HOSTS` |
| `index_path` 结果里某文件报 `parse timed out` | 该文件解析超时被跳过（其余照常索引）；可调大 `KNOWMCP_INDEXING__PARSE_TIMEOUT` / `__PARSE_TIMEOUT_PER_MB` |
| 网页界面改了却看不到变化 | 浏览器缓存旧页面，按 **Ctrl+F5** 强制刷新；并确认只有一个服务实例在跑（重复实例会抢不锁） |
| 首次检索很慢 | BGE-M3 首次加载/下载模型；可预先下载模型或挂载模型缓存 |
| 无外网时首次调用卡住数分钟 | 默认 `LOCAL_FILES_ONLY=true` 已禁止联网；若曾设为 `false` 且无网络，改回 `true` 或先预下载模型 |
| 分块文本看着像乱码 | 先区分真假：`index_path` 返回的 `low_quality_files` 含该文件才是真·抽取损坏（可确认 `KNOWMCP_OCR__ENABLED=true` 对无文本页走 OCR）；否则多为终端/客户端非 UTF-8 显示问题 |
| `health` 中 `supports_sparse=false` | 本地无模型快照或未装 FlagEmbedding，混合检索退化为 dense；预下载模型，或设 `KNOWMCP_EMBEDDING__SPARSE=false` 走纯 dense |
| `health` 返回 `degraded` | 向量库不可用：默认 SQLite 后端检查 `KNOWMCP_STORE__PATH`（默认 `data/vectors.db`）是否可写；`STORE__BACKEND=qdrant` 时检查 `KNOWMCP_QDRANT__PATH` / `LOCATION` / `URL` |
| 升级后检索全空、重新索引也全部"跳过" | 旧数据还在内嵌 Qdrant（`qdrant_data`）里，而 manifest 记着"已索引"。停服务后运行 `python scripts/migrate_qdrant_to_sqlite.py`（不重算向量），或对集合 `force=true` 重新索引 |
| Windows 路径 | JSON/表达式中用正斜杠 `/` 或转义反斜杠 `\\` |
| 不想下载模型 | 保持 `KNOWMCP_EMBEDDING__DEVICE=cpu`；或先用 `provider=hashing` 验证链路 |
| 过滤较慢 | 默认 SQLite 后端在 10 万块时：路径过滤约 11ms，内容类型过滤约 61ms。仍嫌慢或规模超过 50 万块，改用远程 Qdrant（`STORE__BACKEND=qdrant` + `QDRANT__URL`） |
| 想换模型 | 改 `KNOWMCP_EMBEDDING__PROVIDER/MODEL_NAME`；详见 `docs/design.md` |

## 7. 工具清单

| Tool | 用途 |
|---|---|
| `search` | 单库检索（`mode`/`filter`/`rerank`） |
| `search_across` | 跨库检索合并 |
| `index_path` | 索引文件/目录（增量、`force`）；**异步返回 `task_id`**；目录默认登记为同步源（`keep_synced=false` 不登记） |
| `task_status` | 查异步索引任务状态/结果 |
| `sync` | 立即同步已登记的文件夹（后台，返回 `task_id`） |
| `sync_status` | 同步源列表及各自上次同步时间、状态、错误 |
| `unsync` | 停止同步某个集合 / 文件夹（内容保留） |
| `add_text` | 写入一段文本；≥ `KNOWMCP_SERVER__ADD_TEXT_ASYNC_CHARS`（默认 50000 字）转后台返回 `task_id` |
| `add_url` | 抓取网页并索引；默认后台返回 `task_id`（`MCP_INDEX_ASYNC=false` 时同步） |
| `list_collections` | 列出所有集合，返回 `{count, collections[]}` |
| `collection_stats` | 单集合文件/分块/向量统计 |
| `create_collection` / `delete_collection` | 建/删库 |
| `delete_document` | 按来源删文档 |
| `health` | 健康状态（含版本、模型、重排、监听、同步：源数量与失败的源） |

## 8. 配置速查表

| 客户端 | 配置文件 / 位置 | 写法 |
|---|---|---|
| Claude Desktop | `claude_desktop_config.json` | `mcpServers` + `command: npx, args: ["-y","mcp-remote","http://localhost:8001/sse"]`（仅 stdio 需桥接） |
| Cursor | `.cursor/mcp.json` 或全局 `mcp.json` | `{"mcpServers":{"knowmcp":{"url":"http://localhost:8001/sse"}}}` |
| Cline / Windsurf / Continue | 各自的 `mcpServers` 配置 | 同上（`url` 填 SSE 端点） |
| Claude Code | `claude mcp add --transport sse knowmcp http://localhost:8001/sse` | CLI 注册 |
| opencode | 项目 `opencode.json` 或全局 `~/.config/opencode/opencode.json` | `{"mcp":{"knowmcp":{"type":"remote","url":"http://localhost:8001/mcp","enabled":true}}}`（remote 走 Streamable HTTP；**本仓库已内置**该文件） |
| 支持 Streamable HTTP 的 | 任意 | `url` 换成 `http://localhost:8001/mcp`、传输选 “Streamable HTTP / HTTP” |
| 仅 stdio 的（万能） | 任意 | `command: npx`，`args: ["-y","mcp-remote", "<sse/mcp url>"]` |
| 完全不支持 MCP 的 | 任意 HTTP 工具 | 直接调 REST：`GET http://localhost:8001/api/search?collection=default&q=关键词` |

> 跨机访问：设 `KNOWMCP_SERVER__HOST=0.0.0.0`、**必须设 `KNOWMCP_SERVER__TOKEN`**（否则拒绝启动），
> 放行 8001（MCP+REST+控制台）；仅当另设 `UI__ENABLED=true` 时才再加 8002。把该局域网 IP/主机名加入
> `KNOWMCP_SERVER__ALLOWED_HOSTS`（否则会被 Host 校验返回 403），并在客户端加 `Authorization` 头（见 §2.3）。
> 注册后**重启客户端**；之后 agent 会把 knowmcp 的工具当原生工具用，**不会再生成临时脚本**。
