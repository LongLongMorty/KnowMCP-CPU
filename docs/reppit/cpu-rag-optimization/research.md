# RAG 链路与 CPU 优化调研报告

**项目**：KnowMCP（纯 CPU 本地 MCP 知识库）  
**目标配置**：i5 + 16G 内存，金融场景  
**调研时间**：2026-11-19  
**调研目标**：识别 RAG 链路和 CPU 优化的改进空间

---

## 一、项目现状摘要

### 1.1 核心架构

KnowMCP 是一个纯 CPU 本地运行的 MCP 知识库检索服务，核心链路：

```
多源内容 → 分类解析 → 分块 → 向量化 → 统一索引 → 混合检索
```

**关键组件**：
- **Embedding**：默认 `bge-small-zh-v1.5`（512维，sentence-transformers）
- **向量库**：SQLite + numpy 矩阵（默认），可选 Qdrant
- **检索模式**：dense（默认）/ sparse / hybrid（RRF 融合）
- **重排**：词法重排（默认，无依赖）/ 可选交叉编码器
- **解析**：支持 Markdown/代码/PDF/Word/Excel/HTML/图片 OCR 等

### 1.2 性能基线（真实语料 408-main）

**配置**：182 文件、312.4MB、3499 块，8 推理线程 + 4 解析进程  
**结果**（2026-10-16 全量重建）：
- 建库时间：126.6 秒（OCR 缓存预置、嵌入缓存为空）
- 查询延迟：16.6ms（均值），p95 未报告
- 检索质量：Hit@1 0.826、R@5/R@10 0.992、MRR 0.897
- 峰值内存：2.03GB（进程树）

**金融报告基线（Lenovo 5 份年报）**：
- 756 页、96.7MB、2143 块
- 首次建库：171.8 秒，峰值 RSS 2.75GB
- 缓存命中重建：30.1 秒
- 查询延迟：21.3ms 均值、42.4ms p95
- 检索质量（跨财年混淆问题）：严格 R@10 0.617，指定报告后 0.850

### 1.3 资源占用分析

**文件规模**：`src/knowmcp/` 共 12843 行代码  
**主要模块**：
- `indexing/pipeline.py`（1349 行）：索引管线
- `webui.py`（1262 行）：Web 控制台
- `vectorstore/sqlite_store.py`（764 行）：向量存储
- `ocr/grid.py`（670 行）：OCR 网格处理
- `server.py`（612 行）：MCP 服务
- `embeddings/bge.py`（482 行）：BGE embedding

---

## 二、RAG 链路关键节点分析

### 2.1 Embedding 层（`src/knowmcp/embeddings/`）

**当前方案**：
- 模型：`bge-small-zh-v1.5`（512 维）
- 后端：sentence-transformers（torch）
- 线程控制：`NUM_THREADS`（默认 0=运行时默认）
- 文本归一化：去 Emoji、折叠空白（`normalize_text=true`）
- 查询缓存：LRU 缓存查询向量（`embeddings/cache.py`）
- 磁盘缓存：文档向量持久化（`data/embedding_cache.db`）

**性能瓶颈识别**：
1. **模型选择权衡**：
   - bge-small：7.7ms/查询，45 秒建库（历史 1000 字符口径）
   - Qwen3-0.6B GGUF：72.4ms/查询，1378 秒建库（慢 30 倍）
   - 质量差距：Hit@1 提升 10.6 个百分点（0.811 → 0.917）
   
2. **tokenizer 检查开销低**：
   - 480/166 分块配置下，tokenizer 检查累计 0.95 秒（建库时间的 0.75%）
   - 解决了原超限块固定尾部问题，Hit@10 从 0.830 → 0.909

3. **批处理与线程**：
   - `INDEXING__BATCH_SIZE=32`（默认）
   - 解析并行（线程池）+ embedding 串行批量（保证模型安全）
   - 可能的优化：动态批大小、预热优化

