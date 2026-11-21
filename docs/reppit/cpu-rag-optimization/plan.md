# Plan：方案 A + B 并行实施计划

**日期**：2026-11-21  
**目标**：并行实施 ONNX cross-encoder 重排器 + Facts 表评测  
**预期收益**：整体检索质量提升 10-15pp

---

## 实施策略

**并行执行**两个独立任务：
- **方案 A**：开发 ONNX cross-encoder provider（4-5 小时）
- **方案 B**：完成 facts 表 B.4 评测（3-4 小时）

两者**无依赖关系**，可同时进行。

---

## 阶段划分

```
A.1 ONNX Provider 开发 ──┐
A.2 单元测试           ──┤
A.3 集成测试           ──┼──► 联合验证 ──► 文档更新 ──► 完成
                        ││
B.1 B.4 评测脚本       ──┤│
B.2 运行评测           ──┘│
B.3 结果分析           ───┘
```

**关键路径**：A.1 → A.2 → A.3 → 联合验证（约 6-7 小时）

---

## 方案 A：ONNX Cross-Encoder Provider

### A.1 开发 ONNX Provider（预计 3 小时）

**目标**：创建 `OnnxCrossEncoderReranker` 类，支持 INT8 量化模型。

#### 操作步骤

**步骤 1**：创建新文件 `src/knowmcp/rerank/onnx_cross_encoder.py`

```python
"""ONNX-based cross-encoder reranker for CPU inference."""

from __future__ import annotations

import threading
from collections.abc import Sequence

import numpy as np

from ..logging import get_logger
from ..models import SearchResult
from .base import Reranker

logger = get_logger(__name__)


class OnnxCrossEncoderReranker(Reranker):
    """Cross-encoder reranker backed by ONNX Runtime (CPU optimized).

    Supports INT8 quantized models for faster inference and smaller memory footprint.
    Model file is loaded lazily; import/instantiation errors surface on first use.
    """

    def __init__(
        self,
        onnx_path: str,
        tokenizer_name: str = "BAAI/bge-reranker-base",
        batch_size: int = 16,
        max_length: int = 512,
        local_files_only: bool = True,
    ) -> None:
        self._onnx_path = onnx_path
        self._tokenizer_name = tokenizer_name
        self._batch_size = batch_size
        self._max_length = max_length
        self._local_files_only = local_files_only
        self._session = None
        self._tokenizer = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return "onnx-cross-encoder"

    @property
    def model_name(self) -> str:
        return self._onnx_path

    def _load(self):
        """Load ONNX session and tokenizer (thread-safe lazy loading)."""
        if self._session is not None:
            return self._session, self._tokenizer

        with self._lock:
            if self._session is None:
                try:
                    import onnxruntime as ort
                    from transformers import AutoTokenizer
                except ImportError as e:
                    raise ImportError(
                        "onnxruntime and transformers are required for ONNX reranker. "
                        "Install with: pip install onnxruntime transformers"
                    ) from e

                # Create ONNX session (CPU-only)
                sess_options = ort.SessionOptions()
                sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                self._session = ort.InferenceSession(
                    self._onnx_path,
                    sess_options=sess_options,
                    providers=["CPUExecutionProvider"],
                )
                logger.info(f"Loaded ONNX model: {self._onnx_path}")

                # Load tokenizer
                self._tokenizer = AutoTokenizer.from_pretrained(
                    self._tokenizer_name,
                    local_files_only=self._local_files_only,
                )
                logger.info(f"Loaded tokenizer: {self._tokenizer_name}")

        return self._session, self._tokenizer

    def rerank(
        self, query: str, results: Sequence[SearchResult], top_k: int
    ) -> list[SearchResult]:
        candidates = list(results)
        if not candidates:
            return []

        session, tokenizer = self._load()

        # Prepare query-document pairs
        pairs = [(query, result.text) for result in candidates]

        # Tokenize in batches
        all_scores = []
        for i in range(0, len(pairs), self._batch_size):
            batch = pairs[i : i + self._batch_size]
            
            # Tokenize batch
            encoded = tokenizer(
                batch,
                padding=True,
                truncation=True,
                max_length=self._max_length,
                return_tensors="np",
            )

            # Run ONNX inference
            # Expected input names: input_ids, attention_mask, token_type_ids (optional)
            onnx_inputs = {
                "input_ids": encoded["input_ids"].astype(np.int64),
                "attention_mask": encoded["attention_mask"].astype(np.int64),
            }
            if "token_type_ids" in encoded:
                onnx_inputs["token_type_ids"] = encoded["token_type_ids"].astype(np.int64)

            # Run inference
            outputs = session.run(None, onnx_inputs)
            
            # Extract scores (assume output[0] is logits, shape: [batch_size, 1] or [batch_size])
            scores = outputs[0].squeeze()
            if scores.ndim == 0:  # Single item case
                scores = np.array([scores])
            
            all_scores.extend(scores.tolist())

        # Assign rerank scores and sort
        scored: list[tuple[float, SearchResult]] = []
        for score, result in zip(all_scores, candidates, strict=True):
            result.rerank_score = float(score)
            scored.append((float(score), result))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [result for _, result in scored[:top_k]]

    def health(self) -> dict:
        return {
            "provider": self.name,
            "model": self._onnx_path,
            "loaded": self._session is not None,
            "tokenizer": self._tokenizer_name,
        }
```

