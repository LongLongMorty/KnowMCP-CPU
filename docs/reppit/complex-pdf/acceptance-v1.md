# 验收记录 v1（E3+E4 冻结，API 侧）

## 1. 新盲测集 blind-v1

- 10 题、40 个选项，五类各 2 题。
- 在任何 reader 运行前冻结；labels/questions/split SHA-256 记录在 `blind-v1-manifest.json`。
- 只跑一次，未用于调优。
- 覆盖：研究/财务/保险/合同/法规各 2 题；全部多选。

## 2. blind-v1 结果

| 指标 | reader-v3 baseline | E3+E4 |
| --- | ---: | ---: |
| 选项 accuracy | 85.0% | **97.5%** |
| 选项 macro-F1 | 87.3% | **97.0%** |
| 答案 exact | 8/10（80.0%） | **9/10（90.0%）** |
| 答案 micro-F1 | 94.6% | **98.3%** |
| 弃权 | 1/10 | **0/10** |

唯一错误：`blind_g02 B`。题面“日志至少留存六个月”由一般条款支持，但 reader 取到“提供/委托处理个人信息、重要数据的日志至少三年”的条款，误判为 contradicted；属于证据选择/条款冲突，不是标签错误。

## 3. parity 40 最终回归（API）

| 指标 | reader-v3 baseline | E3+E4 |
| --- | ---: | ---: |
| 选项 accuracy | 72.7% | **81.3%** |
| 选项 macro-F1 | 80.8% | **85.5%** |
| 答案 exact | 14/30（46.7%） | **16/30（53.3%）** |
| 答案 micro-F1 | 82.1% | **84.3%** |
| 弃权 | 4/30 | 3/30 |

parity 是 locked regression，已观察过 v2/v3；不是干净盲测。最终客户本地满血版仍需复跑。

## 4. test 38 回归（已观察）

| 指标 | reader-v3 | E3+E4 |
| --- | ---: | ---: |
| 选项 accuracy | 74.4% | **86.4%** |
| 选项 macro-F1 | 82.0% | **89.5%** |
| 答案 exact | 19/29 | **23/29（79.3%）** |
| 答案 micro-F1 | 84.9% | **92.0%** |

test 已用于 v2/v3/E3/E4，只能作回归，不是盲测。

## 5. 结论

1. E3+E4 已冻结；blind-v1 答案 9/10、micro-F1 98.3%，parity 回归 macro 85.5%、micro 84.3%。
2. E3 是主要增益；E4 是低成本补丁。test/parity 均体现同方向提升。
3. blind-v1 只有 10 题，exact 90% 的置信区间很宽；不能把 97.5% 选项 accuracy 当成大样本泛化。
4. 当前验收仍是 **API 侧**；客户本地满血版 DeepSeek 尚未跑 blind/parity。
5. 不再根据 blind-v1 或 parity 结果改 prompt/检索；如需改动，升 reader-v4 并重新冻结盲测。

## 6. 交付物

- `data/eval/blind-v1/`（questions/labels/split/manifest/run）
- `docs/reppit/complex-pdf/blind-v1-manifest.json`
- `docs/reppit/complex-pdf/blind-v1-run.json`
- `data/eval/complex-pdf-reader-judgments-blind-v3.json`
- `data/eval/complex-pdf-reader-judgments-blind-e4.json`
- `data/eval/complex-pdf-reader-judgments-parity-e4.json`
- `data/eval/complex-pdf-reader-evidence-{blind,e3-blind,e4-blind}.json`
- `docs/reppit/complex-pdf/parity-final-run.json`

## 7. 客户本地最终验收

在本地满血版上按顺序跑：

1. blind-v1（10 题）
2. parity 40（只跑一次）
3. 对比 API/本地：JSON 合法率、判定一致率、答案差值、引用有效率、P95 延迟

门槛：JSON ≥99%、判定一致率 ≥90%、答案差值 ≤3pp、引用有效率 ≥90%。

本地结果出来前，不能把 API 的 blind/parity 数字直接当客户验收结论。
