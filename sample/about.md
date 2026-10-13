# KnowMCP 本地知识库

KnowMCP 是一个**本地优先**的多源知识库检索服务，通过 MCP（Model Context Protocol）
对外提供检索片段，供 Claude Code、Codex、opencode 等 agent 使用。

## 特性

- 纯 CPU 运行，无需 GPU：默认 embedding 是 Qwen3-Embedding-0.6B（GGUF Q4_K_M，经 llama.cpp）。
- 内嵌向量库：SQLite + numpy 精确检索，10 万块约 9ms，无需额外服务。
- 混合检索：稠密语义 + 词法重排；结果按内容去重并带 `modified_at` 时间戳。
- 多格式解析：Markdown、代码、PDF、Word、Excel、PPT、HTML、图片 OCR。

## 索引与检索

用 MCP 工具 `index_path(collection, path)` 建立索引，再用 `search(collection, query)`
检索。索引过的文件夹会被登记为同步源，启动时与每 10 分钟增量对账。
