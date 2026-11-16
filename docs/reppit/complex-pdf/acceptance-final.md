# 最终验收报告（API 侧）

## 状态

- **API 侧验收完成；客户本地满血版待复验。**
- blind-v2 已冻结并只跑一次；E3+E4 冻结。
- 本地结果出来前，不能写“客户环境最终通过”。

## 数据集

- blind-v2：40 题 / 140 选项，五类各 8 题（4 multi / 2 mcq / 2 tf）。
- A/B 独立标注：Kappa=1.0，答案一致 40/40；C 抽检通过。
- 冻结哈希：
  - questions `b22628d1…a4ef5f`
  - labels `deb739df…619918`
  - split `ba85fd7e…f0f2817`
- 运行记录：`data/eval/blind-v2/blind_run.json`。

## blind-v2 结果（API）

| 指标 | reader-v3 baseline | E3+E4 |
| --- | ---: | ---: |
| 选项 accuracy | 94.3% | **95.7%** |
| 选项 macro-F1 | 96.4% | **97.2%** |
| 答案 exact | 34/40（85.0%） | **35/40（87.5%）** |
| 答案 micro-F1 | 96.1% | **96.8%** |
| 答案 exact 95% CI | — | 73.9%–94.5%（Wilson） |
| 选项 accuracy 95% CI | — | 91.0%–98.0%（Wilson） |
| 弃权 | 2/40 | 2/40 |
| 引用有效 | 196/196 | 196/196 |

## parity 40 最终回归（API）

| 指标 | reader-v3 baseline | E3+E4 |
| --- | ---: | ---: |
| 选项 accuracy | 72.7% | **81.3%** |
| 选项 macro-F1 | 80.8% | **85.5%** |
| 答案 exact | 14/30 | **16/30（53.3%）** |
| 答案 micro-F1 | 82.1% | **84.3%** |

## test 38 回归（已观察）

E3+E4：选项 86.4%/89.5%，答案 23/29（79.3%），micro-F1 92.0%。

## blind-v2 剩余错误

- `v2_c01 A`：supported → insufficient（答案漏 A）。
- `v2_c04 D`：contradicted → insufficient（答案仍对）。
- `v2_i05 C`：contradicted → supported（导致 mcq 弃权）。
- `v2_i06 B`：supported → insufficient（导致 mcq 弃权）。
- `v2_g03 B`：supported → contradicted（答案漏 B）。
- `v2_g01 D`：supported → insufficient（答案漏 D）。

共 6 个选项错误，其中 5 个影响答案。

## 结论

1. blind-v2 API 侧：选项 macro-F1 97.2%，答案 exact 87.5%、micro-F1 96.8%；比 baseline 小幅提升。
2. parity/test 回归均保持正向；E3 是主要增益，E4 在 blind-v2 上无额外答案增益。
3. 当前系统在 40 题盲测上达到可用水平，但样本仍小；95% CI 需按题 bootstrap。
4. 客户本地满血版尚未正式跑；不能把 API 数字直接作为客户验收结论。
5. 不再根据 blind-v2/parity 改 prompt/检索；如需改，升 reader-v4 并重新冻结。

## 本地最终验收步骤

1. 客户本地满血版跑 blind-v2 40 题 + parity 40 题各一次。
2. 用同一 reader-v3 + E3+E4、同一证据、同一 lock。
3. 比较：JSON 合法率 ≥99%、判定一致率 ≥90%、答案差值 ≤3pp、引用有效率 ≥90%、P95 延迟。
4. 达标后把本报告状态改为“最终通过”；不达标则记录差异，不改 blind-v2。

## 文件

- `data/eval/blind-v2/`
- `docs/reppit/complex-pdf/blind-v2-manifest.json`
- `docs/reppit/complex-pdf/blind-v2-lock.json`
- `docs/reppit/complex-pdf/blind-v2-run.json`
- `data/eval/complex-pdf-reader-judgments-blind_v2-v3.json`
- `data/eval/complex-pdf-reader-judgments-blind_v2-e4.json`
- `data/eval/complex-pdf-reader-evidence-e4-blind_v2.json`
- `docs/reppit/complex-pdf/blind-v2-audit.md`
