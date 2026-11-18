# 检索层试验：动态 page parent（Small-to-Big 轻量版）

## 结论

动态 page parent **没有提升** dev_tune 的 Reader 指标，反而下降；暂不采纳。

- 不重建索引，直接把命中 child 所在页的 sibling chunks 一起给 Reader。
- top2 页扩展：选项 78.6%/84.3%，答案 9/14；加 E3/E4 后 85.7%/86.7%，仍低于原 E3+E4 的 89.3%/90.8%。
- top1 页扩展更差：选项 75.0%/81.0%，答案 7/14。
- 严格证据覆盖完全没有变化：45/58（77.6%），全选项覆盖 9/17；只是证据条数从 739 增到 826–899。

## 为什么失败

1. **page 不是语义 parent**：一页里可能有多个产品、多个条款、多个口径；整页 sibling 会把其他选项的冲突信息一起带进来。
2. **没有补到缺失证据**：覆盖没有增加，说明漏掉的证据不在命中页的 sibling 里，扩页只是加噪。
3. **与 E3/E4 重叠**：E3 只对 insufficient 补查，E4 再做 page±1；动态 page parent 是无差别加页，成本更高但目标不精准。
4. **上下文预算被挤占**：每选项最多 20 条 × 800 字，page sibling 会挤掉后续更有用的证据。

## 结果

### dev_tune（17 题/56 选项）

| 配置 | 选项 acc | 选项 macro-F1 | 答案 exact | 答案 micro-F1 | 证据条数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 原 reader-v3 baseline | 80.4% | 86.1% | 9/14 | 92.1% | 739 |
| **原 E3+E4（当前默认）** | **89.3%** | **90.8%** | **11/14** | **95.4%** | — |
| page parent top2 baseline | 78.6% | 84.3% | 9/14 | 92.1% | 899 |
| page parent top2 + E3/E4 | 85.7% | 86.7% | 9/14 | 92.3% | — |
| page parent top1 baseline | 75.0% | 81.0% | 7/14 | 90.6% | 826 |

严格证据覆盖：

| 配置 | 覆盖 | 全选项覆盖 |
| --- | ---: | ---: |
| 原 dense | 45/58（77.6%） | 9/17 |
| page parent top2 | 45/58（77.6%） | 9/17 |
| page parent top1 | 45/58（77.6%） | 9/17 |

## 判断

- **Page-level parent 不适合当前语料**：剩余错误不是“命中页缺少 sibling”，而是命中页本身不对，或 Reader 判断难。
- **不能据此否定 Parent-Child**：真正的 Small-to-Big 应该用 clause/section/table 作为 parent，而不是整页。
- 当前管线的 E3/E4 已经是“按 insufficient 触发的精准 parent 扩展”，比无差别 page parent 更省 token、更准。

## 下一步（如果要继续 Parent-Child）

1. 先加 `heading`/`section` 元数据，按章节而不是整页做 parent。
2. 表格按“表头 + 行 + 单位 + 注释”做 parent。
3. child 200–300 字，parent 800–1500 字；只对 top1 命中做扩展。
4. 只对表格/条款/跨页失败子集启用，不要全量开启。
5. 在 dev_tune 调，parity/test 回归，最后用新的 blind-v3 验收。

## 复现

```powershell
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --parent-page
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --parent-page --neighbor-top 1 --output data/eval/complex-pdf-reader-evidence-dev_tune-parent1.json
```

产物：

- `data/eval/complex-pdf-reader-evidence-dev_tune-parent.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-parent-v3.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-parent-e4.json`
- `data/eval/complex-pdf-reader-evidence-dev_tune-parent1.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-parent1-v3.json`
