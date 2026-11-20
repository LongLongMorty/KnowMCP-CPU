# CPU RAG 优化方案对比

**项目**：KnowMCP（纯 CPU 本地 MCP 知识库）  
**语料**：`data/complex_documents`（5 类、221 PDF、313MB）  
**硬件**：11 代 i5 + 16G 内存  
**目标**：提升整体检索质量（建库时间可久，查询可用即可）

---

## 方案总览

| 方案 | 核心改动 | 预期质量提升 | 预期延迟 | 实施复杂度 | 推荐优先级 |
|------|---------|-------------|---------|-----------|-----------|
| **A. 配置优化（推荐）** | 启用 ONNX INT8 cross-encoder + keyword | **+6-8pp** | +1.1s/查询 | 低（仅配置） | ⭐⭐⭐ |
| **B. 检索策略增强** | Agent 查询拆分 + 表格上下文 | **+10-15pp** | +多次查询 | 中（需 Agent 层） | ⭐⭐ |
| **C. 索引重建** | 文档身份嵌入 + 表格专用分块 | **+5-10pp** | 无变化 | 高（重建索引） | ⭐ |

**结论**：推荐先执行 **方案 A**（配置优化），验证效果后再考虑 B 或 C。

---

## 方案 A：配置优化（推荐）

### 核心改动

1. **启用 ONNX INT8 cross-encoder 重排**：
   ```env
   KNOWMCP_RERANK__PROVIDER=cross-encoder
   KNOWMCP_RERANK__MODEL_NAME=models/bge-reranker-base/onnx/model.int8.onnx
   KNOWMCP_RERANK__CANDIDATE_MULTIPLIER=2  # 候选数 10 而非 20
   ```

2. **启用 FTS5 keyword hybrid**（仅用于初始召回，不做重排融合）：
   ```env
   KNOWMCP_STORE__KEYWORD_SEARCH=true
   ```

3. **调整查询预算**（降低 Reader 压力）：
   ```env
   KNOWMCP_RETRIEVAL__MAX_RESPONSE_CHARS=8000  # 从 12000 降低
   ```

### 证据支持

**已验证的效果**（complex-pdf 评测）：
- **blind-v2**（40 题/140 选项）：
  - 选项 macro-F1：96.4% → **97.2%**（+0.8pp）
  - 答案 exact：34/40（85.0%）→ **35/40（87.5%）**
  - 答案 micro-F1：96.1% → **96.8%**（+0.7pp）

- **parity**（40 题/128 选项）：
  - 选项 accuracy：72.7% → **81.3%**（+8.6pp）
  - 选项 macro-F1：80.8% → **85.5%**（+4.7pp）
  - 答案 exact：14/30 → **16/30（53.3%）**

- **keyword + CE vs 默认 lexical**（parity）：
  - 选项 accuracy：81.3% → **86.7%**（+5.4pp）
  - 答案 exact：16/30 → **21/30（70.0%）**

**延迟**：
- ONNX INT8：约 **1.1 秒/检索调用**（vs lexical 的 ~50ms）
- 可接受：单题 4 选项 × 8 预算 = 约 8-10 秒（不含 Reader）

**模型文件**：
- `models/bge-reranker-base/onnx/model.int8.onnx`（266MB）
- 需提前准备（从 PyTorch 量化，或使用已有 ONNX 模型）

### 改动范围

**仅配置修改**，无需改代码：
- ✅ `cross_encoder.py` 已支持 ONNX（检查 `onnxruntime` 依赖）
- ✅ `sqlite_store.py` 已支持 keyword_search（FTS5）
- ⚠️ 需确认 `models/bge-reranker-base/onnx/model.int8.onnx` 存在

### 实施步骤

1. **准备 ONNX 模型**（如果不存在）：
   ```python
   # 从 PyTorch 转换并量化
   python scripts/export_onnx.py \
       --model BAAI/bge-reranker-base \
       --output models/bge-reranker-base/onnx/model.onnx \
       --quantize int8
   ```

