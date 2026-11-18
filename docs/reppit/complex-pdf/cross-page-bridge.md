# 跨页缝合试验：eval-only bridge index

## 结论

按当前保守触发条件生成跨页 bridge chunk，**没有提升 dev_tune**；暂不采纳。

- 建立了 5 类文档的 bridge 索引副本，原索引不变。
- 只生成 263 个 bridge；财报为 0，说明触发条件对页眉/页脚/表格过严。
- dev_tune 只有 3 道题命中 bridge 证据；严格证据覆盖仍为 45/58（77.6%），没有增加。
- bridge + E3/E4：选项 80.4%/83.3%，答案 8/14；低于原 E3/E4 的 89.3%/90.8%、11/14。

## 实现

新增 `.cache/build-bridge-index.py`：

- 对每个 pilot DB 复制出 `*-bridge/vectors.db`，不改原库。
- 以页为单位，取第 N 页最后一个 chunk 的尾部 300 字 + 第 N+1 页第一个 chunk 的头部 300 字。
- 触发条件：页尾无终止标点、页头不像新章节/列表/页脚、排除目录点线/表格样文本、行长度和数字比例约束。
- bridge metadata：`page`、`pages=[N,N+1]`、`page_start/page_end`、`bridge=true`、`boundary=sentence`。
- `reader-evidence.py` 新增 `--bridge`，并使用独立 bridge 索引；bridge 命中时保留最多 2 条，避免被 20 条上限挤掉。

## 生成结果

| collection | 原 chunk | bridge |
| --- | ---: | ---: |
| research | 2420 | 17 |
| financial_reports | 9807 | 0 |
| insurance | 1084 | 30 |
| financial_contracts | 13227 | 211 |
| regulatory | 6227 | 5 |
| regulatory_supplement | 357 | 0 |
| **合计** | — | **263** |

假阳性样本仍存在：释义表、目录点线、页眉页脚会被误判为跨页正文。财报 0 条说明当前规则又会漏掉大量真实边界，触发精度和召回都不够。

## dev_tune 结果

| 配置 | 选项 acc | 选项 macro-F1 | 答案 exact | 答案 micro-F1 |
| --- | ---: | ---: | ---: | ---: |
| 原 reader-v3 baseline | 80.4% | 86.1% | 9/14 | 92.1% |
| **原 E3+E4（当前默认）** | **89.3%** | **90.8%** | **11/14** | **95.4%** |
| bridge baseline | 75.0% | 81.0% | 8/14 | 88.9% |
| bridge + E3 | 76.8% | 81.8% | 8/14 | 88.9% |
| bridge + E3/E4 | 80.4% | 83.3% | 8/14 | 88.9% |

严格证据覆盖：

| 配置 | 覆盖 | 全选项覆盖 | bridge 证据 |
| --- | ---: | ---: | ---: |
| 原 dense | 45/58（77.6%） | 9/17 | 0 |
| bridge | 45/58（77.6%） | 9/17 | 4 |

bridge 命中的题：`fc_a_009`、`ins_a_014`、`res_a_017`。其中 `ins_a_014` 的桥接证据把 D 从 contradicted 推向 supported，反而增加错误。

## 判断

- 当前触发条件下，bridge 既没有补到缺失证据，又会把释义表/目录/页眉等噪声带进 Reader。
- 财报 0 条说明“未闭合表格/跨页行”根本没被覆盖；需要表格检测，而不是文本启发式。
- dev_tune 中真正的跨页答案很少，这次试验对“跨页缝合有没有用”是**低功效**的，不能据此完全否定。
- 当前不建议产品化；应先在专门的跨页测试集上验证。

## 下一步（如果继续）

1. 建 20–30 道**专门跨页题**，人工确认答案确实跨页，再评 bridge。
2. 先做 PDF 表格检测：`table_id/header/row/page`，解决“未闭合表格”触发。
3. 去掉页眉/页脚/页码后再判断边界；用字体/字号/缩进而不是纯标点。
4. 增加误缝合率指标；bridge 命中不等于正确，必须看 Reader 是否因此变好。
5. 只对高置信句子续写启用，表格/编号列表单独开关。

## 复现

```powershell
& .\.venv\Scripts\python.exe -X utf8 .cache\build-bridge-index.py --force
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --bridge
```

产物：

- `data/eval/complex-pdf-pilot-*-bridge/vectors.db`
- `data/eval/complex-pdf-reader-evidence-dev_tune-bridge.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-bridge-e4.json`
