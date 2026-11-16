# E3+E4 test 回归（已观察集，不是盲测）

## 结果

| 指标 | reader-v3 | E3 | E3+E4 |
| --- | ---: | ---: | ---: |
| 选项 accuracy | 74.4% | 84.8% | **86.4%** |
| 选项 macro-F1 | 82.0% | 88.2% | **89.5%** |
| 答案 exact | 19/29（65.5%） | 23/29（79.3%） | **23/29（79.3%）** |
| 答案 micro-F1 | 84.9% | 92.0% | **92.0%** |
| 答案 macro-F1 | 78.5% | 89.5% | **89.5%** |
| 弃权 | 4/29 | 1/29 | **1/29** |

- E3：28 个重判单元、56 次唯一检索调用。
- E4：14 个邻页扩展单元、14 次 reader 调用。
- E4 主要修 option 级 contradicted，答案级没有新增修正。

## 分类（E3+E4）

| 类别 | 选项 accuracy | 选项 macro-F1 | 答案 exact | 答案 micro-F1 |
| --- | ---: | ---: | ---: | ---: |
| 研究 | 95.2% | 96.7% | 4/4 | 100% |
| 财务 | 95.7% | 98.2% | 4/5 | 94.1% |
| 保险 | 80.8% | 87.1% | 5/6 | 90.9% |
| 合同 | 82.1% | 83.6% | 5/7 | 89.7% |
| 法规 | 81.5% | 84.3% | 5/7 | 88.9% |

## 结论

1. E3 是主要增益：test 选项 74.4%→84.8%，答案 exact 65.5%→79.3%，micro 84.9%→92.0%。
2. E4 小幅提升选项 macro（88.2%→89.5%）、答案指标不变；作为低成本补丁保留。
3. test 是**已观察回归**，不是盲测；不能据此宣称无偏泛化。
4. parity 40 仍未使用，继续锁定到最终验收。
5. 剩余错误：选项 17 个、答案 6 个；法规/合同仍是主要缺口。再调优应针对查询生成/跨文档证据，而不是继续加邻页半径。

## 复现

```text
$env:READER_THINKING="enabled"
$env:READER_MAX_TOKENS="4000"

.\.venv\Scripts\python.exe -X utf8 .cache\e3-retry.py --split test
.\.venv\Scripts\python.exe -X utf8 .cache\e4-neighbor.py --split test
```

输出：

- `data/eval/complex-pdf-reader-evidence-e3-test.json`
- `data/eval/complex-pdf-reader-judgments-test-e3.json`
- `data/eval/complex-pdf-reader-evidence-e4-test.json`
- `data/eval/complex-pdf-reader-judgments-test-e4.json`

## 限制

- test 已用于 v2/v3/E3/E4，只能作回归，不是最终盲测。
- 未跑 parity；未做独立人工复核。
- 答案级 29 题，exact 仍有波动；以 micro-F1 和选项 macro-F1 为主。