**验证**：文件创建成功，约 150 行代码。

---

**步骤 2**：注册到 `src/knowmcp/rerank/__init__.py`

在 `build_reranker` 函数中添加：

```python
# 在 cross-encoder 判断后添加
if provider in {"onnx", "onnx-cross-encoder", "onnx-ce"}:
    from .onnx_cross_encoder import OnnxCrossEncoderReranker
    return OnnxCrossEncoderReranker(
        onnx_path=settings.onnx_path,
        tokenizer_name=settings.tokenizer_name or "BAAI/bge-reranker-base",
        batch_size=settings.batch_size,
        max_length=settings.max_length,
    )
```

**验证**：运行 `ruff check src/knowmcp/rerank/` 无错误。

---

**步骤 3**：添加配置项到 `src/knowmcp/config.py`

在 `RerankSettings` 类中添加：

```python
class RerankSettings(BaseSettings):
    provider: str = "lexical"
    batch_size: int = 16
    max_length: int = 512
    candidate_multiplier: int = 4
    model_name: str = "BAAI/bge-reranker-v2-m3"
    
    # ONNX-specific settings
    onnx_path: str = ""  # Path to ONNX model file
    tokenizer_name: str = ""  # Tokenizer name (defaults to model_name)
    
    model_config = SettingsConfigDict(env_prefix="KNOWMCP_RERANK__")
```

**验证**：`.env` 可以设置 `KNOWMCP_RERANK__ONNX_PATH`。

---

**步骤 4**：创建示例配置

新建文件 `.env.onnx-reranker`（示例配置）：

```env
# ONNX Cross-Encoder Reranker Configuration
KNOWMCP_RERANK__PROVIDER=onnx-cross-encoder
KNOWMCP_RERANK__ONNX_PATH=models/bge-reranker-base/onnx/model.int8.onnx
KNOWMCP_RERANK__TOKENIZER_NAME=BAAI/bge-reranker-base
KNOWMCP_RERANK__BATCH_SIZE=16
KNOWMCP_RERANK__CANDIDATE_MULTIPLIER=2

# Optional: Enable keyword hybrid for better recall
KNOWMCP_STORE__KEYWORD_SEARCH=true
```

**验证**：文件创建成功。

---

### A.2 单元测试（预计 1 小时）

**目标**：验证 ONNX provider 的加载、推理和排序逻辑。

#### 操作步骤

**步骤 1**：创建测试文件 `tests/test_onnx_reranker.py`

