# 性能优化指南

本文档提供 KnowMCP-CPU 的性能调优建议和最佳实践。

## 📊 当前性能基线

**测试环境：** 24 核 CPU，Qwen3-Embedding-0.6B（GGUF Q4_K_M，llama.cpp，1024 维），SQLite 向量库。
下表为当前默认；bge 系（sentence-transformers/torch）见括号对照。

| 操作 | 耗时 | 备注 |
|------|------|------|
| 首次启动（模型加载） | 1-3 秒 | GGUF/llama.cpp；bge-base-zh 约 3-5 秒、harrier/bge-m3 约 12-15 秒。可用 `EMBEDDING__PRELOAD=true` 预热 |
| Dense 检索 | 约 70ms | 单次 search（Qwen3 Q4；bge-base-zh 约 20ms、harrier 约 65-80ms） |
| Hybrid 检索 | 同 Dense | 默认模型无 sparse，hybrid 退化为 dense |
| 索引速度 | ~2 块/秒 | Qwen3 Q4：真实块约 0.2–1.0 秒/块（随块长；非重复短文本测值）。详见 `真实业务测试集测试结果.md` |

## ⚡ 快速优化（不修改代码）

### 1. 启用预热（消除首次查询延迟）

预热同时会把 SQLite 向量库的向量载入内存（10 万块约 5 秒），首次检索不再等待。

```env
KNOWMCP_EMBEDDING__PRELOAD=true
```

启动时主动加载模型，避免首次查询等待 12-15 秒。

### 2. 调整线程数（避免 CPU 超订）

```env
# 总线程数 ≈ CPU 核心数
KNOWMCP_EMBEDDING__NUM_THREADS=6        # 模型推理线程
KNOWMCP_OCR__NUM_THREADS=4              # OCR 线程
KNOWMCP_INDEXING__MAX_WORKERS=2         # 解析并发数
```

**经验值：**
- 8 核：`NUM_THREADS=4-6, MAX_WORKERS=2`
- 16 核：`NUM_THREADS=8-12, MAX_WORKERS=4`
- 32 核：`NUM_THREADS=16-24, MAX_WORKERS=6`

### 3. 调整分块大小（影响检索粒度，不必然提速）

```env
KNOWMCP_INDEXING__CHUNK_SIZE=800        # 默认 1000
KNOWMCP_INDEXING__CHUNK_OVERLAP=100     # 默认 166
```

**效果：** 块更短、但**块数增多**，总 embedding 时间不一定下降（实测 1000 与 800 相差不大）；
主要改变检索粒度与召回质量——改动前先用 `scripts/eval_retrieval.py` 评估。

### 4. 关闭嵌入图 OCR（文字资料为主时）

```env
KNOWMCP_OCR__EMBEDDED_IMAGES=false      # 跳过 docx/pdf 里的图片
KNOWMCP_OCR__MIN_IMAGE_PIXELS=100000    # 或提高像素阈值
```

**效果：** 索引速度提升 2-5x（含大量插图的文档）。

### 5. 限制单文件大小（避免超长耗时）

```env
KNOWMCP_INDEXING__MAX_FILE_BYTES=10485760      # 10MB
KNOWMCP_INDEXING__MAX_CHUNKS_PER_FILE=5000     # 最多 5000 块
```

**说明：** 100MB 文件可能需要数小时索引，设置上限兜底。

### 6. 切换 Dense-only 模式（放弃稀疏向量）

```env
KNOWMCP_EMBEDDING__SPARSE=false
```

**效果：** 
- 索引速度提升 10-20%
- Hybrid 检索退化为 Dense（准确率略降）
- 内存占用不变（单模型）

### 7. 向量库：默认 SQLite 已够用，超大规模再切远程 Qdrant

默认后端 `KNOWMCP_STORE__BACKEND=sqlite`（SQLite 持久化 + 内存 numpy 精确检索），实测：

| 规模 | 检索 | 写入 | 重启后载入 |
|---|---|---|---|
| 2 万块 | 1.8ms | 0.17ms/块 | 0.5 秒 |
| 10 万块 | 8.6ms | 0.32ms/块 | 4.9 秒 |

旧的内嵌 Qdrant 在 10 万块时检索约 519ms，写入 14.7ms/块。从旧版升级要先迁移：

```bash
python scripts/migrate_qdrant_to_sqlite.py   # 先停服务；不重算向量，不修改 qdrant_data
```

超过约 50 万块（向量常驻内存约 4KB/块），或需要多进程共享时，再切远程 Qdrant：

```bash
docker run -d -p 6333:6333 -v ./qdrant_storage:/qdrant/storage qdrant/qdrant
```

```env
KNOWMCP_STORE__BACKEND=qdrant
KNOWMCP_QDRANT__URL=http://localhost:6333
```

