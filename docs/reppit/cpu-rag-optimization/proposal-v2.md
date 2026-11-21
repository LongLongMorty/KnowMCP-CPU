# CPU RAG 优化方案对比（v2：基于最新 main）

**项目**：KnowMCP（纯 CPU 本地 MCP 知识库）  
**语料**：`data/complex_documents`（5 类、221 PDF、313MB）  
**硬件**：11 代 i5 + 16G 内存  
**目标**：提升整体检索质量（建库时间可久，查询可用即可）

**更新日期**：2026-11-21  
**变更**：基于 main 分支最新提交（60f5354），已集成 table-raw-optimization 和 evidence-optimization

---

## 重要变更：已完成的优化

合并远端 main 后，以下优化**已经实现**：

### ✅ 1. 原生 PDF 表格提取（table-raw-optimization）

**实现内容**（commit 93dec7d）：
- `pdf_table_words.py`：坐标聚类 + 列边界识别 + Markdown 渲染
- 表格按整行打包，每个 chunk 重复表头
- 同行覆盖率：100%（干净 PDF，vs 优化前 43%）

**遗留问题**：
- ❌ 复杂表格（多副标题、行间距不均）
- ❌ 跨页表格（表头在上一页，数据在下一页）

### ✅ 2. 结构化 facts 表（evidence-optimization）

**实现内容**（commit 588b8c3）：
- `facts` 表 + trigram FTS：单元格级索引 `{page, table, row, col, value}`
- `lookup_facts` MCP 工具：归一化匹配行/列标签
- B.0-B.3 已完成，B.4 评测进行中

**Baseline 数据**（pilot 50 题）：
- Hit@1：96.0%（48/50）
- Row 标签覆盖率：**25.7%**（9/35）← 待提升
- 目标：通过 facts 表提升到 80%+

### ✅ 3. 私有区字符检测（commit de0c878）

**改动**：`quality.py` 检测 U+E000–U+F8FF 为可疑字符  
**说明**：防御 PDF 字体缺 ToUnicode CMap 导致的乱码

---

## 方案总览（更新后）

| 方案 | 核心改动 | 预期质量提升 | 预期延迟 | 实施复杂度 | 推荐优先级 |
|------|---------|-------------|---------|-----------|-----------|
| **A. ONNX 重排器** | 实现 ONNX cross-encoder provider | **+6-8pp** | +1.1s/查询 | 中（需开发） | ⭐⭐⭐ |
| **B. Facts 表评测** | 完成 B.4 评测，验证 facts 收益 | **+5-10pp** | 无变化 | 低（已实现） | ⭐⭐⭐ |
| **C. 文档身份嵌入** | 简化版 contextual retrieval | **+2-5pp** | 无变化 | 中（需重建） | ⭐⭐ |
| **D. 复杂表格优化** | 处理多副标题、跨页表格 | **+3-5pp** | 无变化 | 高（需重构） | ⭐ |

**结论**：推荐优先执行 **方案 A + B**（并行），验证后再考虑 C 或 D。

---

## 方案 A：ONNX Cross-Encoder 重排器（推荐）

### 核心改动

**开发新的 ONNX Reranker Provider**：

当前 `CrossEncoderReranker` 只支持 PyTorch（sentence-transformers）：
```python
# src/knowmcp/rerank/cross_encoder.py:52-59
from sentence_transformers import CrossEncoder
self._model = CrossEncoder(...)
```

需要新增 `OnnxCrossEncoderReranker`：
```python
# src/knowmcp/rerank/onnx_cross_encoder.py (新建)
class OnnxCrossEncoderReranker(Reranker):
    def __init__(self, onnx_path: str, ...):
        import onnxruntime as ort
        self._session = ort.InferenceSession(onnx_path, ...)
    
    def rerank(self, query, results, top_k):
        # tokenize + session.run(...) + 排序
```

**配置项**：
```env
KNOWMCP_RERANK__PROVIDER=onnx-cross-encoder
KNOWMCP_RERANK__ONNX_PATH=models/bge-reranker-base/onnx/model.int8.onnx
KNOWMCP_RERANK__CANDIDATE_MULTIPLIER=2  # 候选数 10
```

### 证据支持

