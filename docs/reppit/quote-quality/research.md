# Research: 引文质量（quote）

> 只描述现状与实测，不含修改建议。

## 结论摘要

- 当前 `citation.quote` 由 `quotes.select_quote` **纯词面**选择：CJK 二元组 + 英文词，按命中词长度加权。
- 已知失败：PDF 页文本的硬换行会把句子截断。002 的引文是“单项计提坏账准备的应收”，
  下一行“账款…”被当成另一个 span。
- 默认 reranker 是 `lexical`（词面覆盖），不是语义模型；本地虽有
  `models/bge-reranker-base/onnx/model.int8.onnx`，但默认路径不会加载。
- **cross-encoder spike 不理想**：
  - 首次加载（ONNX + tokenizer）**53 秒**；
  - 加载后 3 对约 164ms，约 **55ms/对**；5 条结果 × 3 句 ≈ 0.8s/次检索；
  - 在“应收账款减值准备金额”这个例子里，词面选到“应收账款余额”，cross-encoder
    也选了同一句（2.03 vs 1.48）——语义模型并非稳赢。
- embedding provider 有 `embed_query` / `embed_documents`，可做句向量相似度，但需要
  额外一次 query + 多句 embedding，未实测加载/延迟。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| 引文选择 | `src/knowmcp/quotes.py` | `query_terms` / `select_quote`；newline 与 CJK 标点切 span |
| 引文注入 | `src/knowmcp/services/retrieval.py` | `_attach_quotes` 在预算截断后调用 |
| 引文暴露 | `src/knowmcp/models.py` | `citation.quote` / `quote_span` |
| reranker 工厂 | `src/knowmcp/rerank/__init__.py` | 默认 `lexical`；支持 onnx/cross-encoder |
| 默认配置 | `src/knowmcp/config.py` | `RerankSettings.provider="lexical"` |
| ONNX 模型 | `models/bge-reranker-base/onnx/model.int8.onnx` | 278MB；未默认加载 |
| embedding 接口 | `src/knowmcp/embeddings/base.py` | `embed_query` / `embed_documents` |

## 实测

词面选句（`QUERY="应收账款减值准备金额"`）：

```text
lexical quote: "应收账款余额为 168,038,519.79 元。"
```

cross-encoder 打分：

```text
2.0342  应收账款余额为 168,038,519.79 元
1.4791  本期计提坏账准备 12,851,007.45 元
-4.4664 经营现金流为正
```

两者都选了“余额”，而不是“减值准备”。这说明该 query 本身歧义较大，语义模型也没有稳定优势。

## 可复用的现有能力

- `quotes.select_quote` 的 span 切分与偏移，可直接扩展为“逻辑文本 + 原文本映射”。
- `render_markdown_table` / 表格行 span 已能保证表格行不被错误合并。
- reranker 与 embedding provider 都可复用，但默认配置是词面 reranker。

## 测试与验证方式

- 现有关键词：`pytest tests/test_quotes.py -q`
- 全量：`.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py`
- 手工样本：002/004 的 PDF 硬换行引文；表格行引文。

## 未确认事项 / 风险

- 语义 rerank 的延迟/加载成本高（53s 首载，55ms/对），默认配置下不可接受。
- embedding 句相似度未实测；若 provider 是 hashing（测试环境）则无语义。
- 任何“逻辑文本”方案都必须保留 `text[start:end] == quote` 的不变量，否则现有测试与调用方会破。
- 引文仍然无法证明“支持结论”，只能更接近“相关句子”。
