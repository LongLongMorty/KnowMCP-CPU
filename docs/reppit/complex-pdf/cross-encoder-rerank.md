# 检索层试验：cross-encoder 重排

## 结论

- **纯 cross-encoder 重排（dense + CE）不可用**：dev_tune 明显退化。
- **keyword + cross-encoder（keyword 先召回，CE 再重排）是当前最好的组合**：parity/test 有正向，dev_tune 答案持平、选项 macro 略升。
- **但 CPU 延迟约 4.7 秒/检索调用，是 lexical 的约 100 倍**，暂不设为默认；只作为“质量优先”候选。
- E3/E4 的补查仍用原 lexical 检索；CE 只作用于初始证据，因此这是“CE 初始 + 词法补查”的混合结果。

## 模型

- `BAAI/bge-reranker-base`，本地 `models/bge-reranker-base`。
- 另测 `BAAI/bge-reranker-v2-m3`（512/1024 tokens），dev_tune 更差，放弃。
- `max_length=512`；v2-m3 改 1024 无变化。

## 结果

### dev_tune（17 题/56 选项）

| 配置 | 选项 acc | 选项 macro-F1 | 答案 exact | 答案 micro-F1 |
| --- | ---: | ---: | ---: | ---: |
| 原 reader-v3 baseline | 80.4% | 86.1% | 9/14 | 92.1% |
| **原 E3+E4（当前默认）** | **89.3%** | **90.8%** | **11/14** | **95.4%** |
| dense + CE baseline | 76.8% | 83.6% | 9/14 | 92.1% |
| keyword + CE baseline | 85.7% | 89.7% | 10/14 | 93.8% |
| keyword + CE + E3/E4 | 89.3% | 92.1% | 11/14 | 95.4% |

### parity（40 题/128 选项）

| 配置 | 选项 acc | 选项 macro-F1 | 答案 exact | 答案 micro-F1 |
| --- | ---: | ---: | ---: | ---: |
| **原 E3+E4（当前默认）** | **81.3%** | **85.5%** | **16/30** | **84.3%** |
| keyword + CE baseline | 81.3% | 84.9% | 18/30 | 87.5% |
| keyword + CE + E3/E4 | **86.7%** | **87.3%** | **20/30** | **89.4%** |

### test（38 题/125 选项）

| 配置 | 选项 acc | 选项 macro-F1 | 答案 exact | 答案 micro-F1 |
| --- | ---: | ---: | ---: | ---: |
| **原 E3+E4（当前默认）** | 86.4% | 89.5% | 23/29 | 92.0% |
| keyword + CE baseline | 80.0% | 85.0% | 20/29 | 87.5% |
| keyword + CE + E3/E4 | **89.6%** | **90.7%** | 23/29 | 92.3% |

## 证据覆盖（dev_tune）

| 配置 | 覆盖 | 全选项覆盖 |
| --- | ---: | ---: |
| 原 dense | 45/58（77.6%） | 9/17 |
| keyword | 49/58（84.5%） | 12/17 |
| dense + CE | 48/58（82.8%） | 11/17 |
| keyword + CE | 50/58（86.2%） | 11/17 |

## 延迟

按 `query_budget.elapsed_ms / actual_calls` 统计（检索 + 重排，不含 Reader）：

| 配置 | dev_tune | parity | test |
| --- | ---: | ---: | ---: |
| dense + lexical | 44.6 ms | — | 52.4 ms |
| keyword + CE | 4804.6 ms | 4668.9 ms | 3933.0 ms |

- 约 **3.9–4.8 秒/检索调用**，是 lexical 的约 **75–100 倍**。
- 一次 4 选项、预算 8 的题，仅检索就可能 20–40 秒；不满足当前 CPU 交互式场景。
- 模型体积约 1.1GB，常驻内存明显增加。

## 判断

- **质量优先、可离线批处理**：可把 keyword + CE + E3/E4 作为候选；parity 提升最大。
- **在线交互 / CPU 本地**：不采纳默认；4.7s/call 不可接受。
- **E3/E4 补查未用 CE**：当前结果对“全链路 CE”是保守估计；若补查也上 CE，延迟会更高。
- **v2-m3 不适合当前 CPU**：更慢且 dev_tune 更差。

## 下一步（如果继续 CE）

1. 把候选数从 20 降到 10，先测质量损失与延迟。
2. 只对 `facts`/数字/条款查询启用 CE，其余走 lexical。
3. 用 ONNX/量化版或更小模型，把单次降到 <500ms。
4. E3 补查也切到 CE，做真正全链路对比。
5. 在全新 blind-v3 上复验；不要用 blind-v2 调 CE。

## 降本后续

后续验证见 [reranker-optimization.md](reranker-optimization.md)：

- 候选数 20→10：dev_tune 最终 89.3%/92.1%、11/14 不变；耗时 4.8s→2.25s/call。
- ONNX INT8：dev_tune 89.3%/92.1%；parity 86.7%/87.7%、21/30；1.06s/call，模型 266MB。
- facts-only CE：dev_tune 能靠 E3 追平，但 parity 84.4%/85.3%，不采纳。
- 结论：**候选 10 + ONNX INT8 是纯 CPU 产品化首选**，但仍需新增 provider 和 blind-v3 验收。

## 复现

```powershell
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --keyword-hybrid --cross-encoder
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split parity --keyword-hybrid --cross-encoder --output data/eval/complex-pdf-reader-evidence-parity-keyword-ce.json
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split test --keyword-hybrid --cross-encoder --output data/eval/complex-pdf-reader-evidence-test-keyword-ce.json
```

产物包含 `...-keyword-ce.json`、`...-kw-ce-e3/e4.json`。
