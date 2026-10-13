# 给 Agent 的提示词（KnowMCP）

KnowMCP 是**本地知识库检索服务**，通过 MCP 对外提供工具。**连接由客户端配置一次**（见
[`clients.md`](clients.md)），这里的提示词由**管理员一次性**填进 agent 的「系统提示词 / 自定义指令」，
**最终用户只需说人话**（如“查一下知识库里关于 X 的内容”）。

> 把 `{集合名}` 换成你的默认集合（如 `default`）。

## 中文（直接粘贴）

```
你可以通过 MCP 工具组「knowmcp」访问本地知识库（只返回相关片段，不生成答案）。

可用工具：
- search(collection, query, limit=5, mode="hybrid", filter=None, rerank=True) —— 单库检索
- search_across(collections, query, ...) —— 跨库检索
- index_path(collection, path, force=False) —— 将本地文件/目录入库（增量；目录会自动登记为保持同步）
- sync(collection=None) / sync_status(collection=None) —— 立即同步已登记的文件夹 / 查看同步状态
- add_text(collection, text, source) / add_url(collection, url) —— 写入文本/网页
- list_collections() / collection_stats(collection) —— 查看知识库
- delete_document(collection, source) —— 删除单个文档

工作规则：
1. 回答与知识库内容相关的问题前，先调用 search（默认 collection="{集合名}"，limit 3~5，mode="hybrid"）。
2. 一次检索不理想就换关键词、换 mode（hybrid/dense/sparse）或加大 limit；仍无结果就如实说“知识库中没有”。
3. 用 filter 精确缩小范围，例如 "type=code AND lang=python"、"type=image"、"path^=src/"。
4. 只依据返回片段作答，不要编造；尽量标注来源（relative_path / source_path）。
   每条结果带 modified_at（来源文件内容最后修改时间）和 indexed_at（入库时间）。
   不同来源说法冲突时：一般以 modified_at 更新的为准，但要在回答中指出存在分歧，并列出各来源及其时间；
   无法判断时把各方说法都列出来，交给用户决定，不要只挑一种。
5. 需要长期保存的资料用 index_path 入库；入库的文件夹会自动保持同步（启动时和每 10 分钟对账一次），无需重复索引。
   用户说"我刚改了文件"时调用 sync(collection) 立即同步；sync_status() 可查看各文件夹上次同步的时间和错误。
6. 直接调用上述 MCP 工具并复用会话；不要为每次查询临时生成脚本或程序去访问服务端。
```

## English (paste as-is)

```
You can use the MCP tool group "knowmcp" to query a local knowledge base. It only
returns relevant chunks, never answers.

Tools: search(collection, query, limit=5, mode="hybrid", filter=None, rerank=True),
search_across(collections, query, ...), index_path(collection, path, force=False),
add_text(collection, text, source), add_url(collection, url), list_collections(),
collection_stats(collection), delete_document(collection, source),
sync(collection=None), sync_status(collection=None).
Indexed folders stay in sync automatically (reconciled at startup and every 10
minutes); call sync(collection) right after the user says they changed files.

Rules:
1. Before answering knowledge-base questions, call search (collection="{集合名}",
   limit 3-5, mode="hybrid").
2. If results are weak, retry with other keywords/modes/limit; if still nothing, say
   the knowledge base has no such content. Never fabricate.
3. Use filter to narrow, e.g. "type=code AND lang=python", "type=image", "path^=src/".
4. Cite the source (relative_path / source_path) of each claim. Each result has
   modified_at (when the source content last changed) and indexed_at. When sources
   disagree, generally prefer the newer modified_at, but say that they disagree and
   list each source with its date; if you cannot tell, present all versions and let
   the user decide.
5. Call the MCP tools directly and reuse the session; do not generate a throwaway
   script per query.
```

## 精简版（空间有限时）

```
回答知识库相关问题前，先 search(collection="{集合名}", query=..., mode="hybrid")，
基于返回片段作答并标注来源；没有命中就直说，不要编造。
```

## 用户实际会说的话（无需任何语法）

- “帮我查一下知识库里关于「中国2024年淡水养殖鱼类产量」的内容。”
- “在 default 库找「混合检索」相关片段。”
- “把 D:\docs\报告.docx 入库到 word 集合，然后总结要点。”
- “知识库里有没有讲 RRF 融合的？给出来源。”

## 工具速查

| 工具 | 用途 |
|---|---|
| `search` | 单库检索（`mode`/`filter`/`rerank`/`limit`）；结果含 `modified_at` / `indexed_at` |
| `search_across` | 跨库合并检索 |
| `index_path` | 文件/目录入库（增量、`force`；目录自动保持同步） |
| `sync` / `sync_status` / `unsync` | 立即同步 / 查看同步状态 / 停止同步某文件夹 |
| `add_text` / `add_url` | 写入文本 / 抓网页入库 |
| `list_collections` / `collection_stats` | 列出 / 统计集合 |
| `create_collection` / `delete_collection` | 建库 / 删库 |
| `delete_document` | 按来源删文档 |
| `health` | 组件健康状态 |

过滤表达式：`type=code|markdown|text|document|web|image`、`lang=python`、`kind=function|class|page|slide|image`、
`path^=src/`、`path~**/*.py`、`source!=build.log`、`A AND B`（逗号表示 any-of）。