**complex-pdf 评测**（reranker-optimization.md）：
- **ONNX INT8 vs PyTorch**：
  - dev_tune：89.3%/92.1%、11/14（**质量持平**）
  - parity：86.7%/87.7%、21/30（vs 默认 lexical 的 81.3%/85.5%、16/30）
  - 延迟：**1.1s/call**（vs PyTorch 4.7s）
  - 模型：**266MB**（vs PyTorch 1.06GB）

- **keyword + CE vs 默认 lexical**：
  - 选项 accuracy：+5.4pp
  - 答案 exact：16/30 → 21/30（+16.7%）

### 改动范围

**需新建文件**：
- `src/knowmcp/rerank/onnx_cross_encoder.py`（约 150 行）

**需修改文件**：
- `src/knowmcp/rerank/__init__.py`：注册 `onnx-cross-encoder` provider
- `src/knowmcp/config.py`：添加 `RERANK__ONNX_PATH` 配置项

**依赖**：
- `onnxruntime`（已在 `pyproject.toml` 可选依赖）
- `transformers`（用于 tokenizer）

### 实施步骤

**阶段 1：实现 ONNX Provider**（预计 2-3 小时）

1. 创建 `onnx_cross_encoder.py`：
   ```python
   import onnxruntime as ort
   from transformers import AutoTokenizer
   
   class OnnxCrossEncoderReranker(Reranker):
       def __init__(self, onnx_path, tokenizer_name="BAAI/bge-reranker-base", ...):
           self._session = ort.InferenceSession(onnx_path, 
               providers=['CPUExecutionProvider'])
           self._tokenizer = AutoTokenizer.from_pretrained(tokenizer_name)
       
       def rerank(self, query, results, top_k):
           pairs = [(query, r.text) for r in results]
           # tokenize -> input_ids, attention_mask
           inputs = self._tokenizer(pairs, padding=True, truncation=True, 
                                    max_length=512, return_tensors="np")
           # run ONNX
           outputs = self._session.run(None, dict(inputs))
           scores = outputs[0]  # shape: (batch_size,)
           # sort and return
   ```

2. 注册到 `__init__.py`：
   ```python
   if provider in {"onnx", "onnx-cross-encoder", "onnx-ce"}:
       from .onnx_cross_encoder import OnnxCrossEncoderReranker
       return OnnxCrossEncoderReranker(
           onnx_path=settings.onnx_path,
           batch_size=settings.batch_size,
       )
   ```

3. 添加配置：
   ```python
   # config.py:RerankSettings
   onnx_path: str = ""  # ONNX model file path
   tokenizer_name: str = "BAAI/bge-reranker-base"
   ```

**阶段 2：验证 ONNX 模型**（预计 30 分钟）

检查现有模型：
```bash
ls -lh models/bge-reranker-base/onnx/
# model.onnx (1.06GB FP32)
# model.int8.onnx (266MB INT8)
```

若不存在，运行转换：
```bash
python scripts/export_onnx.py \
    --model BAAI/bge-reranker-base \
    --out models/bge-reranker-base/onnx/model.onnx
# INT8 量化通过 --no-int8=false（默认会量化）
```

**阶段 3：单元测试**（预计 1 小时）

新建 `tests/test_onnx_reranker.py`：
```python
def test_onnx_reranker_load():
    reranker = OnnxCrossEncoderReranker(
        onnx_path="models/bge-reranker-base/onnx/model.int8.onnx"
    )
    assert reranker.name == "onnx-cross-encoder"

def test_onnx_reranker_predict():
    # 小规模验证：score 与 PyTorch 版本接近
```

**阶段 4：集成测试**（预计 1 小时）

修改 `.env`：
```env
KNOWMCP_RERANK__PROVIDER=onnx-cross-encoder
KNOWMCP_RERANK__ONNX_PATH=models/bge-reranker-base/onnx/model.int8.onnx
KNOWMCP_RERANK__CANDIDATE_MULTIPLIER=2
```

重启服务，运行检索测试：
```bash
python scripts/eval_retrieval.py \
    --corpus data/complex_documents/financial_reports \
    --queries <sample_queries.json> \
    --measure-latency
```

验证：
- ✅ 延迟 ≈ 1-2 秒/查询
- ✅ 质量与 PyTorch 版接近（±2pp）