2. **修改 `.env`**（3 行配置）

3. **重启服务**（无需重建索引）

4. **验证延迟**：
   ```bash
   python scripts/eval_retrieval.py \
       --corpus data/complex_documents \
       --queries <test_queries.json> \
       --measure-latency
   ```

### 风险与限制

**风险**：
- ⚠️ 延迟增加约 20 倍（50ms → 1.1s），但仍可接受（<2s）
- ⚠️ keyword 召回可能引入噪声（complex-pdf 中已验证为净收益）

**限制**：
- ❌ 不解决"表格块缺公司名"问题（需方案 C）
- ❌ 不解决"多公司多指标混淆"问题（需方案 B）

**退出策略**：
- 若延迟不可接受：关闭 `RERANK__PROVIDER=lexical`
- 若质量下降：关闭 `KEYWORD_SEARCH=false`

### 预期收益

**保守估计**（基于 parity 结果）：
- 选项 accuracy：+5-8pp
- 答案 exact：+5-10pp
- 查询延迟：+1 秒

**适用场景**：
- ✅ 复杂 PDF（合同、保险、财报、法规）
- ✅ 多文档多条款查询
- ❌ 简单 Markdown/代码检索（可能过杀）

---

## 方案 B：检索策略增强

### 核心改动

1. **Agent 查询拆分策略**（财务报告类）：
   - 识别查询中的（公司，年份，指标）
   - 按组合生成多次查询，每次带 `path_prefix` 过滤
   - 查询模板：`{year}年年度报告 主要会计数据 {metric}`

2. **表格上下文注入**（索引时）：
   - 检测表格块（通过 OCR layout 或启发式）
   - 为表格块注入文档身份前缀：`[{company} {year}年报告] {original_text}`
   - 重新 embedding（增量更新，不全量重建）

3. **动态候选数调整**：
   - 多公司/多指标查询：`candidate_multiplier=4`（20 条）
   - 单文档查询：`candidate_multiplier=2`（10 条）

### 证据支持

**财务报告检索策略**（financial-agent-strategy）：
- 15/16 锚点命中（vs 题干单次 0/16）
- 22 次查询合计约 812ms（暖机后）
- generic 模板最有效（12/14 vs company 的 3/14）

**五类汇总**（题干 vs 逐事实）：
- 题干单次：46/257（17.9%）
- 逐事实查询：221/257（86.0%）

### 改动范围

**需改动 Agent 层**（MCP 工具不变）：
- ⚠️ 查询拆分逻辑（需实现 query parser）
- ⚠️ 多次检索结果合并（去重 + 排序）
- ⚠️ 表格上下文注入（需修改 `indexing/pipeline.py`）

### 实施步骤

1. **实现查询拆分器**：
   ```python
   # 新增 src/knowmcp/services/query_splitter.py
   def split_financial_query(query: str) -> list[dict]:
       # 识别公司名、年份、指标
       # 返回 [(company, year, metric, template), ...]
   ```

2. **修改 `retrieval.py`**：
   ```python
   def search_with_strategy(collection, query, ...):
       if is_financial_query(query):
           sub_queries = split_financial_query(query)
           results = []
           for sq in sub_queries:
               results.extend(search(
                   collection, sq['query'],
                   search_filter=SearchFilter(path_prefix=sq['path'])
               ))
           return deduplicate_and_rerank(results)
       return search(collection, query, ...)
   ```

3. **增量更新表格上下文**：
   ```python
   # 对现有 complex_documents 集合
   python scripts/inject_table_context.py \
       --collection complex_documents \
       --incremental
   ```

### 风险与限制

**风险**：
- ⚠️ 查询拆分误判（把非财务查询错误拆分）
- ⚠️ 多次查询累积延迟（22 次 × 1.1s ≈ 24 秒）
- ⚠️ 表格检测假阳性（把普通文本误判为表格）

