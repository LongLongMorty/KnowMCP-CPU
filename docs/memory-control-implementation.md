# 内存峰值控制实现说明

## 目标

在 i5+16GB 环境下防止索引时 OOM，确保系统保持响应。

## 已完成的改动

### 1. psutil 依赖

- `pyproject.toml`: 作为**核心依赖**加入（`dependencies`），并同步进 `requirements.txt` / `requirements-package.txt`
- 说明：用于监控系统内存占用。缺失时代码仍可运行（内存守卫自动禁用并告警一次），但交付包已内置，正常安装即可用

### 2. 新增内存守卫模块

- `src/knowmcp/indexing/memory_guard.py`: `check_memory(threshold_percent, context)` 函数
- 作用：检查系统内存占用（`psutil.virtual_memory().percent`），超过阈值抛 `MemoryError`
- 导入失败：若 psutil 不可用，直接返回（不影响运行）

### 3. Pipeline 集成

- `src/knowmcp/indexing/pipeline.py`:
  - 导入 `from .memory_guard import check_memory`
  - 在 `_index_path` 的每个窗口开始前调用：
    ```python
    for window in self._candidate_windows(candidates):
        check_memory(
            self._settings.indexing.memory_threshold_percent,
            context=f"Before parsing window of {len(window)} file(s)",
        )
        # ... 解析 + embedding
    ```

### 4. 配置项

- `src/knowmcp/config.py` `IndexingSettings`:
  - 新增 `memory_threshold_percent: float = 85.0` (%)
  - 注释：i5+16GB 环境下防止 OOM；设为 0 禁用检查

- `.env.example`:
  - 新增 `KNOWMCP_INDEXING__MEMORY_THRESHOLD_PERCENT=85` 配置说明
  - 说明窗口开始前检查，超过阈值拒绝批，需 psutil

## 测试

### 基准测试（workers=4 vs workers=2）

```bash
# Baseline (workers=4, OCR off): 320 chunks, 9 files
peak tree RSS : 1245 MB   (parent + 4 children peak)
CPU% (system) : avg 37%

# Reduced (workers=2, OCR off): 320 chunks, 9 files
peak tree RSS : 1014 MB   (parent + 2 children peak)
CPU% (system) : avg 31%
```

降低 workers 从 4 → 2 可减少约 230MB 峰值内存（-18%），CPU 仍有余地（31%）。

### 守卫触发测试

```bash
# 设 threshold=1% (强制拒绝)
PASS: Memory guard rejected as expected
  Error: Before parsing window of 9 file(s): Memory usage 47.0% > 1% threshold
```

## 建议配置（i5+16GB 环境）

```env
# 降低并发度，减少峰值内存
KNOWMCP_INDEXING__MAX_WORKERS=2

# 限制单文件最大分块数（单文件峰值内存与此成正比）
KNOWMCP_INDEXING__MAX_CHUNKS_PER_FILE=10000

# 启用内存守卫
KNOWMCP_INDEXING__MEMORY_THRESHOLD_PERCENT=85

# 可选：降低最大文件大小
KNOWMCP_INDEXING__MAX_FILE_BYTES=52428800  # 50MB
```

## 当前默认值（代码中）

保持原有默认值不变（兼容 24核/32GB 开发机），通过 `.env` 或环境变量调优：

- `max_workers = 4`
- `max_chunks_per_file = 20000`
- `memory_threshold_percent = 85` (新增)
- `max_scan_entries = 200000`

## 已知限制

### 2026-10-16 默认分块评测补充

默认分块现为 480/166 字符；dense sentence-transformers 在主服务进程复用模型 tokenizer，仅对超限块二次切分，不在解析子进程内另加载 tokenizer。408 全量评测由 2463 增至 3499 块（+42.1%），但不能据此推算进程内存同比增加。

本轮新方案进程树峰值 RSS 约 2.03GB，建库时向量矩阵预留 4096 行、稠密数组 8MiB；另有模型、解析进程、文本及缓存开销。tokenizer 检查累计 0.95 秒。此为本机单次观测，不是 i5/16GB 的硬上限；详细条件见 [全量报告](token-guard-benchmark-2026-10-16.md)。

### 仍存边界

1. **窗口内不流式**：单个窗口内仍然是"所有文件解析完 → 所有 chunks embed 完"，不是逐文件写入。
   当前 `_store_works` 已逐文件写入，但 `_build_works` 的并行解析仍会在内存里积累所有文件的 chunks。
   
2. **向量库全量在内存**：SQLite 后端的 `_Matrix` 把每个 collection 的所有向量都加载到 numpy 矩阵里。
   10万块约 400MB（1024维），50万块约 2GB。超大规模需切换远程 Qdrant。

3. **检查时机**：只在窗口开始前检查，窗口执行中途不会中断（避免半途而废）。

## 后续优化方向（暂缓）

1. **单文件分块流式化**：`_build_chunks` 改为生成器，embedding 分批后立即写入，不积累全部 chunks
2. **向量库分页加载**：SQLite 后端支持 mmap 或按需加载，不全量驻留内存
3. **自适应降级**：内存接近阈值时自动降低 workers 和 batch_size
