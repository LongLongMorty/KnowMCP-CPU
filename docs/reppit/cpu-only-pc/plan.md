# Plan：方案 B（资源调度修复 + ONNX Runtime 嵌入）

依据 [proposal.md](proposal.md) 方案 B。每次只推进一个阶段，验证通过后在本文件勾选并记录偏差。

**约束**
- 工作区里 `config.py`、`pipeline.py` 等文件有未提交的 reports/table 改动。本计划只做增量编辑，不回退、不格式化这些改动，也不提交，除非用户要求。
- 测试命令：`.venv/Scripts/python.exe -m pytest -q`；lint：`.venv/Scripts/python.exe -m ruff check src tests scripts`。CI 就跑这两条，见 `.github/workflows/ci.yml`。
- 已知基线噪声：`scripts/eval_rerank_comparison.py:100` 已有一处 ruff 告警，不归本计划处理。

---

## 阶段 1：OCR 线程配置真正生效 ✅ 2026-10-30

- [x] `src/knowmcp/ocr/rapidocr.py` `_load()`：`num_threads > 0` 时调用 `RapidOCR(use_angle_cls=..., intra_op_num_threads=n, inter_op_num_threads=1)`。保留 `OMP_NUM_THREADS` 的设置，它无害。
- [x] 新增 `tests/test_ocr_threads.py`：用 monkeypatch 替换 `rapidocr_onnxruntime.RapidOCR`，断言 n>0 时传入了 intra/inter 参数，n=0 时不传。
- [x] 更新 `.env.example` 中 `OCR__NUM_THREADS` 的注释：去掉"经 OMP_NUM_THREADS 生效"的说法。

**验证**
- pytest 与 ruff 通过。
- 运行 `build_ocr(OcrSettings(num_threads=2))` 的测量脚本，跑 3 次同一页：使用核数约 2–3（修复前约 21.5），墙钟不慢于修复前。

## 阶段 2：按硬件自动推算默认值 ✅ 2026-10-30