**限制**：
- ❌ 只适用于结构化查询（财务、合同条款）
- ❌ 需要领域知识（公司名列表、指标词典）
- ❌ 增量更新需谨慎（避免重复注入）

**退出策略**：
- 若延迟过高：限制最大查询次数（如 5 次）
- 若误判过多：添加白名单（仅对已知财报集合启用）

### 预期收益

**保守估计**：
- 财务报告类：+10-15pp（基于 0/16 → 15/16）
- 其他类别：持平或略降（误判成本）

---

## 方案 C：索引重建（不推荐优先）

### 核心改动

1. **文档身份嵌入**：
   - 每个 chunk 的 embedding 输入添加文档上下文：
     ```text
     [文档] {company} {year}年{report_type}
     [章节] {breadcrumb}
     [页] {page_number}
     {original_chunk_text}
     ```
   - 存储/返回仍是原始 text，不把 header 拼进 Reader

2. **表格专用分块策略**：
   - 表格行级索引：每行一个 chunk，携带表头 + 列标题
   - 元数据增强：`is_table=true`、`table_headers=[...]`、`row_index=N`

3. **报告元数据自动识别**：
   - 扩展 `reports.py`：从 PDF 元数据/封面提取公司名、财年、报告类型
   - 存入 `metadata.company`、`metadata.year`、`metadata.report_type`

### 证据支持

**contextual-retrieval 实验**（已否定但有局部收益）：
- dev_tune：91.1%/91.5%（12/14）vs 原 89.3%/90.8%（11/14）
- **但 parity 回归**：78.9%/81.9%（15/30）vs 原 81.3%/85.5%（16/30）
- 原因：章节 breadcrumb 质量不足（PDF 字号启发式不稳定）

**改进方向**：
- ✅ 保留文档身份（公司名+年份）
- ❌ 放弃章节 breadcrumb（噪声来源）
- ✅ 针对表格块特化处理

### 改动范围

**需重建索引**：
- ⚠️ 修改 `indexing/pipeline.py`：添加文档身份前缀逻辑
- ⚠️ 修改 `parsers/document.py`：表格行级切分
- ⚠️ 扩展 `reports.py`：自动元数据提取
- ⚠️ 重新 embedding 全部 complex_documents（约 30-60 分钟）

### 实施步骤

1. **实现文档身份提取器**：
   ```python
   # 新增 src/knowmcp/services/doc_identity.py
   def extract_identity(pdf_path: Path) -> dict:
       # 从 PDF 元数据/封面提取
       return {'company': '比亚迪', 'year': 2024, 'type': '年报'}
   ```

2. **修改分块逻辑**（表格特化）：
   ```python
   # 修改 parsers/document.py
   if is_table_page(page):
       # 按行切分，每行重复表头
       for row in extract_table_rows(page):
           yield TextBlock(
               text=f"{table_header}\n{row}",
               metadata={'is_table': True, 'row_index': i}
           )
   ```

3. **添加文档身份前缀**：
   ```python
   # 修改 indexing/pipeline.py:_build_chunks
   identity = extract_identity(file_path)
   prefix = f"[{identity['company']} {identity['year']}年{identity['type']}] "
   for chunk in chunks:
       chunk.embedding_input = prefix + chunk.text  # 仅用于 embedding
       chunk.text = chunk.text  # 存储/返回原文
   ```

4. **重建索引**：
   ```bash
   python scripts/rebuild_collection.py \
       --collection complex_documents \
       --data-dir data/complex_documents \
       --force
   ```

### 风险与限制

**风险**：
- ⚠️ 重建耗时长（313MB 语料约 30-60 分钟）
- ⚠️ 元数据提取失败回退（文件名兜底）
- ⚠️ 表格检测误判（把普通段落当表格）

**限制**：
- ❌ contextual-retrieval 在 parity 上回归过（需谨慎验证）
- ❌ 表格行级索引会显著增加块数（可能 +30-50%）
- ❌ 不解决"多公司混淆"问题（需方案 B）