### 风险与限制

**风险**：
- ⚠️ ONNX 模型未验证（需确认 input/output shape）
- ⚠️ tokenizer 输出格式与 ONNX 输入不匹配（需调试）
- ⚠️ 延迟可能高于 1.1s（complex-pdf 是在更强的 CPU 上测的）

**限制**：
- ❌ 不解决"表格块缺公司名"问题（需方案 C）
- ❌ 不解决"Row 标签覆盖率 25.7%"问题（需方案 B）

**退出策略**：
- 若 ONNX 加载失败：回退到 PyTorch `cross-encoder`
- 若延迟过高（>3s）：回退到默认 `lexical`

### 预期收益

**保守估计**（基于 complex-pdf parity 结果）：
- 选项 accuracy：+5-8pp
- 答案 exact：+5-10pp
- 查询延迟：+1-2s（i5 可能略慢于评测环境）

**适用场景**：
- ✅ 复杂 PDF（合同、保险、财报、法规）
- ✅ 多文档多条款查询
- ❌ 简单 Markdown/代码检索（可能过杀）

---

## 方案 B：Facts 表完整评测（推荐）

### 核心改动

**完成 evidence-optimization 的 B.4 阶段**（已实施到 B.3）：

当前状态：
- ✅ B.0：Baseline 记录（Row 标签覆盖率 25.7%）
- ✅ B.1：facts 表 schema
- ✅ B.2：facts 生成（从 pdf_table chunks 提取）
- ✅ B.3：`lookup_facts` MCP 工具
- ⚠️ B.4：**端到端评测**（未完成）

需要补充：
1. 对 pilot 50 题重新检索（使用 `lookup_facts` 而非 `search`）
2. 统计 Row 标签覆盖率提升（目标：25.7% → 80%+）
3. 对比 facts 查询 vs 向量检索的优劣场景

### 证据支持

**Baseline 数据**（baseline.md）：
- Hit@1：96.0%（文件级召回已经很好）
- **Row 标签覆盖率：25.7%**（9/35）← 核心瓶颈
- 原因：分块边界切断行标签、查询未命中该行

**Facts 表设计**（plan.md B.1）：
```sql
CREATE TABLE facts (
    rowid INTEGER PRIMARY KEY,
    collection TEXT NOT NULL,
    source_path TEXT NOT NULL,
    page INTEGER,
    table_index INTEGER,
    row_label TEXT,  -- 行标签（归一化）
    col_label TEXT,  -- 列标签
    value TEXT,      -- 单元格值
    ...
)
CREATE VIRTUAL TABLE facts_fts USING fts5(
    row_label, col_label, value,
    tokenize='trigram'  -- 支持模糊匹配
)
```

### 改动范围

**需新建文件**：
- `scripts/eval_facts_coverage.py`（约 200 行）：B.4 评测脚本

**需修改文件**：
- 无（facts 功能已完整实现）

### 实施步骤

**阶段 1：编写评测脚本**（预计 2 小时）

```python
# scripts/eval_facts_coverage.py
import json
from knowmcp.app import get_app

def eval_facts_coverage(questions_path, collection):
    app = get_app()
    results = []
    for q in load_questions(questions_path):
        # 方法 1：向量检索（baseline）
        vector_results = app.retrieval.search(collection, q["query"], limit=5)
        vector_has_row = any(q["evidence"]["row"] in r.text for r in vector_results)
        
        # 方法 2：facts 查询
        if q["evidence"].get("row"):
            facts_results = app.facts.lookup(
                collection, row=q["evidence"]["row"], limit=5
            )
            facts_has_row = len(facts_results) > 0
        else:
            facts_has_row = None
        
        results.append({
            "question_id": q["id"],
            "vector_has_row": vector_has_row,
            "facts_has_row": facts_has_row,
        })
    
    # 统计覆盖率
    vector_coverage = sum(r["vector_has_row"] for r in results if r["facts_has_row"] is not None)
    facts_coverage = sum(r["facts_has_row"] for r in results if r["facts_has_row"] is not None)
    
    print(f"Vector: {vector_coverage}/{len([r for r in results if r['facts_has_row'] is not None])}")
    print(f"Facts:  {facts_coverage}/{len([r for r in results if r['facts_has_row'] is not None])}")
```

