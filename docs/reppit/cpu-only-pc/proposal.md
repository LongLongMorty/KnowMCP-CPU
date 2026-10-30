# Proposal：KnowMCP 在 11 代 i5 笔记本（Windows、SSD、纯 CPU）上运行

依据 [research.md](research.md)。三个方案是递进关系：B 包含 A，C 包含 B。差别在于动到哪一层。

## 方案 A：只修配置与资源调度（不换运行时）

**做法**
- 修复 OCR 线程配置：把 `OCR__NUM_THREADS` 作为 `intra_op_num_threads` / `inter_op_num_threads=1` 直接传给 `RapidOCR(...)`，不再依赖 `OMP_NUM_THREADS`。
- 默认值按本机自动推算：`MAX_WORKERS`、OCR 线程、torch 线程的 0 值改为"按逻辑核数和内存推算"。例如 8 线程 / 16GB 时取 2 个 worker × 2 OCR 线程，嵌入用物理核数。显式配置的值仍然优先。
- `vectorstore/__init__.py` 改为惰性导入 qdrant；把 `qdrant-client` 移到可选依赖 `[qdrant]`。
- `start.ps1`：把 `HF_HOME` 的设置移到 seed 之前。
- 笔记本感知：用电池时（`psutil.sensors_battery()`）把索引降为单 worker，或者暂停周期同步。具体策略在 Plan 阶段确定。
- 新增 `scripts/bench_laptop.py`：一键测量建库、建库期间的查询 p50/p95、峰值 RSS，用户在 i5 上运行一次就有基线数据。

**改动范围**：`ocr/rapidocr.py`、`ocr/__init__.py`、`indexing/parser_pool.py`、`config.py`（或新增 `hardware.py`）、`vectorstore/__init__.py`、`pyproject.toml`、`requirements*.txt`、`start.ps1`、`.env.example`、新增脚本及测试。

**优点**：风险低，不影响向量，也不用重建索引。OCR 修复按实测能让首次建库的 OCR 阶段明显变快。
**缺点**：不解决启动的 17–44 秒和 500–840MB 常驻内存，检索质量不变。
**风险**：推算的默认值在 i5 上可能不是最优，需要用 `bench_laptop.py` 校准。

## 方案 B（推荐）：A + 嵌入改用 ONNX Runtime，模型不变

**做法**
- 新增 provider `onnx`：用 `onnxruntime` + `tokenizers` 运行 bge-small-zh-v1.5，自己实现 CLS pooling 和归一化，不再 import torch、transformers、sentence-transformers。
- 模型导出：新增 `scripts/export_onnx.py`，在开发机上导出 fp32 ONNX，并另存一份动态 int8 版本（11 代 i5 有 VNNI 指令）。`package.ps1` 打包 ONNX 文件，分发包的依赖去掉 torch。
- 等价性门槛：
  - fp32 ONNX 与 torch 版的向量余弦需 ≥ 0.999，这样现有索引不用重建。
  - int8 版本必须通过 408 集 132 问和 Lenovo 60 问评测，Hit@1 下降不超过 1 个百分点才能作为默认；否则默认用 fp32。
- 复用现有 tokenizer 超长检查：`split_documents` 改用 `tokenizers` 计算长度。
- torch provider 保留为可选项，回退时只需改一个配置。

**改动范围**：A 的全部内容，外加新增 `embeddings/onnx.py`、修改 `embeddings/__init__.py`、新增导出脚本、`package.ps1`、`requirements-package.txt`，以及对应测试。

**优点**：
- 预计启动从数十秒降到几秒，常驻内存预计降到约 200–300MB，分发包少约 0.5GB。以上为估计值，以实测为准。
- int8 通过评测的话，嵌入速度还能再快一截。
- fp32 下向量与现有索引一致，不用重建。

**缺点**：要自己维护一个 provider，tokenizer 和 pooling 的细节必须与 sentence-transformers 完全一致。检索质量基本不变。
**风险**：int8 可能过不了评测，那就只保留 fp32 的收益。Windows 上 `tokenizers` 和 onnxruntime 的 wheel 都是现成的，风险低。

## 方案 C：B + 用省下的算力升级默认模型

**做法**：在 B 的 ONNX int8 管线上评测更强的模型，例如 bge-base-zh-v1.5，以及 Qwen3-Embedding-0.6B（ONNX int8，或沿用现有的 GGUF Q4）。在 408 和 Lenovo 两套题上比较质量和建库时间，按 i5 上的实测选一个作为新默认，或者提供"快速/质量"两档。

**改动范围**：B 的全部内容，外加评测与配置；切换默认模型时，所有用户都要重建索引，维度也会变（512 → 768/1024）。

**优点**：质量收益最大。历史数据中 Qwen3 的 Hit@1 是 0.917，small 是 0.826。
**缺点**：Qwen3 建库慢约 30 倍（开发机实测）。在 i5 上，1000 个文件可能要几个小时。所有现有索引都要重建。
**风险**：最高。收益来自换模型，与 CPU 适配本身关系不大。Lenovo 测试显示主要瓶颈在跨财年混淆和表格定位，换模型不一定能解决（这部分已有单独的 report-retrieval 设计在推进）。

## 对比

| | A | B | C |
|---|---|---|---|
| 首次建库速度 | OCR 明显变快 | 同 A，int8 通过评测时嵌入也变快 | 视模型而定，可能更慢 |
| 启动 / 常驻内存 | 不变 | 大幅改善（待实测） | 视模型而定 |
| 检索质量 | 不变 | 不变，int8 有门槛 | 可能提升 |
| 是否需要重建索引 | 否 | 否（fp32） | 是 |
| 工作量 / 风险 | 小 / 低 | 中 / 中低 | 大 / 高 |

## 推荐：B

B 解决了笔记本上最直接的三个痛点：线程争抢、启动慢、常驻内存高。它不改变向量，现有索引可以继续用。质量方面，B 做完后，C 的模型对比可以直接在新的 ONNX 管线上进行，到时再拿 i5 的实测数据决定。这样不会在还没测过的硬件上提前承担重建成本。