## 🔧 进阶优化（需修改代码）

详见 [`docs/performance-roadmap.md`](docs/performance-roadmap.md)。

**推荐优先级：**
1. ✅ **Hybrid 单次前向**（已完成，提速 50%）
2. **动态批处理**（索引期间检索不卡顿）
3. **ONNX Runtime 量化**（2-4x 提速）
4. **流式索引**（降低内存，可恢复）

## 📈 性能监控

### 查看健康状态

```bash
curl http://localhost:8001/api/health
```

```json
{
  "status": "ok",
  "vectorstore": {"backend": "sqlite", "status": "ok", "collections": ["default"], "keyword_search": false},
  "embedding": {"provider": "LlamaCppEmbeddingProvider", "model": "Qwen3-Embedding-0.6B.Q4_K_M.gguf", "backend": "llama.cpp", "dimension": 1024, "loaded": true},
  "ocr": {"enabled": true, "name": "rapidocr", "loaded": false}
}
```

### 评估检索质量

```bash
python scripts/eval_retrieval.py
```

修改配置后运行此脚本，对比 `hit@1`, `Recall@5`, `MRR` 指标。

## ⚠️ 常见性能问题

### 问题 1：索引时检索变得很慢

**原因：** 索引和检索共享模型，索引大批量占满 CPU。

**临时方案：** 调小索引批量
```env
KNOWMCP_EMBEDDING__BATCH_SIZE=8    # 从 32 降到 8
```

**根本方案：** 实现优先级队列或双实例（见 roadmap）。

### 问题 2：大文件卡很久

**原因：** 100MB 文件 ≈ 3 万块 ≈ 4-5 小时。

**方案：**
```env
KNOWMCP_INDEXING__MAX_FILE_BYTES=10485760      # 限制 10MB
KNOWMCP_INDEXING__MAX_CHUNKS_PER_FILE=5000     # 超出截断
```

### 问题 3：内存占用过高

**排查：**
- 默认模型 Qwen3-Embedding Q4_K_M：~0.4GB（GGUF）+ 运行时；bge-base-zh ~0.8GB，harrier ~1.8GB，bge-m3 ~2.3GB
- Reranker（如启用）：~2GB
- SQLite 向量库：向量常驻内存，约 4KB/块（10 万块约 400MB）
- 解析缓存：文件越大越高

**方案：**
1. 关闭 reranker：`RERANK__PROVIDER=lexical`
2. 超过 50 万块时切换远程 Qdrant（`STORE__BACKEND=qdrant`）
3. 降低 `MAX_WORKERS`

### 问题 4：首次索引很慢

**正常现象：** CPU embedding 本身就慢，首次无缓存。

**加速方案（按效果排序）：**
1. ONNX Runtime 量化（2-4x）
2. 更小的模型（2-3x，质量略降）
3. 减少 chunk 大小（30-50%）
4. 关闭不必要功能（OCR、sparse）

## 🎯 推荐配置

### 个人笔记（< 1k 文档）

```env
# 快速 + 轻量
KNOWMCP_EMBEDDING__SPARSE=false
KNOWMCP_OCR__EMBEDDED_IMAGES=false
KNOWMCP_INDEXING__CHUNK_SIZE=800
KNOWMCP_INDEXING__MAX_FILE_BYTES=10485760
KNOWMCP_STORE__BACKEND=sqlite              # 默认：内嵌 SQLite，持久化
```

### 代码项目（< 5k 文件）

```env
# 精准 + 结构化
KNOWMCP_INDEXING__CHUNK_SIZE=1200
KNOWMCP_OCR__ENABLED=false                 # 代码无需 OCR
KNOWMCP_PARSERS__CODE_ENABLED=true
KNOWMCP_STORE__BACKEND=sqlite              # 默认：内嵌 SQLite，持久化
```

### 企业文档库（> 10k 文档）

```env
# 完整功能 + 远程存储
KNOWMCP_EMBEDDING__PRELOAD=true
KNOWMCP_EMBEDDING__NUM_THREADS=12
KNOWMCP_OCR__ENABLED=true
KNOWMCP_STORE__BACKEND=sqlite              # 50 万块以内默认 SQLite 即可
# 超大规模/多进程共享时改用远程 Qdrant：
# KNOWMCP_STORE__BACKEND=qdrant
# KNOWMCP_QDRANT__URL=http://localhost:6333
KNOWMCP_INDEXING__MAX_FILE_BYTES=52428800  # 50MB
```

## 📚 参考资料

- [项目审查报告](项目审查报告1010.md) - 性能瓶颈与健壮性审查（含实测）
- [优化路线图](docs/performance-roadmap.md) - 代码级优化方案
- [评估脚本](scripts/eval_retrieval.py) - 检索质量评估（结果落在本地 `data/eval/report_*.json`，未纳入版本库）
