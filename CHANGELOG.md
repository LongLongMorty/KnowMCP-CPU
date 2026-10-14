# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Added
- `llama-cpp` embedding provider（`LlamaCppEmbeddingProvider`）：直接加载 `.gguf`（Qwen3-Embedding 等），
  支持 `MODEL_PATH`/`N_THREADS`/`N_CTX`/`N_BATCH`；`query_prompt_name=auto` 自动为 Qwen3 套查询指令。
- `scripts/fetch_model.py`（从镜像下载默认 GGUF）、`scripts/seed_demo.py`（索引内置 `sample/`）。
- 分发包打包脚本 `package.ps1`（源码 + 内置 GGUF + 示例语料，可 `-Zip`/`-Wheels`）；`start.ps1` 支持离线 `wheels/` 与首次自动 seed。
- 内置示例语料 `sample/`；`LICENSE`、`CHANGELOG`、CI（ruff + pytest）。
- 模型选型实测（168 条标注）：`bge-base-zh` / `bge-small-zh` / `bge-m3` / `harrier` / `Qwen3-Embedding`（torch 与 GGUF）。

### Changed
- **默认 embedding 改为 `Qwen3-Embedding-0.6B` GGUF Q4_K_M（llama.cpp）**：质量接近最高档、体积约 0.4GB、无需 torch。
  （注：早先“建库编码快 2.4–3.8×”系重复短文本测值、不可信；真实块约 0.2–1.0 s/块，见真实业务测试集测试结果。）
- 代码默认配置对齐发运默认（`config.EmbeddingSettings`），裸跑不再默认尝试 BGE-M3/FlagEmbedding。
- 文档全面更新：readme / MENTOR_DEMO / PERFORMANCE / design 与 `.env.example` 以新默认为准。

### Fixed
- llama.cpp 长序列向量失真：强制 `n_batch=n_ubatch=n_ctx`（默认 512 会让 >512 token 的块 cos 掉到 0.34）。
- `.env.example` 中残留的 `DIMENSION=768`/`QUERY_PROMPT` 会覆盖默认（已清理）。
- `package.ps1` 中局部 `$zip` 与 `[switch]$Zip` 变量名冲突（PowerShell 大小写不敏感）。

### Removed
- 放弃的 ONNX 量化实验产物、根目录误入库的示例 PDF、旧实验目录（`data/eval_chunk_opt` 等）。

## [0.1.0] - 2026-10

### Added
- MCP Server（SSE + Streamable HTTP + REST，同端口；Web 控制台）。
- 多源解析（Markdown/文本/代码/PDF/Word/PPT/Excel/HTML/图片 OCR）、分块、增量索引与去重。
- 内嵌 SQLite + numpy 向量库（默认）/ 远程 Qdrant 可选；混合检索 + 词法重排 + 过滤表达式。
- 后台任务队列（`index_path` 异步 + `task_status` + 进度）、响应字符预算、Host/Auth 守卫。
- 知识库自动保持同步（同步源登记 + 启动/定时对账 + 自愈）、Windows/macOS 一键启动脚本。