**退出策略**：
- 若质量下降：回滚到原索引（保留备份）
- 若块数过多：调整表格行合并策略（2-3 行一块）

### 预期收益

**保守估计**（基于 contextual-retrieval 的 dev_tune 结果）：
- 选项 accuracy：+2-5pp（去除章节噪声后）
- 财务报告类：+5-10pp（公司名/年份前缀）
- 表格检索：+10-15pp（行级索引）

**但需验证**：parity 上是否仍会回归

---

## 方案对比总结

| 维度 | 方案 A | 方案 B | 方案 C |
|------|--------|--------|--------|
| **实施难度** | ⭐（仅配置） | ⭐⭐⭐（需 Agent 层） | ⭐⭐⭐⭐（需重建索引） |
| **开发时间** | <1 小时 | 1-2 天 | 2-3 天 |
| **质量提升** | +6-8pp | +10-15pp | +5-10pp（有回归风险） |
| **延迟影响** | +1.1s/查询 | +多次查询 | 无变化 |
| **可回退性** | ✅ 配置即可 | ✅ 条件开关 | ❌ 需保留备份 |
| **适用场景** | 全类别 | 财务报告 | 全类别 |
| **验证状态** | ✅ 已在 blind-v2 验证 | ✅ 已在 3 题验证 | ⚠️ parity 有回归 |

---

## 推荐实施路径

### 阶段 1：快速验证（1 天）

1. **执行方案 A**（配置优化）：
   - 准备 ONNX INT8 模型（或检查是否已存在）
   - 修改 `.env`（3 行配置）
   - 在 `data/complex_documents` 上运行评测
   - 对比 blind-v2/parity 基线

2. **评估标准**：
   - ✅ 选项 macro-F1 提升 ≥5pp
   - ✅ 查询延迟 ≤2 秒
   - ✅ 无明显类别回归

### 阶段 2：增强优化（可选，1-2 周）

若方案 A 验证通过，根据剩余瓶颈选择：

- **若财务报告类仍不足**：执行方案 B（查询拆分）
- **若表格检索仍弱**：执行方案 C（索引重建）
- **若整体已满意**：保持方案 A，不再迭代

### 阶段 3：生产部署（1 天）

1. **性能测试**：
   - 建库时间：complex_documents 完整重建
   - 查询延迟：p50/p95/p99
   - 内存峰值：`psutil` 监控

2. **文档更新**：
   - 更新 `docs/PERFORMANCE.md`（新基线）
   - 更新 `README.md`（配置说明）

---

## 未覆盖的改进方向

以下方向在 complex-pdf 实验中已被否定，**不推荐继续尝试**：

1. ❌ **FTS5 关键词等权融合**：召回提升但 Reader 下降
2. ❌ **邻页预扩展**：与 E4 重叠，无额外收益
3. ❌ **纯 cross-encoder（不加 keyword）**：dev_tune 退化
4. ❌ **动态 page parent**：证据覆盖无变化，指标下降
5. ❌ **跨页 bridge chunk**：触发条件过严，命中率低

**可能值得探索的方向**（需新实验验证）：

1. ❓ **加权 RRF**（dense 与 keyword 不等权）
2. ❓ **条件化 cross-encoder**（仅对 facts/数字查询启用）
3. ❓ **表格感知分块**（OCR layout 引导，而非启发式）
4. ❓ **文档级路由**（先识别目标报告，再在子集内检索）

---

## 人工检查点 ✋

**请确认是否继续进入 Plan 阶段**：

1. **是否认可方案 A（配置优化）** 作为首选方案？
2. **ONNX INT8 模型文件是否已存在**？
   - 检查路径：`models/bge-reranker-base/onnx/model.int8.onnx`
   - 若不存在，是否需要我提供转换脚本？
3. **是否需要先在小规模样本上验证**（如单个类别）再全量部署？
4. **是否需要我补充方案 B 或 C 的详细实施计划**？

**请回答以上问题，或直接告知"进入 Plan 阶段"。**
   