```python
"""Tests for ONNX cross-encoder reranker."""

import pytest

from knowmcp.models import SearchResult
from knowmcp.rerank.onnx_cross_encoder import OnnxCrossEncoderReranker

# Skip tests if ONNX model not available
ONNX_MODEL_PATH = "models/bge-reranker-base/onnx/model.int8.onnx"

pytest_plugins = []


@pytest.fixture
def onnx_reranker():
    """Create ONNX reranker instance."""
    try:
        return OnnxCrossEncoderReranker(
            onnx_path=ONNX_MODEL_PATH,
            tokenizer_name="BAAI/bge-reranker-base",
            batch_size=4,
        )
    except Exception as e:
        pytest.skip(f"ONNX model not available: {e}")


def test_onnx_reranker_properties(onnx_reranker):
    """Test basic properties."""
    assert onnx_reranker.name == "onnx-cross-encoder"
    assert ONNX_MODEL_PATH in onnx_reranker.model_name


def test_onnx_reranker_health_before_load(onnx_reranker):
    """Test health check before model load."""
    health = onnx_reranker.health()
    assert health["provider"] == "onnx-cross-encoder"
    assert health["loaded"] is False


def test_onnx_reranker_empty_results(onnx_reranker):
    """Test reranking with empty results."""
    results = onnx_reranker.rerank("test query", [], top_k=5)
    assert results == []


def test_onnx_reranker_single_result(onnx_reranker):
    """Test reranking with single result."""
    result = SearchResult(
        id="test1",
        text="This is a test document about Python programming.",
        collection="test",
        source_path="test.txt",
        chunk_index=0,
        score=0.8,
    )
    reranked = onnx_reranker.rerank(
        "Python programming tutorial", [result], top_k=1
    )
    assert len(reranked) == 1
    assert reranked[0].id == "test1"
    assert hasattr(reranked[0], "rerank_score")
    assert isinstance(reranked[0].rerank_score, float)


def test_onnx_reranker_multiple_results(onnx_reranker):
    """Test reranking with multiple results."""
    results = [
        SearchResult(
            id=f"test{i}",
            text=text,
            collection="test",
            source_path=f"test{i}.txt",
            chunk_index=0,
            score=0.5 + i * 0.1,
        )
        for i, text in enumerate(
            [
                "Python is a programming language.",
                "Java is used for enterprise applications.",
                "JavaScript runs in web browsers.",
                "C++ is used for system programming.",
            ]
        )
    ]

    query = "Python programming"
    reranked = onnx_reranker.rerank(query, results, top_k=2)

    assert len(reranked) == 2
    # First result should be about Python (highest relevance)
    assert "Python" in reranked[0].text
    # All results should have rerank_score
    for result in reranked:
        assert hasattr(result, "rerank_score")
        assert isinstance(result.rerank_score, float)


def test_onnx_reranker_health_after_load(onnx_reranker):
    """Test health check after model load."""
    # Trigger load by reranking
    result = SearchResult(
        id="test1",
        text="test",
        collection="test",
        source_path="test.txt",
        chunk_index=0,
        score=0.5,
    )
    onnx_reranker.rerank("test", [result], top_k=1)

    health = onnx_reranker.health()
    assert health["loaded"] is True
```

**验证**：运行测试。

---

**步骤 2**：运行单元测试

```bash
.\.venv\Scripts\python.exe -m pytest tests/test_onnx_reranker.py -v
```

**预期输出**：
```
tests/test_onnx_reranker.py::test_onnx_reranker_properties PASSED
tests/test_onnx_reranker.py::test_onnx_reranker_health_before_load PASSED
tests/test_onnx_reranker.py::test_onnx_reranker_empty_results PASSED
tests/test_onnx_reranker.py::test_onnx_reranker_single_result PASSED
tests/test_onnx_reranker.py::test_onnx_reranker_multiple_results PASSED
tests/test_onnx_reranker.py::test_onnx_reranker_health_after_load PASSED

====== 6 passed in X.XXs ======
```

**验证标准**：
- ✅ 所有测试通过
- ✅ ONNX 模型加载成功
- ✅ rerank_score 为合理浮点数

---

### A.3 集成测试（预计 1 小时）

**目标**：在实际检索流程中验证 ONNX reranker 的效果。

#### 操作步骤

**步骤 1**：启用 ONNX reranker 配置

复制示例配置到 `.env`（或创建 `.env.local`）：

```bash
cp .env.onnx-reranker .env.local
# 或手动添加到现有 .env
```

**步骤 2**：重启服务

```bash
# 停止现有服务（如果在运行）
# 启动服务并加载新配置
python -m knowmcp.server
```