- [x] 新增 `src/knowmcp/hardware.py`，提供 `resolve_resources(settings) -> dict`，只处理值为 0 的配置项（0 = 自动）：
  - `indexing.max_workers`：取物理核数 // 2，限制在 1–4；物理内存小于 12GB 时取 1。i5-1135G7 得 2，11400H 得 3，开发机得 4（与现在一致）。
  - `ocr.num_threads`：取 max(1, 物理核数 // workers)。
  - `embedding.num_threads` / `n_threads`：取物理核数。
  - 推算结果写回 settings，并记一条 INFO 日志。
- [x] `config.py`：`IndexingSettings.max_workers` 默认值从 4 改为 0，注释写明 0 = 自动。`.env.example` 中 `MAX_WORKERS` 改为 0。已有 `.env` 里写了 4 的用户行为不变，这一点在 CHANGELOG 中说明。
- [x] `app.py` 在 `App.__init__` 开头调用 `resolve_resources`，`health()` 增加 `resources` 字段。
- [x] 新增 `tests/test_hardware.py`：monkeypatch `psutil.cpu_count` / `virtual_memory`，覆盖 4/6/24 核、8GB 和 16GB、显式值不被覆盖这几种情况。

**验证**
- pytest 与 ruff 通过。
- 在开发机上运行 `python -c "from knowmcp.app import get_app; print(get_app().health().resources)"`，应得到 workers=4、ocr=6、embed=24。

## 阶段 3：减轻启动与依赖 ✅ 2026-10-30

- [x] `src/knowmcp/vectorstore/__init__.py`：qdrant 改为在 `backend == "qdrant"` 分支内惰性导入，`__all__` 中的类型改为按需导入。
- [x] `pyproject.toml`：从核心依赖中移除 `qdrant-client`，新增可选依赖 `qdrant = ["qdrant-client>=1.10.0"]`。同步修改 `requirements.txt` 和 `requirements-package.txt`；`requirements-full.txt` 保留。依赖 qdrant 的测试加上 `pytest.importorskip("qdrant_client")`。
- [x] `start.ps1`：把设置 `HF_HOME` / `HF_HUB_OFFLINE` 的那段移到 seed demo 之前。

**验证**
- pytest 与 ruff 通过。
- `python -X importtime -c "import knowmcp.app"` 的输出中不再出现 `qdrant_client`，import 总时间记录在本文件。
- `.\start.ps1 -DryRun` 正常结束。

## 阶段 4：导出 ONNX 并检验等价性 ✅ 2026-10-30（发现与方案假设不符，见记录）

- [x] 开发依赖增加 `onnx`（`requirements-dev.txt` 和 `pyproject` 的 `dev`），只在导出时需要。
- [x] 新增 `scripts/export_onnx.py`：
  - 用 sentence-transformers 加载 bge-small，`torch.onnx.export` 导出 Transformer 层（输入为 input_ids、attention_mask、token_type_ids，batch 和长度两个维度动态，输出 last_hidden_state）。
  - 输出到 `models/onnx/bge-small-zh-v1.5/`，包括 `model.onnx`、`tokenizer.json` 和 `config_sentence_transformers.json`。
  - 用 `onnxruntime.quantization.quantize_dynamic`（QInt8）另存一份 `model.int8.onnx`。
  - 打印与 ST 向量的余弦（mean/min），样本为 data 语料中抽取的 500 个真实块加查询，以及 `tokenizers` 和 HF tokenizer 的 token id 是否完全一致。

**验证**
- fp32 版本 min 余弦 ≥ 0.999，token id 100% 一致。
- int8 版本的余弦只记录，不设门槛，留到阶段 6 评测。
- 数值写入本文件。

## 阶段 5：ONNX 嵌入 provider

- [ ] 把 `bge.py` 中 `split_documents` 的二分切分逻辑抽成同模块内的函数 `split_by_token_budget(texts, lengths_fn, limit, overlap)`。这是 ONNX provider 复用所需的最小抽取，行为不变，现有 token guard 测试必须原样通过。
- [ ] 新增 `src/knowmcp/embeddings/onnx.py`，类名 `OnnxEmbeddingProvider`：
  - 用 `tokenizers` 加载，截断到 512；ORT `SessionOptions` 设 intra=num_threads、inter=1；CLS pooling 加 L2 归一化。
  - 查询前缀沿用 `query_prompt` / `query_prompt_name` 的语义；`split_documents` 用 tokenizer 计算长度。
  - 不 import torch、transformers 或 sentence-transformers。
- [ ] `config.py`：`provider` 增加 `onnx`。`model_path` 指向 .onnx 文件，tokenizer 从同一目录读取。`embeddings/__init__.py` 注册 `onnx` 并接入构建流程。
- [ ] 测试：在 `tests/test_embeddings.py` 增加用假 session 和假 tokenizer 的单元测试，覆盖 pooling、前缀、切分和维度；真实模型测试在 `models/onnx` 不存在时 skip。

**验证**
- pytest 与 ruff 通过。
- 对比脚本：在同 200 个块上，onnx 与 ST provider 的余弦 ≥ 0.999，在 408 语料上 `split_documents` 的结果完全一致。
- 测量冷启动耗时、空闲 RSS、编码后 RSS 和每块毫秒数，与 research 中的 ST 数据（30–44 秒、500/840MB、13.4ms）并列记录。
- 检查 `'torch' not in sys.modules`。

## 阶段 6：检索质量门槛

- [ ] 用 st、onnx-fp32、onnx-int8 三种配置，分别跑 `scripts/eval_retrieval.py --corpus 408-main --queries scripts/eval_queries_408.json --rebuild` 和 `bench_corpus.py` Lenovo 的 query-source 阶段。`bench_corpus.py` 先加一个 `--provider` 参数。
- [ ] 结果填表：Hit@1、R@10、MRR、建库秒数、ms/q。

**门槛**
- int8 在两套题上 Hit@1 和 R@10 下降都不超过 1 个百分点，才能作为默认；否则默认用 fp32。
- fp32 与 st 的差距应在 1 题以内。

**说明**：provider 变化会改变磁盘缓存指纹，第一次运行会重新嵌入，现有 SQLite 向量不受影响。fp32 不用重建索引。若默认为 int8，建议 force 重建，此时 OCR 缓存仍能命中。

## 阶段 7：切换默认与打包

- [ ] `config.py` 和 `.env.example`：默认改为 `provider=onnx`，`model_path` 指向阶段 6 选定的文件；保留 sentence-transformers 的配置示例，便于回退。
- [ ] `pyproject.toml` 新增可选依赖 `onnx = ["onnxruntime>=1.17", "tokenizers>=0.15"]`。`requirements-package.txt` 去掉 `sentence-transformers`，加入这两个包。
- [ ] `package.ps1` 打包 `models/onnx/`，并新增跳过 HF 快照的选项。`start-cpu.sh` 不再安装 sentence-transformers。
- [ ] 更新 readme、`docs/PERFORMANCE.md`、CHANGELOG，内容包括新默认、回退方法、导出步骤和实测数据。

**验证**
- 新建一个干净 venv，只装 `requirements-package.txt`，确认 torch 不在其中。
- 启动服务后：`health.embedding.backend=onnx`；打开控制台页面实际搜索一次 sample 集合。
- 运行 `.\package.ps1 -Wheels`，检查产物大小并与旧包对比。

## 阶段 8：在 i5 笔记本上验证（需要用户执行）

- [ ] `bench_corpus.py` 支持 `--threads 0 --workers 0`（自动），新增 `index-query` 阶段：建库期间后台线程每 2 秒查询一次，记录 p50/p95。
- [ ] 用户在 i5 上运行 408 或 Lenovo 的冷建库和 `index-query`，把输出目录发回。我据此校准阶段 2 的推算公式，并把结果写入 `docs/PERFORMANCE.md`。

---

## 进度与偏差记录

（实施时在此追加）

- 2026-10-30 计划确认：`MAX_WORKERS` 默认值改为 0（自动）获得同意；电池时暂停同步一项按用户要求删除。
- 阶段 1 完成：
  - `pytest -q` 结果为 279 passed、5 skipped。
  - `ruff check src tests scripts` 报 2 处 B007，都不是本阶段引入：`eval_rerank_comparison.py:100` 是已知问题，`proto_words_rows.py:29` 是用户未提交的文件。
  - 实测（`/tmp/ocr_fix.py`，经 `build_ocr`，同一页跑 3 次）：
    - num_threads=0：9.14 s，CPU 时间 204.9 s，占用约 22.4 核；
    - num_threads=2：7.01 s，CPU 时间 17.0 s，占用约 2.4 核；
    - 两者识别出的行数相同（40 行）。
  - 偏差：`config.py` 中 `OcrSettings.num_threads` 的注释也同步更新了，计划里没有列这一项。
- 阶段 2 完成：
  - `pytest -q` 结果为 289 passed、5 skipped，其中新增 `tests/test_hardware.py` 10 例。
  - `ruff check src tests scripts` 只剩阶段 1 记录过的 2 处已有 B007。
  - 开发机实测：`get_app().health().resources` 为 workers=4、ocr=6、embed=24、llama=24，四项都标记为 auto。设置 `PARSE_IN_SUBPROCESS=true` 时，ParserPool 是 4 个 worker，传给子进程的 cfg 中 `ocr.num_threads=6`。
  - 偏差：
    - `IndexPipeline.__init__` 里也调用了 `resolve_resources`。原因是 `eval_retrieval.py`、`profile_index.py` 等脚本直接构造 pipeline、不经过 App，不这样做时 `max_workers=0` 会退化成 1 个 worker。重复调用没有影响。
    - `embedding.n_threads`（llama.cpp）也纳入了自动推算。
    - 同步更新了 readme 配置表和 CHANGELOG。
    - 编辑 `.env.example` 时误覆盖了 `OCR__REOCR_LOW_QUALITY=true` 一行，已按 git diff 恢复。
- 阶段 3 完成：
  - `pytest -q` 结果为 289 passed、5 skipped；ruff 只剩已有的 2 处 B007。
  - 连续 3 次运行，`import knowmcp.app` 耗时 1.78 / 1.72 / 1.30 秒（之前为 1.86 秒），且不再加载 qdrant_client。剩下的主要耗时在 `knowmcp.config`，约 1.3 秒，其中 pydantic 约 0.7 秒。
  - 模拟未安装 qdrant-client（`sys.modules['qdrant_client']=None`）：sqlite 正常；选择 qdrant 后端时报出带安装提示的 RuntimeError。
  - `start.ps1 -DryRun` 的退出码为 0；PowerShell 语法解析报错数为 0。`HF_HUB_OFFLINE` 的设置（第 101 行）现在位于 seed_demo（第 110 行）之前。
  - 偏差：
    - 测试**没有**加 `importorskip`。原因是 `dev` extra 已经包含 qdrant-client，CI 安装的正是 `.[docs,code,dev]`，qdrant 测试会照常运行。
    - `all` extra 也加入了 qdrant-client，`requirements-full.txt` 和 `requirements-dev.txt` 同样加入。
    - 启动收益比预期小：qdrant 那约 1 秒的开销与 pydantic/httpx 共享部分 import，实际只减少了约 0.1–0.5 秒。查询进程真正的大头仍是阶段 5 要解决的 sentence-transformers（约 17 秒）。
- 阶段 4 完成（门槛通过，但测速结果推翻了方案 B 的部分前提）：
  - 运行 `scripts/export_onnx.py --report data/eval/onnx-export/report.json`，样本为 data/vectors.db 中的 500 个块加 132 条 408 查询：
    - token id 632/632 一致；
    - fp32 与 ST 向量的余弦：平均 1.0，最小 0.99999988；fp32 与库中已存向量：平均 1.0，最小 0.99999988。因此**fp32 不需要重建索引**；
    - int8（`quantize_dynamic` QInt8）与 ST 的余弦：平均 0.956，最小 0.932，明显偏低。
    - 文件大小：fp32 90.5MB，int8 22.8MB。
  - **测速（开发机 Ultra 9 290HX Plus，P+E 混合核，无 AVX-512；同一时段、每个配置单独一个进程；128 块 × 422 token）：**

    | 后端 | 4 线程 ms/块 | 8 线程 ms/块 | RSS |
    |---|---:|---:|---:|
    | torch + ST | 42.9 | 25.5 | 834–843MB |
    | ORT fp32 | 78.0 | 51.0 | 1238MB（arena 开） |
    | ORT fp32 融合图，arena 关 | 100.9 | — | 181MB |
    | ORT 融合图 int8 | 52.5 | 33.3 | 1729MB（arena 开） |
    | ORT 融合图 int8，arena 关，batch 8 | 68.6 | — | 116MB |

    结论（仅限开发机）：
    - ORT fp32 编码比 torch 慢约 1.8–2 倍；
    - 内存省不省取决于 arena：arena 开着时 RSS 反而比 torch 高，关掉后 RSS 降到约 180MB，但速度更慢；
    - 只有启动时间的收益确定：import sentence_transformers 实测 26–29 秒（主要耗在 transformers 的 configuration_utils 和 backend），import onnxruntime 只要 0.5 秒。
  - 偏差：
    - 额外生成了 `model.opt.onnx` 和 `model.opt.int8.onnx`（ORT BERT 融合图）用于对照，计划里没有这一项。
    - `onnx>=1.16` 加入了 `dev` extra 和 `requirements-dev.txt`。
    - 导出时为兼容 transformers 5 的 forward 参数变化，加了一层 keyword 包装。
  - `pytest -q` 结果为 289 passed；ruff 只剩已有的 2 处 B007。
  - **阶段 5 暂停**：开发机的速度和内存结果与方案 B 的假设不一致，而 11 代 i5（Tiger Lake，有 AVX-512 VNNI）的表现可能不同。需要用户决定下一步。
- 2026-10-30 用户要求"先保证本机可用"：对阶段 1–3 做端到端冒烟测试，**ONNX 不接入，默认仍用 torch**。
  - 环境：独立数据目录 `%TEMP%/kmcp-smoke`，端口 8011，关闭同步和 watch；没有动 `data/` 和 8001 端口。
  - 启动：`health.resources` 为 workers=4、ocr=6、embed=24，均为自动推算；日志中只有 1 条 `ALLOWED_ROOTS` 为空的已有 WARNING，没有 ERROR 或 Traceback。
  - 建库：REST `/api/index` 导入 sample 4 个文件和 `intrepc 24-25.pdf`（69 页），状态为 done，5 个文件 0 失败，用时 31 s（parse 19.6 s，embed 3.3 s），共 5 个进程。
    - PDF 产生 183 块，与 Lenovo 基线一致。
    - 页眉乱码来自 PDF 文字层：pymupdf 直接抽取结果相同，不是本次改动引起的。
  - 检索：4 个查询都命中预期文件，耗时 31–42 ms；首个查询 195 ms，包含首次加载。
  - 控制台 `/` 返回 HTTP 200（38.7KB）；`/sse` 返回 200；`scripts/smoke_client.py` 成功列出工具，health 为 ok。
  - 进程树 RSS 约 1270MB（主进程加 4 个解析子进程）。
- 2026-10-30 已提交阶段 1–3 和 reppit 文档：分支 `cpu-auto-resources`，提交 `3746ab1`。
  - 只暂存了本任务的改动；用户未提交的 reports/table 改动仍留在工作区，没有改动。
  - 提交前用 `git checkout-index` 把暂存内容导出到独立目录单独测试：259 passed、5 skipped，比完整工作区少的那些用例是用户未提交的 reports 测试；ruff 只剩已知的 1 处 B007。
- **ONNX（阶段 5–7）搁置**，用户决定。
  - 未提交，仍留在工作区：`scripts/export_onnx.py`，以及 `pyproject.toml` dev extra 和 `requirements-dev.txt` 里的 `onnx>=1.16`。
  - 已导出的模型在 `models/onnx/`（gitignore）。
  - 以后如果重启：先在 11 代 i5 上测一次 torch 与 ORT fp32/int8 的对比，再决定。
- **用户的硬件要求**：最低配置是 11 代 i5 笔记本，必须能用；同时要适配更高配的机器。阶段 2 的推算规则满足这一点：worker 数和线程数都随物理核数变化，24 核机器上是 4 个 worker × 6 个 OCR 线程，所有核都用上。后续的默认值和优化都要在这两端同时验证。
- 2026-10-30 阶段 8 准备（开发机部分）：
  - 偏差：没有修改 `bench_corpus.py`（那是用户未提交的文件），改为新增独立脚本 `scripts/bench_laptop.py`。
    - 使用实际生效的配置：`.env` 加自动推算结果。
    - 冷建库期间每 2 秒查询一次，建库结束后再空闲查询 3 轮。
    - 按阶段记录进程树 RSS、使用核数、系统 CPU 和内存。
    - 结果只写到新目录，不碰 `data/` 下的现有索引。
  - 测试语料 `data/bench-corpus-mixed/`（已被 gitignore）：
    - sample 4 个文件；
    - `intrepc 24-25.pdf`（69 页，有文字层）；
    - `scanned-5p.pdf`（取自 intrepc 23-24 的 5 页，以 150dpi 渲染成纯图片，触发 OCR）。
  - 三种配置在同一台开发机上各跑一次（`PARSE_IN_SUBPROCESS=true`，OCR 缓存均为空），每次都是 6/6 文件、213 块、0 失败：

    | | 改动前 2a5bfef（4 worker，OCR 不限线程） | 改动后 auto（4×6，嵌入 24） | 模拟 4 核 i5（2×2，嵌入 4） |
    |---|---:|---:|---:|
    | 建库 | 74.2 s | **33.8 s** | 61.7 s |
    | parse / embed | 70.5 / 3.6 s | 30.6 / 3.1 s | 54.0 / 7.7 s |
    | 建库期间查询 p50 / p95 | 163 / 1256 ms | **16 / 179 ms** | 8 / 16 ms |
    | 空闲查询 p50 / p95 | 7.4 / 8.5 ms | 6.3 / 7.5 ms | 6.5 / 10.1 ms |
    | 进程树使用核数 / 系统 CPU 均值 | 20.0 / 93.6% | 8.9 / 51.2% | 2.6 / 22.4% |
    | 建库峰值 RSS | 1504 MB | 1437 MB | 1255 MB |

    - 结论：在高配机器上，改动后建库快 2.2 倍，建库期间查询的 p95 从 1.26 s 降到 0.18 s，没有退化。
    - 扫描 PDF 在两种新配置下都 OCR 出 5 页、18 块、7714 字，结果完全一致。
    - 每种配置只跑了一次。"模拟 i5"只是在 24 核机器上限制了线程数，**不代表真实 i5 的速度**。
    - 原始报告：`data/bench-corpus-mixed-report-{old,auto,i5}.json`。
  - 还没做：在真实的 11 代 i5 上运行。需要用户把 `data/bench-corpus-mixed/` 拷过去，执行 `python scripts/bench_laptop.py --corpus data/bench-corpus-mixed`，然后把 `report.json` 发回来。
