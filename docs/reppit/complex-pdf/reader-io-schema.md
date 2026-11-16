# Reader 评测 I/O Schema（v1）

本文件冻结查询预算消融与 reader 判定的数据格式。所有 reader 输入只能来自检索证据，不得包含 labels、gold page 或人工备注。

## 1. 切分文件

路径：`data/eval/complex-pdf-reader-split.json`（docs 下有同内容副本）

```json
{
  "seed": 20261114,
  "created_at": "2026-11-14T21:22:03+08:00",
  "source": "data/eval/regression-v1",
  "counts": {"total": 95, "dev": 57, "test": 38, "parity": 40, "dev_tune": 17},
  "strata": {"research/multi": {"total": 13, "dev": 8, "test": 5}},
  "dev": ["res_a_001"],
  "test": ["res_a_003"],
  "parity": ["res_a_002"],
  "dev_tune": ["res_a_005"],
  "questions": {
    "res_a_001": {"qid": "res_a_001", "category": "research", "answer_format": "multi"}
  }
}
```

规则：

- `parity` 是 `dev` 的子集，与 `test` 无交集。
- `dev_tune` = `dev - parity`，只用于 prompt 迭代。
- `dev` 可用于 R0 阈值调参（含 parity），但 parity 不参与 prompt 修改。
- `test` 只在 reader 冻结后跑一次；跑过之后不得再改 prompt 并复用 test。
- 文件生成后记录 SHA-256，不再重新生成。

## 2. Parity 集

路径：`data/eval/complex-pdf-parity-set.json`

```json
{
  "seed": 20261114,
  "created_at": "2026-11-14T21:22:03+08:00",
  "size": 40,
  "source": "dev subset of data/eval/complex-pdf-reader-split.json",
  "qids": ["res_a_002", "fin_a_001"]
}
```

用途：同一 prompt/证据包在官方 API 与本地满血 DeepSeek 上各跑一次，只做 backend 一致性检查，不参与准确率调优。

## 3. 查询 trace / 证据包

预算消融输出，每题每策略每预算一份：

```json
{
  "schema_version": "1.0",
  "qid": "res_a_001",
  "category": "research",
  "policy": "P3",
  "budget": "B3",
  "k": 5,
  "query_budget": {
    "limit": 8,
    "logical": 7,
    "actual": 6,
    "cache_hits": 1,
    "elapsed_ms": 812.4
  },
  "queries": [
    {
      "query_id": "A1",
      "option": "A",
      "kind": "global",
      "collection": "research_pilot",
      "query": "题干文本",
      "path_prefix": null,
      "k": 5,
      "hits": [{"source": "pack2_text01.pdf", "page": 4, "score": 0.81}]
    }
  ],
  "options": {
    "A": {
      "evidence": [
        {
          "source": "pack2_text01.pdf",
          "page": 4,
          "part": 0,
          "chunk_id": "chunk-123",
          "text": "证据原文",
          "score": 0.81,
          "query_id": "A1",
          "rank": 1
        }
      ]
    }
  }
}
```

规则：

- `options` 必须包含题目全部选项，不只包含已测量选项。
- 不得出现 `status`、`evidence`（标签字段）、`note` 等标注信息。
- `source` 用文件名；PDF 用 `page`，补充文本用 `page`（即 part）或 `part`，两者都记录。
- 证据文本按查询去重合并；同一 source/page 只保留最高分条目。

## 4. Reader 请求

每个 `(qid, option)` 一次请求：

```json
{
  "request_id": "res_a_001-A",
  "qid": "res_a_001",
  "option": "A",
  "question": "题干全文",
  "option_text": "选项全文",
  "evidence": [
    {
      "source": "pack2_text01.pdf",
      "page": 4,
      "text": "证据原文（截断后）"
    }
  ]
}
```

规则：

- `evidence` 总字符数上限 10000；按 rank/score 取前若干条，保留 source/page。
- 不提供其他选项的判定、不提供正确答案、不提供标签。
- 同一请求的 evidence 顺序固定，便于复现。

## 5. Reader 响应

严格 JSON，不允许 Markdown 代码块：

```json
{
  "request_id": "res_a_001-A",
  "verdict": "supported",
  "confidence": 0.86,
  "citations": [
    {"source": "pack2_text01.pdf", "page": 4, "quote": "证据中的原文片段"}
  ],
  "reason": "一句话说明支持/反驳依据"
}
```

字段约束：

- `verdict`：`supported` / `contradicted` / `insufficient`。
- `confidence`：0–1。
- `citations`：必须来自请求中的 evidence；`quote` 必须是 evidence 文本的子串，长度 ≤200。
- `reason`：≤200 字，不得引用未提供的知识。
- 无法判断时必须输出 `insufficient`，不得猜测。
- 无效 JSON 重试 2 次；仍失败记为 `insufficient` 并记录错误。

## 6. 答案聚合

```json
{
  "qid": "res_a_001",
  "answer_format": "multi",
  "answers": ["A", "C"],
  "abstain": false,
  "per_option": {
    "A": {"verdict": "supported", "confidence": 0.86},
    "B": {"verdict": "contradicted", "confidence": 0.72}
  },
  "backend": {
    "kind": "dev-api",
    "model": "deepseek-v4.1-flash",
    "model_version": "2026-11-01",
    "prompt_version": "reader-v3",
    "temperature": 0,
    "thinking": "enabled",
    "seed": 20261114,
    "max_tokens": 4000
  }
}
```

答案规则：

- `multi`：所有 `supported` 选项。
- `mcq`：恰好 1 个 supported → 该选项；恰好 1 个 contradicted 且其余 supported → 该选项；否则 `abstain=true`。
- `tf`：A=正确、B=错误；supported 选项即答案；无法判断则弃权。
- 任何 `insufficient` 都可能触发弃权；是否弃权在报告中按题型分别统计。

## 7. 运行元数据

每次 reader 运行必须记录：

```json
{
  "run_id": "reader-dev-api-b3-p3-20261114",
  "backend": "dev-api",
  "base_url_env": "READER_BASE_URL",
  "model": "deepseek-v4.1-flash",
  "model_version": "2026-11-01",
  "prompt_version": "reader-v3",
  "temperature": 0,
    "thinking": "enabled",
  "seed": 20261114,
  "max_tokens": 4000,
  "split": "test",
  "policy": "P3",
  "budget": "B3",
  "started_at": "2026-11-14T21:30:00+08:00",
  "finished_at": "2026-11-14T21:45:00+08:00"
}
```

本地验收把 `backend` 改为 `local-deepseek`，并额外记录模型文件 hash、精度、推理框架、上下文长度。

## 8. 输出文件

- `data/eval/complex-pdf-budget-ablation.json`：所有预算/策略 trace 与覆盖汇总。
- `data/eval/complex-pdf-reader-r0.json`：R0 判定与答案。
- `data/eval/complex-pdf-reader-judgments.json`：R1 逐选项判定与答案。
- `data/eval/complex-pdf-reader-parity.json`：API/本地一致性结果。
- `docs/reppit/complex-pdf/reader-split-manifest.json`：切分/parity 集 SHA-256。

## 9. 校验清单

- [ ] 切分无重叠，parity ⊂ dev，test 未被污染。
- [ ] 查询 trace 不含 labels/gold page。
- [ ] reader 请求只含题干、选项、证据。
- [ ] reader 响应通过 JSON schema 校验。
- [ ] citation 的 source/page/quote 能在 evidence 中找到。
- [ ] 每次运行记录 backend/model/version/prompt/temperature/seed。
- [ ] test 只在 reader 冻结后运行一次。