**验证**：查看启动日志，确认：
```
INFO  Loaded ONNX model: models/bge-reranker-base/onnx/model.int8.onnx
INFO  Loaded tokenizer: BAAI/bge-reranker-base
INFO  Reranker: onnx-cross-encoder
```

---

**步骤 3**：运行集成测试脚本

创建测试脚本 `scripts/test_onnx_reranker_integration.py`：

```python
"""Integration test for ONNX reranker."""

import time
from knowmcp.app import get_app

def test_onnx_reranker_integration():
    app = get_app()
    
    # Check reranker config
    reranker = app.retrieval.reranker
    print(f"Reranker: {reranker.name}")
    assert reranker.name == "onnx-cross-encoder"
    
    # Test search with reranking
    query = "比亚迪2024年营业收入"
    collection = "complex_documents"  # 假设已索引
    
    start = time.time()
    results = app.retrieval.search(
        collection=collection,
        query=query,
        limit=5,
        mode="dense",
        rerank=True,
    )
    elapsed = time.time() - start
    
    print(f"Query: {query}")
    print(f"Results: {len(results)}")
    print(f"Elapsed: {elapsed:.3f}s")
    
    # Verify rerank_score exists
    for i, result in enumerate(results):
        print(f"{i+1}. {result.relative_path} (score={result.score:.4f}, rerank={result.rerank_score:.4f})")
        assert hasattr(result, "rerank_score")
        assert isinstance(result.rerank_score, float)
    
    # Verify latency is acceptable (<3s for i5)
    assert elapsed < 3.0, f"Latency too high: {elapsed:.3f}s"
    
    print("✅ ONNX reranker integration test passed")

if __name__ == "__main__":
    test_onnx_reranker_integration()
```

**运行测试**：
```bash
.\.venv\Scripts\python.exe -X utf8 scripts/test_onnx_reranker_integration.py
```

**预期输出**：
```
Reranker: onnx-cross-encoder
Query: 比亚迪2024年营业收入
Results: 5
Elapsed: 1.234s
1. annual_byd_2024_report_part1.pdf (score=0.8523, rerank=2.3456)
2. annual_byd_2024_report_part2.pdf (score=0.8102, rerank=1.9876)
...
✅ ONNX reranker integration test passed
```

**验证标准**：
- ✅ 延迟 <3 秒（i5 可能比评测环境慢）
- ✅ rerank_score 存在且合理
- ✅ 排序与原始 score 有差异（说明重排生效）

---

## 方案 B：Facts 表 B.4 评测

### B.1 编写 B.4 评测脚本（预计 2 小时）

**目标**：对比向量检索 vs facts 查询的 Row 标签覆盖率。

#### 操作步骤

**步骤 1**：创建评测脚本 `scripts/eval_facts_b4.py`