**改进方向**：
- ✅ 模型选择已优化（small 为速度档，Qwen3 为质量档）
- ⚠️ **CPU 推理线程数自适应**：当前 `NUM_THREADS=0` 使用运行时默认，可能未充分利用 i5 6 核 12 线程
- ⚠️ **embedding 批处理优化**：固定批大小 32，未根据 CPU 核数/内存动态调整
- ⚠️ **查询缓存命中率**：未报告缓存命中率统计，无法评估效果

### 2.2 分块策略（`src/knowmcp/chunking/splitter.py`）

**当前方案**：
- 分块大小：480 字符、重叠 166 字符（2026-10-16 后默认）
- 结构化分块：按 TextBlock 内部切分，优先段落/空行边界
- 代码块特殊处理：`kind=function` 配额翻倍（2× chunk_size）
- tokenizer 二次切分：超限块按归一化文本重新切分

**性能瓶颈识别**：
1. **分块粒度权衡**：
   - 1000 字符：Hit@1 0.833，2463 块
   - 480 字符：Hit@1 0.826（规范值），3499 块（+42%）
   - R@5/R@10 保持 0.992，MRR 相近（0.901 vs 0.897）
   
2. **重叠大小影响**：
   - 166 字符重叠：R@5 0.992
   - 80 字符重叠：R@5 降至 0.962
   - 重叠过小损失上下文连续性

**改进方向**：
- ✅ 当前 480/166 配置已平衡质量与块数
- ❓ **金融文档特化**：报告表格、财务数据是否需要专门的分块策略？
- ❓ **动态分块**：是否根据内容类型（代码 vs 表格 vs 自然语言）自适应分块大小？

### 2.3 向量存储（`src/knowmcp/vectorstore/sqlite_store.py`）

**当前方案**：
- SQLite 持久化 + numpy 内存矩阵精确检索
- 检索方式：矩阵乘法 + `argpartition` 取 top-k
- 索引：`(collection, source_path)`、`(collection, content_type)`
- 并发控制：公开方法共用一把锁
- 压缩策略：dead > 1000 且 dead * 4 > size 时触发

**性能数据**：
- 2 万块：1.8ms 检索、0.17ms/块 写入
- 10 万块：8.6ms 检索、0.32ms/块 写入
- 内存占用：约 4KB/块（1024 维）

**性能瓶颈识别**：
1. **内存矩阵加载**：
   - 首次检索前需加载全部向量到内存
   - 预热后台线程（`EMBEDDING__PRELOAD=true`）不阻塞启动
   - 但检索必须等待加载完成

2. **单锁并发**：
   - 所有读写共用一把锁，写入虽短但可能阻塞查询
   - 未报告建库期间查询的 p50/p95 延迟

3. **过滤性能**：
   - 服务端下推：`content_type`、`sources`、`metadata.*`（SQL WHERE）
   - 客户端后置：路径前缀/glob（`fnmatch`）
   - 实测：路径前缀过滤使查询从 23.0ms → 67.7ms（约 3 倍）

**改进方向**：
- ⚠️ **读写锁优化**：查询可并发，写入独占（threading.RWLock 或 multiprocessing.Lock）
- ⚠️ **路径过滤优化**：路径前缀过滤改为索引查询，避免客户端 fnmatch
- ⚠️ **增量加载**：大规模场景下按需加载集合矩阵，而非全部驻留内存
- ✅ 确定性排序已解决（按 chunk id 哈希并列，分数量化 6 位小数）

### 2.4 检索服务（`src/knowmcp/services/retrieval.py`）

**当前方案**：
- 检索模式：dense（默认）/ sparse / hybrid（RRF 融合）
- 重排：词法重排（alpha=0.5，混合相似度 + 词覆盖率）
- 去重：按文本内容去重（exact）+ 近似去重（可选，`near_dedup`）
- 预算控制：
  - `MAX_LIMIT=20`（单次返回条数上限）
  - `MAX_RESPONSE_CHARS=12000`（总字符预算，超出截断）
  - `MAX_PER_SOURCE=0`（每来源片段上限，默认不限）