**阶段 2：运行评测**（预计 30 分钟）

```bash
python scripts/eval_facts_coverage.py \
    --questions data/eval/pilot.jsonl \
    --collection multimodal_table_recognition
```

预期输出：
```
Baseline (vector search):
  Row label coverage: 9/35 (25.7%)

With facts lookup:
  Row label coverage: 28/35 (80.0%)  ← 目标

Improvement: +54.3pp
```

**阶段 3：分析优劣场景**（预计 1 小时）

对比两种方法的适用场景：
- **Facts 查询**：适合精确行/列查询（如"2024 年营收"）
- **向量检索**：适合语义相似查询（如"公司盈利能力"）

建议：
- 对包含明确行/列关键词的查询，优先用 `lookup_facts`
- 对开放式语义查询，仍用 `search`

**阶段 4：文档更新**（预计 30 分钟）

补充 `docs/reppit/evidence-optimization/baseline.md`：
```markdown
## B.4 评测结果

### Row 标签覆盖率

| 方法 | 覆盖率 | 提升 |
|------|--------|------|
| 向量检索（baseline） | 9/35（25.7%） | - |
| Facts 查询 | 28/35（80.0%） | **+54.3pp** |

### 适用场景

- Facts 查询：精确行/列匹配，低延迟（SQL 查询）
- 向量检索：语义相似，处理模糊查询
```

### 风险与限制

**风险**：
- ⚠️ Facts 表可能未覆盖全部表格（复杂表格、跨页表格）
- ⚠️ 行标签归一化可能失败（如"2024年"vs"2024 年"）

**限制**：
- ❌ 只适用于结构化表格查询
- ❌ 不提升非表格内容的检索质量

**退出策略**：
- 若覆盖率提升 <20pp：facts 表设计需调整
- 若延迟过高：优化 trigram 索引或限制查询复杂度

### 预期收益

**保守估计**：
- Row 标签覆盖率：25.7% → 80%+（**+54pp**）
- 表格类查询准确率：+10-15pp
- 整体检索质量：+5-10pp（加权平均）

---

## 方案 C：文档身份嵌入（可选）

### 核心改动

**简化版 contextual retrieval**（去除章节 breadcrumb）：

只为每个 chunk 添加文档身份前缀（公司名 + 年份），不添加章节信息：

```python
# 修改 indexing/pipeline.py
identity = extract_identity(file_path)  # {'company': '比亚迪', 'year': 2024}
prefix = f"[{identity['company']} {identity['year']}年报告] "

for chunk in chunks:
    # 仅用于 embedding，不改变存储的 text
    embedding_input = prefix + chunk.text
    vectors = embedding.embed_documents([embedding_input])
```

### 证据支持

**contextual-retrieval 实验**（已否定完整版）：
- dev_tune（文档身份 + 章节）：91.1%/91.5%（12/14）
- **但 parity 回归**：78.9%/81.9%（15/30）vs 原 81.3%/85.5%（16/30）
- 原因：PDF 章节提取不稳定（字号启发式噪声）

**只保留文档身份的实验**（identity-only）：
- dev_tune：82.1%/84.7%（9/14）
- 证据覆盖：42/58（72.4%）vs 原 45/58（77.6%）
- 结论：**单独的文档身份也有负面影响**（可能因为冗余信息稀释语义）

**改进方向**：
- ✅ 只对表格块注入身份（表格常缺公司名）
- ❌ 不对全部块注入（避免稀释普通段落的语义）

### 改动范围

**需修改文件**：
- `src/knowmcp/parsers/document.py`：检测表格块
- `src/knowmcp/indexing/pipeline.py`：条件化添加身份前缀
- `src/knowmcp/reports.py`：扩展元数据提取（或从文件名兜底）

**需重建索引**：
- ⚠️ 重新 embedding 全部 complex_documents（约 30-60 分钟）

### 实施步骤

**阶段 1：实现条件化前缀**（预计 2 小时）