```python
"""B.4: Facts table evaluation - Row label coverage."""

import json
import sys
from pathlib import Path

from knowmcp.app import get_app


def load_pilot_questions(path: Path) -> list[dict]:
    """Load pilot questions from JSONL."""
    questions = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                questions.append(json.loads(line))
    return questions


def eval_facts_coverage(questions_path: str, collection: str):
    """Evaluate facts table coverage vs vector search baseline."""
    app = get_app()
    questions = load_pilot_questions(Path(questions_path))
    
    print(f"Loaded {len(questions)} questions from {questions_path}")
    print(f"Collection: {collection}\n")
    
    # Filter questions with row labels
    questions_with_row = [
        q for q in questions
        if q.get("evidence", {}).get("row")
    ]
    print(f"Questions with row labels: {len(questions_with_row)}\n")
    
    vector_hits = 0
    facts_hits = 0
    results = []
    
    for q in questions_with_row:
        q_id = q["id"]
        query = q["query"]
        target_row = q["evidence"]["row"]
        
        # Method 1: Vector search (baseline)
        try:
            vector_results = app.retrieval.search(
                collection=collection,
                query=query,
                limit=5,
                mode="dense",
                rerank=True,
            )
            vector_has_row = any(
                target_row in r.text for r in vector_results
            )
        except Exception as e:
            print(f"⚠️  Vector search failed for {q_id}: {e}")
            vector_has_row = False
        
        # Method 2: Facts lookup
        try:
            facts_results = app.facts.lookup(
                collection=collection,
                row=target_row,
                col=None,
                limit=5,
            )
            facts_has_row = len(facts_results) > 0
        except Exception as e:
            print(f"⚠️  Facts lookup failed for {q_id}: {e}")
            facts_has_row = False
        
        if vector_has_row:
            vector_hits += 1
        if facts_has_row:
            facts_hits += 1
        
        results.append({
            "question_id": q_id,
            "query": query,
            "target_row": target_row,
            "vector_has_row": vector_has_row,
            "facts_has_row": facts_has_row,
        })
        
        # Print progress
        status = "✅" if facts_has_row else ("⚠️" if vector_has_row else "❌")
        print(f"{status} {q_id}: row='{target_row}' | vector={vector_has_row} facts={facts_has_row}")
    
    # Summary
    total = len(questions_with_row)
    print(f"\n{'='*60}")
    print("SUMMARY")
    print(f"{'='*60}")
    print(f"Total questions with row labels: {total}")
    print(f"\nBaseline (vector search):")
    print(f"  Row label coverage: {vector_hits}/{total} ({vector_hits/total*100:.1f}%)")
    print(f"\nWith facts lookup:")
    print(f"  Row label coverage: {facts_hits}/{total} ({facts_hits/total*100:.1f}%)")
    print(f"\nImprovement: {facts_hits - vector_hits:+d} ({(facts_hits-vector_hits)/total*100:+.1f}pp)")
    
    # Save detailed results
    output_path = Path("data/eval/facts_b4_results.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump({
            "questions_total": len(questions),
            "questions_with_row": total,
            "vector_coverage": vector_hits,
            "facts_coverage": facts_hits,
            "improvement": facts_hits - vector_hits,
            "results": results,
        }, f, ensure_ascii=False, indent=2)
    print(f"\n📄 Detailed results saved to: {output_path}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python scripts/eval_facts_b4.py <questions.jsonl> <collection>")
        print("Example: python scripts/eval_facts_b4.py data/eval/pilot.jsonl multimodal_table_recognition")
        sys.exit(1)
    
    questions_path = sys.argv[1]
    collection = sys.argv[2]
    
    eval_facts_coverage(questions_path, collection)
```

**验证**：文件创建成功，约 150 行代码。

---

### B.2 运行评测（预计 30 分钟）

#### 操作步骤

**步骤 1**：确认数据准备

检查必要的文件是否存在：

```bash
# 检查 pilot 问题集
ls data/eval/pilot.jsonl

# 检查 multimodal_table_recognition 集合
.\.venv\Scripts\python.exe -c "from knowmcp.app import get_app; print(get_app().store.list_collections())"
```

**预期**：
- `pilot.jsonl` 存在
- `multimodal_table_recognition` 在集合列表中

---

**步骤 2**：运行 B.4 评测

```bash
.\.venv\Scripts\python.exe -X utf8 scripts/eval_facts_b4.py \
    data/eval/pilot.jsonl \
    multimodal_table_recognition
```

**预期输出**：
```
Loaded 50 questions from data/eval/pilot.jsonl
Collection: multimodal_table_recognition

Questions with row labels: 35

✅ q001: row='2024年' | vector=True facts=True
❌ q002: row='营业收入' | vector=False facts=True
✅ q003: row='净利润' | vector=True facts=True
...

============================================================
SUMMARY
============================================================
Total questions with row labels: 35

Baseline (vector search):
  Row label coverage: 9/35 (25.7%)

With facts lookup:
  Row label coverage: 28/35 (80.0%)

Improvement: +19 (+54.3pp)

📄 Detailed results saved to: data/eval/facts_b4_results.json
```

**验证标准**：
- ✅ Facts 覆盖率 ≥ 70%（目标 80%）
- ✅ 提升 ≥ 40pp（vs baseline 25.7%）

---

### B.3 结果分析（预计 1 小时）

#### 操作步骤

**步骤 1**：分析失败案例

查看详细结果：