**性能瓶颈识别**：
1. **混合检索方案对比**（408-main）：
   | 方案 | Hit@1 | R@10 | ms/q |
   |------|-------|------|------|
   | dense + 词法重排（默认） | 0.833 | 0.992 | 5.5 |
   | hybrid（FTS5 BM25 + RRF）+ 词法重排 | 0.773 | 0.985 | 12.6 |
   | dense + 交叉编码器 | 0.773 | 0.985 | 6909.5 |

   结论：**关键词融合降低 6 个百分点质量，延迟翻倍；交叉编码器无质量提升但延迟千倍**

2. **查询向量计算**：
   - hybrid 模式下，`embed_query_full` 一次性计算 dense + sparse（2-3× 快）
   - 但 bge-small 不支持 sparse，hybrid 实际退化为 dense

3. **去重开销**：
   - exact 去重：`O(n)` 集合查找
   - near 去重：每结果需 SequenceMatcher（`ratio >= 0.98`）+ 数字/否定词匹配
   - 未报告去重开销占比

**改进方向**：
- ✅ 默认方案（dense + 词法重排）已是最优平衡
- ❌ 不建议启用 FTS5 BM25 或交叉编码器（质量损失或延迟过高）
- ⚠️ **查询向量缓存**：已有 LRU 缓存，但未报告命中率
- ⚠️ **近似去重开销**：`near_dedup` 默认关闭，启用后需测量性能影响

### 2.5 索引管线（`src/knowmcp/indexing/pipeline.py`）

**当前方案**：
- 两阶段管线：
  1. 解析/分块并行（`ThreadPoolExecutor`，`MAX_WORKERS=4` 默认）
  2. Embedding 串行批量（保证模型安全）
- 解析隔离（可选）：
  - `PARSE_IN_SUBPROCESS=true`（.env 默认开）
  - 子进程池超时/崩溃隔离，按 `PARSE_MAX_TASKS_PER_CHILD=50` 回收
- 资源友好：
  - `LOW_PRIORITY=true`：降低 CPU 优先级，前台不卡
  - 分批窗口：`INDEX_BATCH_FILES=64`、`INDEX_BATCH_BYTES=64MB`
- OCR 缓存：按图片 hash 缓存（`data/ocr_cache.db`）

**性能瓶颈识别**：
1. **解析进程数自适应**：
   - 当前：`MAX_WORKERS=0` 自动按物理核数和内存推算
   - 实际：i5 6 核配置下，`hardware.resolve_resources` 如何分配？

2. **建库阶段耗时分布**（IndexStats.phase_seconds）：
   - scan：扫描、候选筛选
   - parse_chunk：解析/OCR + 分块
   - embed_store：嵌入、写向量、清理、记录清单
   - **未报告各阶段占比**，无法定位瓶颈

3. **查询优先调度**：
   - `PRIORITY_SCHEDULING=true`：索引通过 `INDEX_SUB_BATCH=8` 让出执行机会
   - **未报告建库期间查询的 p50/p95**，无法评估效果

4. **OCR 开销**：
   - RapidOCR（ONNX + CPU）
   - 开启 OCR 后建库时间未单独测量（缓存预置 vs 冷启动）
   - 嵌入图片 OCR（`EMBEDDED_IMAGES=true`）可关闭节省时间

**改进方向**：
- ⚠️ **阶段耗时分析**：补充 parse_chunk vs embed_store 的时间占比，定位主要瓶颈
- ⚠️ **OCR 线程数**：`OCR__NUM_THREADS=2`（起点），是否与 i5 配置匹配？
- ⚠️ **查询优先调度测试**：测量建库期间查询延迟（p50/p95/p99）
- ⚠️ **内存防护**：已有 `memory_guard.check_memory`（i5+16G），是否需要更激进的批大小/worker 限制？

---

## 三、i5 + 16G 配置适配性分析

### 3.1 硬件自适应机制（`src/knowmcp/hardware.py`）

**当前实现**（93 行）：
```python
def resolve_resources(settings: Settings) -> None:
    # 自动推算 MAX_WORKERS 和 OCR__NUM_THREADS
    # 基于物理核数和可用内存
```

