# Research：在纯 CPU + 内存的个人电脑上运行 KnowMCP

日期 2026-10-30。只描述现状，未改代码。所有实测均在开发机上完成（24 物理核 / 24 逻辑核，约 32GB），**不是目标 i5 + 16GB**，绝对时间只能当下限。

## 结论摘要

项目已经按 CPU 场景做了大量工作：默认 bge-small + SQLite/numpy、解析子进程隔离、有界窗口、系统内存阈值、低优先级、查询优先调度、嵌入/OCR 磁盘缓存、离线模型包。剩下的问题主要在以下几处：

1. **线程配置有一处失效**：`OCR__NUM_THREADS` 实测不能限制 RapidOCR，每个解析进程的 OCR 都会占满所有核。
2. **默认并发按开发机设定**：`MAX_WORKERS=4`，torch 和 OCR 线程都用运行时默认值（全部核），没有按本机核数和内存自动推算。
3. **启动与常驻内存偏重**：查询进程 import sentence-transformers 约 17 秒，加载 bge-small 后空闲 RSS 约 500MB、编码后约 840MB；模型本身约 100MB。
4. **核心依赖偏多**：未使用的 qdrant-client（含 grpc）在启动时被导入，约占 1 秒。
5. **目标机没有任何实测**：资源与延迟数据全部来自 24 核机器。

## 1. 计算：线程与并发

| 组件 | 配置项 | 代码位置 | 现状 |
|---|---|---|---|
| 解析/OCR 进程数 | `INDEXING__MAX_WORKERS=4` | `config.py:274`，`pipeline.py:164-168` | 固定 4，不看本机核数 |
| OCR 线程 | `OCR__NUM_THREADS=0` | `parser_pool.py:41-42`，`ocr/rapidocr.py:43-47` | 只设置 `OMP_NUM_THREADS`，**实际无效**（见下） |
| 嵌入线程 | `EMBEDDING__NUM_THREADS=0` | `embeddings/bge.py:100-109` | 0 = torch 默认，本机为 24 |
| llama.cpp 线程 | `EMBEDDING__N_THREADS=0` | `config.py:100` | 库默认 |
| 进程优先级 | `INDEXING__LOW_PRIORITY` | `indexing/cpu_priority.py` | 代码默认 false，`.env.example` 为 true；整个进程降级，查询也一起降 |

**OCR 线程实测**（RapidOCR 1.4.4 + onnxruntime 1.31，合成 1200×1600 页 ×3 次）：

| 设置 | 实际使用核数 | 墙钟 | CPU 时间 |
|---|---:|---:|---:|
| 默认 | 21.5 | 16.5 s | 355 s |
| `OMP_NUM_THREADS=2`（项目当前做法） | 21.7 | 16.9 s | 367 s |
| `RapidOCR(intra_op_num_threads=2)` | 2.7 | 9.5 s | 26 s |
| `intra_op_num_threads=4` | 5.3 | 8.8 s | 47 s |
| `intra_op_num_threads=8` | 11.4 | 5.8 s | 66 s |

原因：`rapidocr_onnxruntime/config.yaml:13-14` 写死 `intra_op_num_threads: -1`，ONNX Runtime 走自己的线程池，不读 OMP 变量。默认设置下线程互相争抢：限制到 2 线程反而更快，CPU 时间少了 13 倍。`MAX_WORKERS=4` 时，4 个进程各自占满全部核。

**嵌入线程实测**（bge-small，128 块 × 480 字，batch 32）：默认 24 线程 13.4 ms/块；8 线程 26.7 ms/块；4 线程 48.3 ms/块。嵌入阶段与解析阶段串行（`pipeline.py:330` 注释，以及记忆中"并行反而更慢"的测量），因此嵌入可以用满核，但会与前台程序和查询竞争。

## 2. 内存

| 部分 | 实测/来源 | 说明 |
|---|---|---|
| 查询主进程（torch + ST + bge-small） | 空闲 ~500MB，编码一批后 ~840MB | 本次实测；Lenovo 报告查询进程峰值 0.60GB |
| 解析子进程 | import 后 ~122MB，加载 OCR 后约 +70MB | 本次实测；× MAX_WORKERS |
| 建库进程树峰值 | 2.75GB（Lenovo 756 页，4 worker） | `docs/lenovo-benchmark-2026-10-16.md` |
| 向量矩阵 | 块数 × 维度 × 4B（small 约 2KB/块），容量翻倍预留 | `vectorstore/sqlite_store.py:155-165` |
| 内存保护 | 每个窗口开始前检查**系统**内存 >85% 则停止 | `indexing/memory_guard.py`，`pipeline.py:347` |

内存保护只在窗口边界检查整机占用，不能限制窗口内部或单个大文件的峰值（`docs/不足.md` 第 4 条已记录）。16GB 机器上若浏览器等程序已占到 85%，索引会直接拒绝。

## 3. 启动与依赖

