# CPU 性能与资源调优

当前默认为 `BAAI/bge-small-zh-v1.5`（sentence-transformers / torch，512 维），SQLite + numpy，词法重排。面向本地 Agent，调优同时关注建库时间、证据完整性、查询延迟和电脑前台响应。

## 已记录的真实语料基线

408-main：182 文件、312.4MB、132 条标注；OCR 关闭，2301 块；Intel Core Ultra 9 290HX Plus、32GB 内存。以下是已有报告实测，本次审阅未重新运行模型选型实验。

| 模型 | Hit@1 | R@5 | R@10 | MRR | 平均查询 ms/q | 建库 |
|---|---|---|---|---|---|---|
| bge-small-zh-v1.5（当前默认） | 0.811 | 0.962 | 0.962 | 0.875 | 7.7 | 45 s |
| bge-base-zh-v1.5 | 0.795 | 0.955 | 0.977 | 0.872 | 19.6 | 186 s |
| Qwen3-0.6B Q4 GGUF（质量档） | 0.917 | 0.985 | 0.985 | 0.946 | 72.4 | 1378 s |

Qwen3 首条命中率高 10.6 个百分点，建库约慢 30.6 倍。base 的 R@10 略高，不能称为所有指标都被 small 支配。不要将这些数字外推为所有资料和 CPU 的性能。

历史 Qwen3 + OCR 实验是 2473 块、2284 秒、进程树峰值 RSS 约 5GB，与上述实验条件不同，不是 small 内存基线。见 [真实业务测试报告](真实业务测试集测试结果.md)。

## 参数按后端设置

```env
# small / sentence-transformers 用 NUM_THREADS；llama.cpp 用 N_THREADS
KNOWMCP_EMBEDDING__NUM_THREADS=4
KNOWMCP_INDEXING__MAX_WORKERS=2
KNOWMCP_INDEXING__LOW_PRIORITY=true
KNOWMCP_OCR__NUM_THREADS=2
KNOWMCP_EMBEDDING__PRELOAD=true
```

这是待测起点，不是通用最佳值。NUM_THREADS=0 使用运行时默认。多个解析进程各自可能启动 OCR 线程；低优先级让前台在资源竞争时优先，不是固定 CPU 使用率上限。

查询优先调度已实现：`PRIORITY_SCHEDULING=true`，索引通过 `INDEX_SUB_BATCH`（默认 8）让出执行机会；不能抢占正在执行的子批。先测建库期间查询 p50/p95 和吞吐，再调小子批。

预热后台加载模型及 SQLite 矩阵，不保证服务启动响应时已完成。检查组件字段 `health.embedding.loaded`；顶层 `status=ok` 目前主要反映存储健康。

## 内容长度与 OCR

默认分块大小 1000 字符、重叠 166 字符。字符数不是 token 数。BGE 遵循模型自身长度上限，超长嵌入输入可能被截断，存储仍保留完整原文。`read_context` 能补充原文，但不能修复未编码内容的召回能力；改分块前先统计截断比例并测试块尾问题。

```env
# 文字层资料：保留扫描页与图片文件识别，关闭嵌入图片识别
KNOWMCP_OCR__ENABLED=true
KNOWMCP_OCR__EMBEDDED_IMAGES=false
```

关闭 OCR 后扫描页和图片可能没有可检索文字。`.env.example` 开启 OCR，`.env.mentor` 关闭 OCR；45 秒基线不能作为 OCR 开启后的承诺。关闭嵌入图识别的收益应结合遗漏检查，不保证固定加速倍数。

small 不支持 sparse；默认 `STORE__KEYWORD_SEARCH=false` 时 hybrid 实际走 dense。开启 SQLite FTS5 后可融合关键词，是否与词法重排叠加要用标注集验证。

## 基准与缓存口径

```powershell
python scripts/bench_index_folder.py "408-main" --collection test408 --no-ocr --threads 4 --data-dir "data/bench-cold-01"
python scripts/eval_retrieval.py --corpus "408-main" --queries scripts/eval_queries_408.json --rebuild --out data/eval/report_408.json
```

运行前确认模型、文件大小上限和 OCR 配置。第二条的 OCR 开关来自配置；复现关闭条件需设置 `KNOWMCP_OCR__ENABLED=false`。

基准脚本覆盖 worker、推理线程、OCR 开关、同步和低优先级参数；其 LOW_PRIORITY=false，不用于验证前台体验。默认临时目录会复用，冷建库应每次使用新目录；force 重索引不清空嵌入/OCR 缓存。文件大小和块数上限可能跳过或截断文件，必须检查错误与跳过数。

`IndexStats.phase_seconds` 由管线直接计时：scan 包括初始化、扫描、候选筛选；parse_chunk 包括解析/OCR和分块；embed_store 包括嵌入、写向量、旧版本清理和清单记录。总时间还含删除对账等工作。progress 仅描述进度，不能推导阶段耗时；旧测试报告计时口径与当前脚本不同。

记录有效配置、缓存条件、错误数、进程树峰值 RSS、查询 p95 并重复测试。脚本输出系统 CPU，不能证明所有占用来自 KnowMCP。

## 存储与后续工作

历史 SQLite 单项基准：2 万块约 1.8ms、10 万块约 8.6ms，不含模型编码及完整 MCP 开销。原始 float32 向量容量为块数 × 维度 × 4 字节：small 约 2KB/块、Qwen3 约 4KB/块；另有预留矩阵、文本和运行时开销。是否切远程 Qdrant 根据实际容量和共享需求判断。

优先检查截断与扫描件覆盖，再测建库期间查询、关键词融合与重排；更大规模再评估分批流水线。量化和新运行时的收益须实测。见 [路线图](docs/performance-roadmap.md) 和 [审阅记录](docs/code-review-2026-10-14.md)。