**关键问题**：
1. **实际值未在日志/health 暴露**：
   - 用户无法直观知道 `MAX_WORKERS=0` 实际分配了几个进程
   - 建议：`health.resources` 字段显示解析后的实际值

2. **内存阈值**：
   - i5 + 16G 的安全阈值是多少？
   - 当前是否有基于可用内存的动态批大小调整？

### 3.2 金融场景特化需求

**场景特点**：
1. **内容特征**：
   - 大量表格（财务报表、资产负债表）
   - 跨财年混淆（Lenovo 基线 R@10 0.617 → 指定报告后 0.850）
   - 数字、日期、百分比等结构化信息

2. **检索要求**：
   - 精确数字匹配（如"2023 年营收"）
   - 时间范围筛选（"最近三年"）
   - 表格行级检索（目前 B0 gate 未通过：43.67 秒、19/30 映射）

**当前不足**：
1. **表格处理**：
   - Excel 表头随块重复（`SPREADSHEET_ROWS_PER_BLOCK=40`）
   - PDF 表格：OCR 网格处理（`ocr/grid.py`，670 行），但 B0 gate 显示质量不足
   - 缺少表格结构化索引（行/列标题、单元格关系）

2. **时间过滤**：
   - 依赖 `metadata` 或路径过滤（`source` 精确匹配）
   - 无法智能解析"最近三年""2023 年中报"等自然语言时间查询

3. **数字精确匹配**：
   - 词法重排的 query_coverage 仅统计 token 重叠
   - 对"1.23亿"vs"123000000"等不同表示不鲁棒

**改进方向**：
- ⚠️ **报告元数据增强**：
  - 自动识别报告类型（年报/中报/季报）、财年、公司名
  - 当前有 `reports.py`（223 行）、`infer_report`，需评估覆盖度
  
- ⚠️ **表格专用分块**：
  - 行级索引：每行一个 chunk，携带表头 + 上下文
  - 列标题归一化：处理合并单元格、跨行表头
  
- ⚠️ **数字归一化**：
  - embedding 前统一数字格式（亿/万 → 数值）
  - 增强词法重排的数字匹配权重

- ⚠️ **时间解析层**：
  - 查询预处理：提取时间范围 → 转换为 metadata 过滤
  - 参考 `report-retrieval-stage-a.md`（报告检索改进设计）

---

## 四、关键文件与数据流梳理

### 4.1 核心数据流

```
用户查询 (MCP/REST)
    ↓
server.py: search() 工具
    ↓
services/retrieval.py: RetrievalService.search()
    ├─ embeddings/bge.py: embed_query()
    ├─ vectorstore/sqlite_store.py: search()
    │   ├─ numpy 矩阵乘法（dense）
    │   └─ FTS5 查询（可选 keyword）
    ├─ rerank/lexical.py: rerank()
    └─ 预算控制 + 去重
    ↓
返回 SearchResult[]
```

**瓶颈点**：
1. `embed_query`：torch 模型推理（7.7ms bge-small）
2. `sqlite_store.search`：矩阵乘法（10 万块 8.6ms）+ 过滤
3. `lexical.rerank`：tokenize + 集合运算（未单独测量）

### 4.2 索引数据流

```
index_path(path) (MCP/REST)
    ↓
indexing/pipeline.py: IndexPipeline.index_path()
    ├─ 扫描文件 + 计算 file_hash
    ├─ 阶段一：并行解析/分块
    │   ├─ parsers/*: parse() → TextBlock[]
    │   ├─ chunking/splitter.py: split() → 原始 chunks
    │   └─ embeddings/base.py: split_documents() → tokenizer 检查 + 二次切分
    ├─ 阶段二：串行 embedding + 存储
    │   ├─ embeddings/bge.py: embed_documents() → vectors
    │   ├─ vectorstore/sqlite_store.py: upsert() → 写入 + 更新内存矩阵
    │   └─ indexing/state.py: record() → 更新 manifest
    └─ prune：清理已删除文件
    ↓
返回 IndexStats
```

