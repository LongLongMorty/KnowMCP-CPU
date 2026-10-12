# KnowMCP-CPU 性能优化路线图

## ✅ 已完成

### 1. Hybrid 检索单次前向优化（2024）
- **问题**：`mode=hybrid` 时调用 `embed_query()` + `embed_query_sparse()` 两次完整前向
- **方案**：新增 `embed_query_full()` 一次返回 dense + sparse
- **效果**：hybrid 检索从 150-200ms → 80-100ms（提速 50-60%）
- **文件**：`embeddings/base.py`, `embeddings/bge.py`, `services/retrieval.py`, `embeddings/cache.py`

---

## 🔴 P0：核心瓶颈优化

### 2. 动态批处理与优先级调度
**现状：** 索引和检索共用同一模型实例，索引时（batch=32）会让检索延迟飙到数秒。

**方案：**
```python
# embeddings/scheduler.py
class PriorityEmbeddingQueue:
    """优先级队列：检索请求（高优先级）插队，索引请求（低优先级）分批。"""
    
    async def embed_query_priority(self, text: str) -> list[float]:
        """高优先级：立即执行，batch_size=1"""
        
    async def embed_documents_batch(self, texts: list[str]) -> list[list[float]]:
        """低优先级：等待凑满 batch 或超时（如 100ms）"""
```

**配置：**
```env
KNOWMCP_EMBEDDING__QUERY_BATCH_SIZE=4       # 检索小批量
KNOWMCP_EMBEDDING__INDEX_BATCH_SIZE=32      # 索引大批量
KNOWMCP_EMBEDDING__QUEUE_TIMEOUT_MS=100     # 批量等待超时
```

**预计效果：** 索引期间检索延迟从秒级 → 200ms 内

**工作量：** 2-3 天

---

### 3. 索引与检索模型分离
**方案：** 启动两个模型实例，各自独立线程池。

```python
# config.py 新增配置
class EmbeddingSettings:
    dual_instance: bool = False  # 是否启用双实例（额外占用 2GB 内存）
    query_num_threads: int = 2   # 检索实例线程数（少而快）
    index_num_threads: int = 6   # 索引实例线程数（多而慢）
```

**预计效果：** 完全隔离，检索不受索引影响

**代价：** 内存占用翻倍（~4.6GB）

**工作量：** 1-2 天

---

## 🟠 P1：显著提升

### 4. ONNX Runtime + 量化（预计提速 2-4x）
**转换模型：**
```bash
pip install optimum onnx onnxruntime
optimum-cli export onnx --model BAAI/bge-m3 --optimize O3 bge-m3-onnx/

# 或量化版（int8，~4x faster）
optimum-cli export onnx --model BAAI/bge-m3 --optimize O3 \
    --quantize --task feature-extraction bge-m3-onnx-int8/
```

**配置：**
```env
KNOWMCP_EMBEDDING__PROVIDER=onnx-bge-m3
KNOWMCP_EMBEDDING__MODEL_NAME=./models/bge-m3-onnx-int8
```

**注意事项：**
- ONNX 转换可能丢失 sparse 支持（需验证）
- 向量需与现有索引完全一致（需测试）
- 首次转换需 GPU 或较长时间

**预计效果：** 130 块索引从 69s → 20-30s

**工作量：** 3-5 天（含验证向量一致性）

---

### 5. 流式索引（边解析边 embedding）
**现状：** `_build_works()` 先解析整个目录的所有文件到内存，再统一 embedding。

**方案：**
```python
# indexing/pipeline.py
async def _stream_index(self, works: Iterator[_FileWork]):
    """生产者-消费者模式：边解析边写入"""
    queue = asyncio.Queue(maxsize=100)
    
    # 生产者：解析线程
    async def parse_worker():
        for work in works:
            chunks = self._build_chunks(work)
            await queue.put((work, chunks))
    
    # 消费者：embedding + upsert
    async def embed_worker():
        while True:
            work, chunks = await queue.get()
            await self._embed_and_upsert_file(work, chunks)
            self._state.record(...)  # 立即持久化
```

**预计效果：**
- 内存峰值降低 50-70%
- 失败可恢复（已写入部分不丢失）
- 可实时上报进度

**工作量：** 3-4 天

---

### 6. 切换到远程 Qdrant（>10k chunks）—— ✅ 已被 SQLite 向量库取代（2026-10-12）