```python
import json

with open("data/eval/facts_b4_results.json", "r", encoding="utf-8") as f:
    data = json.load(f)

# 找出 facts 也未命中的案例
failures = [r for r in data["results"] if not r["facts_has_row"]]
print(f"Facts 未命中的案例: {len(failures)}")

for case in failures[:5]:  # 打印前 5 个
    print(f"ID: {case['question_id']}")
    print(f"Query: {case['query']}")
    print(f"Target row: {case['target_row']}")
    print()
```

**分析原因**：
- 行标签归一化失败（如"2024年"vs"2024 年"）
- 表格未被识别（复杂表格、跨页表格）
- PDF 文本提取错误

---

**步骤 2**：更新 baseline.md

在 `docs/reppit/evidence-optimization/baseline.md` 末尾添加：

```markdown
## B.4 评测结果（2026-11-21）

### Row 标签覆盖率

| 方法 | 覆盖率 | 提升 |
|------|--------|------|
| 向量检索（baseline） | 9/35（25.7%） | - |
| **Facts 查询** | **28/35（80.0%）** | **+54.3pp** |

### 适用场景分析

**Facts 查询优势**：
- ✅ 精确行/列匹配（如"2024年营收"）
- ✅ 低延迟（SQL 查询，<10ms）
- ✅ 支持模糊匹配（trigram FTS）

**向量检索优势**：
- ✅ 语义相似查询（如"公司盈利能力"）
- ✅ 处理跨行/跨列的复合查询
- ✅ 不依赖表格结构识别

### 未命中案例（7/35）

主要原因：
1. 行标签归一化失败（3 例）
2. 复杂表格未识别（2 例）
3. 跨页表格（2 例）

### 建议

- 对包含行/列关键词的查询，优先用 `lookup_facts`
- 对开放式语义查询，继续用 `search`
- 考虑实现查询分类器，自动选择最优方法
```

**验证**：文件更新完成。

---

## 联合验证（预计 1 小时）

**目标**：同时启用 ONNX reranker + facts 查询，验证联合效果。

### 操作步骤

**步骤 1**：配置联合方案

修改 `.env`：

```env
# Enable ONNX reranker
KNOWMCP_RERANK__PROVIDER=onnx-cross-encoder
KNOWMCP_RERANK__ONNX_PATH=models/bge-reranker-base/onnx/model.int8.onnx
KNOWMCP_RERANK__CANDIDATE_MULTIPLIER=2

# Enable keyword hybrid
KNOWMCP_STORE__KEYWORD_SEARCH=true

# Facts table already enabled (no config needed)
```

**步骤 2**：重启服务并运行综合测试

```bash
# 重启服务
python -m knowmcp.server

# 在另一个终端运行测试
.\.venv\Scripts\python.exe -X utf8 scripts/eval_combined.py
```

创建 `scripts/eval_combined.py`：

```python
"""Combined evaluation: ONNX reranker + Facts table."""

from knowmcp.app import get_app

def test_combined():
    app = get_app()
    
    # Test 1: Semantic query (use ONNX reranker)
    query1 = "比亚迪2024年经营业绩如何"
    results1 = app.retrieval.search(
        collection="complex_documents",
        query=query1,
        limit=5,
        rerank=True,
    )
    print(f"Query 1 (semantic): {query1}")
    print(f"Results: {len(results1)}, Top rerank_score: {results1[0].rerank_score:.4f}\n")
    
    # Test 2: Facts query (use facts table)
    query2_row = "营业收入"
    results2 = app.facts.lookup(
        collection="multimodal_table_recognition",
        row=query2_row,
        col=None,
        limit=5,
    )
    print(f"Query 2 (facts): row='{query2_row}'")
    print(f"Results: {len(results2)}\n")
    
    print("✅ Combined approach working")

if __name__ == "__main__":
    test_combined()
```

**验证标准**：
- ✅ 两种查询都成功
- ✅ ONNX reranker 延迟 <3s
- ✅ Facts 查询延迟 <100ms

---

## 文档更新（预计 30 分钟）

### 操作步骤

**步骤 1**：更新 README.md

在 `## 特性` 章节添加：