- `import knowmcp.app` 需 1.9 秒、87MB，其中 `qdrant_client` 约 1.0 秒：`vectorstore/__init__.py:5` 无条件导入 `qdrant_store`，即使后端是 sqlite。
- 查询进程首次加载：import torch 4.1 秒，import sentence_transformers 17.2 秒（主要耗时），加载模型 0.4 秒。冷磁盘时总计 30–44 秒。`preload=true` 在后台加载，服务先起来，但这期间的首个查询要等待（`app.py:119-138`）。
- 依赖体积：torch 536MB（Windows 上 pip 默认就是 CPU 版，已确认 `2.14.1+cpu`）。`start-cpu.sh` 在 Linux 上直接 `pip install sentence-transformers`，没有指定 CPU 索引，会拉 CUDA 版 torch，大小会多出数 GB。
- 已安装 onnxruntime 1.31（随 RapidOCR 而来），import 只需 0.5 秒、56MB。bge-small 的 HF 快照里**没有 ONNX 文件**，只有 safetensors 和 pytorch_model.bin；`package.ps1:49-52` 只删除了冗余的 .bin。
- 核心依赖 `pyproject.toml` / `requirements*.txt` 都包含 `qdrant-client`；`requirements-package.txt` 把 psutil 放在注释的"monitor"段，实际是必需的。

## 4. 前台响应与查询延迟

- 查询优先调度：索引按 `INDEX_SUB_BATCH=8` 切子批，查询可以插队，但不能抢占正在执行的子批（`embeddings/priority.py`）。建库期间查询的 p50/p95 **从未测过**（`docs/performance-roadmap.md` P1 列为待做）。
- 低优先级作用于整个进程，索引期间查询也会降级（`.env.example` 注释已说明）。
- 查询延迟基线：Lenovo 混搜均值 21 ms、p95 42 ms（24 核，不含 MCP 传输）。

## 5. 分发与离线运行

- Windows 包：`package.ps1` 打入 bge-small HF 快照和 cp312/win_amd64 wheels；`start.ps1` 检测到 `models\hf` 时设置 `HF_HOME` 和 `HF_HUB_OFFLINE`。
- **顺序问题（待确认）**：`start.ps1` 先在第 100-104 行运行 `seed_demo.py`，然后才在第 107-112 行设置 `HF_HOME`。在没有用户级 HF 缓存的新机器上，seed 阶段可能找不到模型。未实际复现。
- 设计上就不能离线运行的部分：旧 .doc/.ppt 依赖本机安装 LibreOffice（`config.py:216-222`）。

## 6. 笔记本相关

代码里没有电池或电源状态判断（grep `battery` / `power_plugged` 无结果）。用电池时也会按满核建库，OCR 首次建库在 i5 上可能持续数十分钟。

## 7. 检索质量与模型档位（已有结论，供方案取舍）

- 默认 bge-small：408 集 Hit@1 0.826；Qwen3-0.6B GGUF Hit@1 0.917，但建库慢约 30 倍（`docs/PERFORMANCE.md:21-27`）。
- 交叉编码器 6.9 秒/条，已判定不适合 CPU；FTS5 融合在当前查询集上降低 Hit@1。
- 记忆中：torch 动态 int8 对 harrier 提速 2 倍，但余弦相似度只有 0.92，未过检索评测；对 bge-small 未测。

## 8. 可复用的工具与测试方式

- 测试：`.venv/Scripts/python.exe -m pytest`（`pyproject.toml` 中 testpaths=tests）；lint 用 `ruff check`；CI 见 `.github/workflows/ci.yml`（Ubuntu + hashing provider）。
- 基准：`scripts/bench_corpus.py`（含进程树 RSS/CPU 采样）、`bench_index_folder.py`、`profile_index.py`、`bench_ocr_knobs.py`、`bench_embedding.py`、`eval_retrieval.py`。
- 已有组件：`cpu_priority.indexing_priority()`、`memory_guard.check_memory()`、`ParserPool`、`PriorityEmbeddingProvider`。

## 本次实验命令（只读，临时脚本放在 /tmp）

- `/tmp/ocr_threads.py`：分别以默认、`OMP_NUM_THREADS=2`、`intra_op_num_threads=2/4/8` 跑 RapidOCR，采样线程数、CPU 时间和 RSS。
- `/tmp/emb.py`：以 torch 线程 0/4/8 测量 bge-small 的加载时间、RSS 和每块耗时。
- `python -X importtime -c "import knowmcp.app"`，以及模拟一次 `parser_pool._init_worker`。

## 待确认

1. 目标 i5 的具体型号（核数/线程数、有无 E 核）、是否为笔记本、磁盘是 SSD 还是 HDD、操作系统是 Windows 还是 Linux。默认值应该按这些来推算。
2. 规模预期：文件数（记忆中导师测试约 1000 个）、需要 OCR 的扫描页比例。
3. 是否接受更换嵌入运行时（ONNX Runtime 替代 torch）。需要重新导出模型、重跑检索评测，并重建现有索引或验证向量一致性。
4. `start.ps1` 的 seed 顺序问题是否在新机器上真实出现，需要在干净环境复现。
5. 工作区里未提交的改动（reports/table 相关）与本任务无关，本次不碰。

### 用户答复（2026-10-30）

- 目标机：11 代 i5 笔记本、SSD、Windows。常见型号为 i5-1135G7/1155G7（4 核 8 线程）或 i5-11400H（6 核 12 线程），都没有 E 核，都支持 AVX-512 VNNI，这对 int8 推理有利。具体型号未知，默认值要按运行时检测到的核数推算。
- 接受用 ONNX Runtime 替换 torch。
- 额外关注检索质量：CPU 上省下的算力可以考虑换更强的模型，但必须先通过 `eval_retrieval.py` 的评测。