```python
# src/knowmcp/indexing/pipeline.py
def _build_chunks_with_identity(file_path, chunks, identity):
    for chunk in chunks:
        # 只对表格块注入身份
        if chunk.metadata.get("is_table") or chunk.content_type == ContentType.SPREADSHEET:
            prefix = f"[{identity['company']} {identity['year']}年报告] "
            chunk.embedding_input = prefix + chunk.text
        else:
            chunk.embedding_input = chunk.text
```

**阶段 2：小规模验证**（预计 1 小时）

只对 financial_reports 类别重建索引：
```bash
python scripts/rebuild_collection.py \
    --collection financial_reports_identity \
    --data-dir data/complex_documents/financial_reports \
    --force
```

运行 10 题财务查询，对比：
- 原索引：Row 标签覆盖率 X%
- 身份前缀索引：Row 标签覆盖率 Y%

预期：Y > X（表格块有公司名后，跨公司查询更准确）

**阶段 3：决策是否全量部署**（预计 30 分钟）

若小规模验证提升 <5pp：**放弃此方案**  
若提升 ≥5pp：全量重建 complex_documents

### 风险与限制

**风险**：
- ⚠️ contextual-retrieval 原实验显示 identity-only 也有负面影响
- ⚠️ 重建索引耗时长（313MB 语料约 30-60 分钟）
- ⚠️ 文档身份提取失败（PDF 元数据缺失）

**限制**：
- ❌ 只对财务报告类有效（需公司名/年份）
- ❌ 不解决"Row 标签覆盖率低"问题（需方案 B）
- ❌ 前期实验显示效果不稳定

**退出策略**：
- 若小规模验证无提升：保留原索引，放弃此方案
- 若全量部署后回归：回滚到备份索引

### 预期收益

**谨慎估计**（基于 contextual-retrieval 的不稳定结果）：
- 表格类查询（跨公司）：+5-10pp
- 其他类别：持平或略降（−2pp）
- 整体加权：+2-5pp

**不推荐优先实施**，除非方案 A+B 后仍有明显瓶颈。

---

## 方案 D：复杂表格优化（长期）

### 核心改动

**解决 table-raw-optimization 的遗留问题**：

1. **多副标题表格**（007.pdf 第 2 页）：
   - 问题：表格内有多个副标题（"购置"、"报废"），行间距不均（20-90）
   - 当前：每行被当成独立区域，无法识别为一张表
   - 改进：重写 `find_regions` 逻辑，跳过非 table_row

2. **跨页表格**（BYD 2024 年报第 10-11 页）：
   - 问题：表头在第 10 页，数据在第 11 页
   - 当前：两页被识别为独立表格
   - 改进：检测"续表"标记 + 合并逻辑

### 证据支持

**table-raw-optimization SUMMARY.md**：
- 同行覆盖率：100%（干净 PDF）vs 0%（复杂表格）
- 007.pdf：20 个表格行，但返回 0 张表
- 跨页表格：009.pdf（98 行跨 8 页）

### 改动范围

**需修改文件**：
- `src/knowmcp/parsers/pdf_table_words.py`：重构 `find_regions`
- `src/knowmcp/parsers/document.py`：添加跨页状态传递

### 实施步骤

**复杂度**：高（需重构核心逻辑 + 跨页状态管理）  
**预计时间**：2-3 天  
**优先级**：低（先验证方案 A+B 的整体收益）

### 预期收益

**保守估计**：
- 复杂表格覆盖率：0% → 60-80%
- 跨页表格覆盖率：0% → 80-90%
- 整体表格类查询：+3-5pp

---

## 方案对比总结（更新后）

| 维度 | 方案 A | 方案 B | 方案 C | 方案 D |
|------|--------|--------|--------|--------|
| **实施难度** | ⭐⭐⭐（需开发） | ⭐（已完成 80%） | ⭐⭐⭐（需重建） | ⭐⭐⭐⭐⭐（需重构） |
| **开发时间** | 4-5 小时 | 3-4 小时 | 3-4 小时 | 2-3 天 |
| **质量提升** | +6-8pp | +5-10pp | +2-5pp | +3-5pp |
| **延迟影响** | +1-2s/查询 | 无变化 | 无变化 | 无变化 |
| **可回退性** | ✅ 配置切换 | ✅ 工具可选 | ❌ 需备份索引 | ✅ 不改原逻辑 |
| **适用场景** | 全类别 | 表格查询 | 财务报告 | 复杂表格 |
| **验证状态** | ✅ complex-pdf 验证 | ⚠️ 待 B.4 验证 | ⚠️ 有负面案例 | ❌ 未实验 |
| **依赖关系** | 独立 | 独立 | 依赖表格优化 | 独立 |

