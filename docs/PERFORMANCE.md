# CPU 性能与资源调优

当前默认为 `BAAI/bge-small-zh-v1.5`（sentence-transformers / torch，512 维），SQLite + numpy，词法重排。面向本地 Agent，调优同时关注建库时间、证据完整性、查询延迟和电脑前台响应。

## 已记录的真实语料基线

当前默认为 **480/166 字符 + dense sentence-transformers tokenizer 检查**。2026-10-16 全量重建采用 8 推理线程、4 解析进程，OCR 开启且缓存预置、嵌入缓存为空，模型加载另计：182 文件、3499 块、零错误及超限块；建库 126.6 秒，三轮查询均值 16.6ms，Hit@1 0.826、R@5/R@10 0.992、MRR 0.897（确定性并列排序下的规范值；旧记录 0.833/0.901 依赖矩阵行序，见下文"排序确定性"）。检查累计 0.95 秒（建库时间的 0.75%）；原超限块的固定尾部问题 Hit@10 从 0.830 升至 0.909。详见 [完整报告](token-guard-benchmark-2026-10-16.md)。

以下三模型表保留历史 **1000 字符 / OCR 关闭**口径；本轮没有重新比较其他模型，不能把其中 45 秒或 7.7ms 当作新默认性能。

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

默认分块大小 480 字符、重叠 166 字符。dense sentence-transformers 在主服务进程复用已加载模型的 tokenizer，按实际输入（含归一化、默认文档 prompt、特殊 token）检查长度，仅对超限块二次切分，保留原文和元数据。此保护不覆盖 FlagEmbedding sparse 和 llama.cpp 后端。

升级不会覆盖现有 `.env`；请同步修改 CHUNK_SIZE/CHUNK_OVERLAP，并以 `force=true` 重建索引。普通增量索引仍会跳过内容未变化的文件。上面的性能表属于历史 1000 字符配置，不代表新默认的性能。

用户此前对照（同一套 132 问、408-main、bge-small、hybrid + rerank=True）：1000 与 480 字符的 Hit@1 为 0.841/0.833，R@5 和 R@10 均为 0.992，MRR 为 0.903/0.901（**确定性并列排序后，480 的规范值为 Hit@1 0.826、MRR 0.897**）；480 字符实测无超限块，块数从 2463 增至 3499，查询 7.5/7.4 ms。2026-10-16 全量重建确认旧 480 配置使用 166 字符重叠；80 字符重叠的 R@5 降为 0.962，因此默认恢复为 166。新一轮 480/166 + tokenizer 检查的 Hit@1 为 0.826、R@5/R@10 为 0.992、MRR 为 0.897；具体缓存、线程、性能及配对块尾结果见 [本轮完整报告](token-guard-benchmark-2026-10-16.md)。

**排序确定性（2026-10-16 后续修正）**：SQLite 检索原先在分数并列时按物理行序取舍，同一数据以不同顺序重建可能给出不同 top-k（本轮即观察到 480/166 的 Hit@1 在行序变化时于 0.826~0.833 间摆动）。现已在 `vectorstore/sqlite_store.py` 引入**按内容键（chunk id 哈希）的确定性并列**与**分数量化**（6 位小数，用于吸收矩阵乘法 ~1 ULP 的行序/SIMD 噪声），使 top-k 与行序无关、可复现。据此 **480/166 的规范 Hit@1 为 0.826（MRR 0.897），1000/166 为 0.833**；本页与报告早前的 0.833 属旧行序结果。配对块尾表为旧排序下测量，重测后可能小幅变化。

```env
# 文字层资料：保留扫描页与图片文件识别，关闭嵌入图片识别
KNOWMCP_OCR__ENABLED=true
KNOWMCP_OCR__EMBEDDED_IMAGES=false
```

关闭 OCR 后扫描页和图片可能没有可检索文字。`.env.example` 开启 OCR，`.env.mentor` 关闭 OCR；45 秒基线不能作为 OCR 开启后的承诺。关闭嵌入图识别的收益应结合遗漏检查，不保证固定加速倍数。

small 不支持 sparse；默认 `STORE__KEYWORD_SEARCH=false` 时 hybrid 实际走 dense。关键词融合与交叉编码器的对比见下节，结论是保持默认。

## 检索方案对比（2026-10-16，408-main）

同一套 132 问、bge-small-zh-v1.5、480/166 字符、OCR 开、SQLite，开发机（24 线程）实测，不是 i5。每组只跑一次，没有重复。索引 hash `078b0b840f`。

| 方案 | Hit@1 | R@5 | R@10 | MRR | ms/q |
|---|---|---|---|---|---|
| dense + 词法重排（当前默认） | 0.833 | 0.992 | 0.992 | 0.901 | 5.5 |
| hybrid（dense + FTS5 BM25，RRF）+ 词法重排 | 0.773 | 0.985 | 0.985 | 0.862 | 12.6 |
| hybrid（同上），不重排 | 0.765 | 0.985 | 0.992 | 0.860 | 11.6 |
| dense + 交叉编码器 bge-reranker-v2-m3 | 0.773 | 0.955 | 0.985 | 0.855 | 6909.5 |

- 本轮跑出 Hit@1=0.833（110/132），readme.md 另处报告的规范值 0.826（109/132），相差 1 条查询，差异来源未核对（可能为索引或代码版本）。
- 关键词融合使 Hit@1 下降约 6 个百分点，延迟约 2 倍。第三行同时去掉了词法重排，所以它的变化不能单独归因于 BM25；第二、三行相差 0.8 个百分点，约 1 条查询，在噪声范围内。
- 交叉编码器没有提升质量，平均延迟约 6.9 秒/条。候选数为 limit（10）× 4 = 40。设计上该模型惰性加载，首次查询含加载时间，这部分没有单独剔除，但剔除后仍相差数量级。模型约 2.2GB。
- 该方案只跑了一次，因代价过高不适合目标硬件，不再继续评测，没有在 i5 上测过。
- 未覆盖：关键词融合在以型号、编号等精确词为主的查询上的表现。本查询集以概念性问题为主。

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

408 默认配置的截断和固定块尾评测已完成；继续扩展其他语料与后端覆盖，测建库期间查询、关键词融合及目标硬件上的前台响应。已有按文件数/源字节数划分的有界窗口，更大规模需验证实际峰值。量化和新运行时的收益须实测。见 [路线图](performance-roadmap.md) 和 [历史审阅记录及修正](code-review-2026-10-14.md)。