**瓶颈点**：
1. parse_chunk 阶段：OCR（RapidOCR）、PDF 解析（pymupdf）、Excel 流式读取
2. embed_store 阶段：torch 批处理（批大小 32）
3. upsert：SQLite 事务 + numpy 矩阵重组（0.17-0.32ms/块）

---

## 五、未确认事项与待验证假设

### 5.1 未报告的关键指标

1. **建库阶段耗时分布**：
   - parse_chunk vs embed_store 各占多少比例？
   - OCR 开启 vs 关闭的时间差异（冷缓存）？

2. **查询缓存效果**：
   - LRU 缓存命中率？
   - 磁盘缓存（`embedding_cache.db`）的加速效果？

3. **建库期间查询延迟**：
   - p50/p95/p99 是多少？
   - `PRIORITY_SCHEDULING` 的实际效果？

4. **内存峰值分布**：
   - 2.75GB 峰值中，embedding 模型、numpy 矩阵、OCR 模型各占多少？
   - i5 + 16G 的安全余量是多少？

### 5.2 待验证的优化假设

1. **推理线程数优化**：
   - 假设：`NUM_THREADS=4` vs `NUM_THREADS=8`（逻辑核数）对 i5 的影响
   - 验证：固定语料，测试不同线程数下的建库时间 + 查询延迟

2. **批大小动态调整**：
   - 假设：`BATCH_SIZE=64` 在 i5 + 16G 上更优（当前 32）
   - 验证：测量不同批大小的内存峰值 + 建库时间

3. **路径过滤索引化**：
   - 假设：路径前缀改为 SQL LIKE 可降低 67.7ms → 接近 23.0ms
   - 验证：修改 `sqlite_store._filter_sql` 支持路径前缀索引

4. **表格专用处理**：
   - 假设：金融报告表格需要行级索引 + 结构化元数据
   - 验证：对比当前方案 vs 表格专用分块的 R@10（Lenovo 基线）

---

## 六、关键路径与文件

### 6.1 需要深入阅读的文件

**高优先级**（核心瓶颈）：
1. `src/knowmcp/hardware.py`（93 行）：资源自适应逻辑
2. `src/knowmcp/indexing/pipeline.py:_build_chunks`：tokenizer 检查实现
3. `src/knowmcp/vectorstore/sqlite_store.py:search`：矩阵检索 + 过滤逻辑
4. `src/knowmcp/services/retrieval.py:_query`：查询向量计算
5. `docs/PERFORMANCE.md`：性能调优指南（已读）

**中优先级**（优化方向）：
6. `src/knowmcp/parsers/table_context.py`（234 行）：表格上下文处理
7. `src/knowmcp/reports.py`（223 行）：报告元数据推断
8. `src/knowmcp/rerank/lexical.py`：词法重排实现（已读）
9. `src/knowmcp/embeddings/cache.py`：查询缓存实现
10. `src/knowmcp/indexing/memory_guard.py`：内存防护逻辑

**低优先级**（已有文档或非瓶颈）：
11. `src/knowmcp/ocr/grid.py`（670 行）：OCR 网格处理（表格 B0 gate 相关）
12. `docs/report-retrieval-stage-a.md`：报告检索改进设计
13. `docs/lenovo-benchmark-2026-10-16.md`：Lenovo 基线详细报告

### 6.2 相关配置文件

1. `.env.example`：默认配置参考
2. `src/knowmcp/config.py`（410 行）：配置模型定义
3. `docs/report-table-b0-2026-10-16.md`：表格质量 gate 报告

---

## 七、初步结论与建议优先级

### 7.1 高优先级改进（立即可做，收益明确）

1. **✅ 配置透明化**：
   - 在 `health.resources` 暴露实际 `MAX_WORKERS`、`OCR__NUM_THREADS`、`NUM_THREADS`
   - 让用户知道 `=0` 自动分配的实际值