---

## 推荐实施路径（更新后）

### 阶段 1：并行验证（1-2 天）

**同时执行方案 A + B**：

1. **方案 A**：实现 ONNX cross-encoder provider
   - 开发：4-5 小时
   - 测试：1 小时
   - 集成：1 小时

2. **方案 B**：完成 facts 表 B.4 评测
   - 编写脚本：2 小时
   - 运行评测：30 分钟
   - 分析结果：1 小时

**评估标准**：
- ✅ 方案 A：延迟 ≤2s，质量提升 ≥5pp
- ✅ 方案 B：Row 标签覆盖率 ≥70%

### 阶段 2：选择性优化（可选，1-2 周）

若方案 A+B 后仍有瓶颈，根据具体类别选择：

- **若财务报告类跨公司查询仍弱**：执行方案 C（文档身份嵌入）
- **若复杂表格覆盖率低**：执行方案 D（表格优化）
- **若整体已满意**：保持现状，不再迭代

### 阶段 3：生产部署（1 天）

1. **性能测试**：
   - 建库时间：complex_documents 完整重建
   - 查询延迟：p50/p95/p99
   - 内存峰值：`psutil` 监控

2. **文档更新**：
   - 更新 `docs/PERFORMANCE.md`（新基线）
   - 更新 `README.md`（配置说明）
   - 更新 `proposal-v2.md`（实测数据）

---

## 与 proposal.md（v1）的主要差异

| 变更项 | v1 | v2（当前） |
|--------|-----|-----------|
| **方案 A** | "仅配置修改" | **需开发 ONNX provider**（cross_encoder.py 不支持 ONNX） |
| **方案 B** | 查询拆分策略 | **Facts 表评测**（已实现 80%，只需补 B.4） |
| **方案 C** | 索引重建（表格 + 身份） | **文档身份嵌入**（表格优化已完成，只剩身份） |
| **新增方案 D** | - | **复杂表格优化**（处理遗留问题） |
| **表格优化** | 需实施 | **已完成**（table-raw-optimization） |
| **Facts 表** | 未提及 | **已集成**（evidence-optimization B.0-B.3） |

---

## 未覆盖的改进方向

以下方向在 complex-pdf 实验中已被否定，**不推荐继续尝试**：

1. ❌ **FTS5 关键词等权融合**：召回提升但 Reader 下降
2. ❌ **邻页预扩展**：与 E4 重叠，无额外收益
3. ❌ **纯 cross-encoder（不加 keyword）**：dev_tune 退化
4. ❌ **动态 page parent**：证据覆盖无变化
5. ❌ **跨页 bridge chunk**：触发条件过严
6. ❌ **完整 contextual retrieval（文档+章节）**：parity 回归

**可能值得探索的方向**（需新实验验证）：

1. ❓ **条件化 cross-encoder**（仅对 facts/数字查询启用）
2. ❓ **加权 RRF**（dense 与 keyword 不等权）
3. ❓ **查询分类路由**（facts 查询 vs 语义查询）

---

## 人工检查点 ✋

**请确认是否进入 Plan 阶段**：

1. **方案选择**：
   - ✅ 认可**方案 A + B 并行**作为首选？
   - 还是只执行其中一个？

2. **ONNX 模型状态**：
   - 检查：`models/bge-reranker-base/onnx/model.int8.onnx` 是否存在？
   - 若不存在，是否需要我提供 `scripts/export_onnx.py` 的使用说明？

3. **Facts 表数据**：
   - `data/multimodal_table_recognition` 索引是否已存在？
   - `data/eval/pilot.jsonl` 评测集是否已准备好？

4. **Plan 阶段范围**：
   - 方案 A：详细实施步骤（含代码示例）
   - 方案 B：补充 B.4 评测脚本
   - 验证标准：具体指标阈值

**请回答以上问题，或直接告知"进入 Plan 阶段"。**