> 实测瓶颈不在"暴力扫描"本身，而在 qdrant-client 内嵌模式的 Python 实现：
> 10 万块时内嵌 Qdrant 检索约 519ms，同样的向量用 numpy 矩阵乘法约 9ms。
> 现在默认后端是 `vectorstore/sqlite_store.py`（SQLite 持久化 + numpy 精确检索），
> 50 万块以内不需要额外服务。以下远程 Qdrant 方案只在需要多进程共享或更大规模时使用，
> 配置时要加 `KNOWMCP_STORE__BACKEND=qdrant`。详见 `1012工作.md`。

**原现状：** 内嵌 Qdrant 在 >10k 点时是 O(N) 暴力扫描。

**方案：**
```bash
docker run -p 6333:6333 -v ./qdrant_storage:/qdrant/storage qdrant/qdrant
```

```env
KNOWMCP_STORE__BACKEND=qdrant
KNOWMCP_QDRANT__PATH=                        # 留空
KNOWMCP_QDRANT__URL=http://localhost:6333    # 使用 Docker
```

**预计效果：**
- 支持 HNSW 索引（检索从 O(N) → O(log N)）
- 支持 payload 索引（过滤快 10-100x）
- 并发写入无锁

**工作量：** 0.5 天（配置 + 文档）

---

## 🟡 P2：锦上添花

### 7. 更小的模型
**候选：**
- `BAAI/bge-small-zh-v1.5`（512 维，~1/3 大小，速度提升 2-3x）
- `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`（384 维）

**配置：**
```env
KNOWMCP_EMBEDDING__MODEL_NAME=BAAI/bge-small-zh-v1.5
KNOWMCP_EMBEDDING__DIMENSION=512
```

**代价：** 检索质量略降（需评估）

**工作量：** 0.5 天（跑 eval 对比质量）

---

### 8. Chunk 长度优化
**现状：** `CHUNK_SIZE=1200` 字符 ≈ 800-1200 token。

**建议：**
```env
KNOWMCP_INDEXING__CHUNK_SIZE=800    # CPU 场景减少计算量
KNOWMCP_INDEXING__CHUNK_OVERLAP=100
```

**需验证：** 运行 `scripts/eval_retrieval.py` 确保质量不降

**工作量：** 0.5 天

---

### 9. SQLite WAL 模式
```python
# indexing/state.py
def __init__(self, db_path: Path):
    self._conn = sqlite3.connect(db_path)
    self._conn.execute("PRAGMA journal_mode=WAL")
    self._conn.execute("PRAGMA busy_timeout=5000")
```

**预计效果：** manifest 并发写入提速 20-30%

**工作量：** 0.5 天

---

## 📊 优先级建议

### **内存充足（≥32GB）：**
1. ✅ Hybrid 单次前向（已完成）
2. 索引与检索模型分离（+2GB 内存，检索延迟归零）
3. ONNX Runtime 量化（2-4x 提速）
4. 流式索引（降低峰值内存）

### **内存紧张（16GB）：**
1. ✅ Hybrid 单次前向（已完成）
2. 动态批处理与优先级调度（不增加内存）
3. 更小的模型（-1.5GB 内存，2-3x 提速）
4. ✅ 向量库规模问题（已由默认 SQLite 后端解决，不再需要远程 Qdrant）

### **快速见效（≤1 天）：**
1. ✅ Hybrid 单次前向（已完成）
2. SQLite WAL 模式（0.5 天）
3. Chunk 长度优化（0.5 天）
4. ✅ 向量库提速（SQLite 后端，已完成）

---

## 📈 性能目标

**当前基线（16 核 CPU + BGE-M3）：**
- Dense 检索：50-80ms
- Hybrid 检索：~~150-200ms~~ → **80-100ms**（✅ 已优化）
- 索引速度：130 块 / 69s ≈ 1.88 块/秒

**优化后目标（应用 P0+P1）：**
- Dense 检索：50-80ms（不变）
- Hybrid 检索：80-100ms（✅ 已达成）
- 索引速度：5-10 块/秒（ONNX + 流式）
- 索引期间检索：< 200ms（优先级队列）
- 支持规模：✅ 10 万块检索约 9ms（默认 SQLite 后端，无需远程 Qdrant；50 万块以上再考虑远程 Qdrant）