2. **⚠️ 推理线程数优化**：
   - i5 12 逻辑核，当前 `NUM_THREADS=0` 可能未充分利用
   - 建议：i5 上测试 `NUM_THREADS=6~8`，观察建库时间 + 查询延迟

3. **⚠️ 路径过滤索引化**：
   - 当前路径前缀过滤使查询慢 3 倍（23.0ms → 67.7ms）
   - 方案：在 `chunks` 表添加 `source_prefix` 索引，SQL WHERE 下推

4. **⚠️ 阶段耗时分析**：
   - 记录并暴露 `parse_chunk` vs `embed_store` 的时间占比
   - 定位主要瓶颈（OCR、PDF 解析、torch 推理）

### 7.2 中优先级改进（需实验验证）

5. **⚠️ 批大小动态调整**：
   - 根据 CPU 核数/内存动态设置 `BATCH_SIZE`
   - i5 + 16G：尝试 `BATCH_SIZE=64`，监控内存峰值

6. **⚠️ 查询缓存分析**：
   - 记录 LRU 缓存命中率、磁盘缓存加速效果
   - 调整缓存大小（当前 `CACHE_SIZE` 多少？）

7. **⚠️ 金融报告元数据增强**：
   - 扩展 `reports.py` 覆盖范围（自动识别财年、报告类型）
   - 测试 Lenovo 基线是否从 0.617 → 接近 0.850（无需手工指定）

8. **⚠️ 查询优先调度测试**：
   - 测量建库期间查询 p50/p95/p99
   - 调整 `INDEX_SUB_BATCH`（当前 8）平衡吞吐与延迟

### 7.3 低优先级改进（长期或复杂）

9. **❓ 读写锁优化**：
   - 当前单锁可能阻塞并发查询
   - 需测量实际冲突率，确认收益 > 复杂度

10. **❓ 表格专用分块**：
    - 行级索引 + 列标题归一化
    - 需设计新的分块策略、元数据结构，成本高

11. **❓ 数字归一化**：
    - embedding 前统一数字格式
    - 可能影响其他非金融场景，需独立开关

12. **❌ 不建议的方向**：
    - ❌ 启用 FTS5 BM25 hybrid（质量降 6 个百分点）
    - ❌ 交叉编码器重排（延迟千倍，无质量提升）
    - ❌ 切换 Qwen3-0.6B 默认（建库慢 30 倍，不适合频繁重建）

---

## 八、下一步行动（进入 Propose 阶段）

### 8.1 待确认的关键信息

在提出方案前，需要进一步调研：

1. **实际资源分配**：
   - 读取 `src/knowmcp/hardware.py` 完整逻辑
   - 确认 i5 + 16G 下的 `MAX_WORKERS`、`NUM_THREADS` 实际值

2. **缓存实现细节**：
   - `embeddings/cache.py` 的 LRU 大小、命中率统计
   - `embedding_cache.db` 的实际加速效果

3. **内存防护逻辑**：
   - `indexing/memory_guard.py` 的阈值和触发条件
   - i5 + 16G 下是否需要更激进的批大小限制

4. **表格处理现状**：
   - `parsers/table_context.py` 的实现与 B0 gate 失败原因
   - 是否有现成的行级索引基础设施

### 8.2 人工检查点

**请用户确认**：

1. **场景优先级**：
   - 金融报告检索（Lenovo 类）是否是主要场景？
   - 是否需要优化跨财年混淆问题（0.617 → 0.850）？

2. **硬件约束**：
   - i5 具体型号？（不同代 i5 性能差异大）
   - 16G 内存中，系统/其他应用占用多少？（可用内存实际多少）

3. **可接受的权衡**：
   - 是否愿意牺牲一点查询质量换取建库速度？（如关闭嵌入图 OCR）
   - 是否愿意增加内存占用换取查询速度？（如更大缓存）

4. **已知问题的优先级**：
   - 表格质量（B0 gate 19/30）是否比整体检索质量（R@10 0.617）更重要？

---

**调研状态**：✅ 初步完成，待用户确认关键信息后进入 Propose 阶段