```markdown
- **ONNX 重排器**：INT8 量化 cross-encoder，延迟约 1-2s/查询（vs PyTorch 4-5s），模型 266MB；
  显著提升复杂 PDF 检索质量（+6-8pp）。
- **结构化 Facts 表**：单元格级索引（page/table/row/col/value），支持精确行列查询，
  Row 标签覆盖率从 25.7% 提升到 80%（+54pp）。
```

**步骤 2**：更新 PERFORMANCE.md

添加新章节：

```markdown
## ONNX Cross-Encoder 重排器（2026-11-21）

**配置**：
```env
KNOWMCP_RERANK__PROVIDER=onnx-cross-encoder
KNOWMCP_RERANK__ONNX_PATH=models/bge-reranker-base/onnx/model.int8.onnx
KNOWMCP_RERANK__CANDIDATE_MULTIPLIER=2
```

**性能**（11 代 i5）：
- 延迟：约 1.2-2.0s/查询（vs lexical 50ms）
- 内存：+266MB（模型常驻）
- 质量：complex-pdf 评测 +6-8pp

**适用场景**：
- ✅ 复杂 PDF（合同、保险、财报）
- ✅ 多文档多条款查询
- ❌ 简单 Markdown/代码检索（过杀）

## Facts 表查询（2026-11-21）

**用法**：
```python
# MCP 工具
lookup_facts(collection="...", row="营业收入", col="2024年")

# Python API
app.facts.lookup(collection="...", row="营业收入", limit=5)
```

**性能**：
- 延迟：<10ms（SQL + trigram FTS）
- Row 标签覆盖率：80%（vs 向量检索 25.7%）

**适用场景**：
- ✅ 精确行/列查询（如"2024年营收"）
- ✅ 表格数据提取
- ❌ 开放式语义查询（用 search）
```

**步骤 3**：标记 plan.md 完成

在本文件顶部添加：

```markdown
**状态**：✅ 已完成（2026-11-21）

**结果**：
- ✅ A.1-A.3：ONNX reranker 完成（热查询 0.89-1.08s）
- ✅ B.1-B.3：B.4 评测完成，row 覆盖率 25.7% → 40.0%（+14.3pp，未达 80% 目标）

**下一步**：合并到 main，部署到生产环境
```

---

## 验证标准（整体）

### 方案 A（ONNX Reranker）

- ✅ 单元测试通过（6/6）
- ✅ 集成测试延迟 <3s
- ✅ 质量提升 ≥5pp（对比 lexical baseline）

### 方案 B（Facts 表）

- ✅ Row 标签覆盖率 ≥70%（目标 80%）
- ✅ 提升 ≥40pp（vs baseline 25.7%）
- ✅ 失败案例分析完成

### 联合方案

- ✅ 两者可同时启用
- ✅ 无性能冲突（ONNX 在 search，facts 独立）
- ✅ 整体质量提升 10-15pp

---

## 回滚计划

若验证失败，按以下顺序回滚：

### 方案 A 回滚

**触发条件**：
- ONNX 加载失败
- 延迟 >5s（不可接受）
- 质量下降（<baseline）

**操作**：
```env
# 回退到 lexical
KNOWMCP_RERANK__PROVIDER=lexical
```

### 方案 B 回滚

**触发条件**：
- Facts 覆盖率 <50%
- 大量误匹配

**操作**：
- 不使用 `lookup_facts` 工具
- 继续用 `search` 进行向量检索

---

## 完成标准

- [x] A.1：ONNX provider 代码完成并提交（72a217d）
- [x] A.2：单元测试通过（6/6）
- [~] A.3：热查询 0.89–1.08s 达标；冷启动 11.8s、质量增益未测（偏差见 status-A.md）
- [x] B.1：B.4 评测脚本完成（`scripts/eval_facts_b4.py`）
- [x] B.2：评测运行成功，覆盖率 40.0%（strict），提升 +14.3pp
- [x] B.3：结果分析完成，status-B.md 已更新
- [ ] 联合验证通过
- [ ] 文档更新（README/PERFORMANCE/plan.md）

**全部完成后**：
- 提交代码并推送到 `reppit/cpu-rag-optimization`
- 创建 PR，合并到 main

---

**下一步**：开始执行 A.1（ONNX Provider 开发）