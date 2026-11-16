# Reader v3：文档身份 + 抽取/计算 Prompt

> 后续 E3+E4 在 test 回归上把选项 macro-F1 提到 89.5%、答案 exact 提到 23/29、micro-F1 提到 92.0%。见 e3e4-test.md。

## 改动（E1 + E2）

1. **证据块加文档身份**
   - 生成 `data/eval/complex-pdf-doc-identities.json`。
   - 保险：`2.pdf（国寿增益宝）`
   - 合同：`text01_part1.pdf（广东省广晟控股集团有限公司）`
   - 财务：`annual_byd_2025_report（比亚迪 2025）`
   - 法规：文件名/法规标题。
   - 证据头变为 `[1] 2.pdf（国寿增益宝） p.6`。

2. **Prompt v3**
   - 先找最相关证据句，再比对主体/数字/条件/否定关系。
   - 计算题允许写算式，`reason` 放宽到 200 字。
   - 明确“不要仅因缺少产品全名判 insufficient；题干已限定主体可用于解释证据指代”。

3. **生成参数**
   - `temperature=0`，`max_tokens=4000`，`thinking=enabled`，`max_evidence_chars=10000`。
   - 曾试 `thinking=disabled`：dev_tune 变快且分数尚可，但 parity 明显下降（60.2%/70.8%，答案 9/30），已弃用。

## 对比（v2 → v3）

| 集 | 选项 accuracy | 选项 macro-F1 | 答案 exact | 答案 micro-F1 | 引用有效 |
| --- | ---: | ---: | ---: | ---: | ---: |
| dev_tune v2 | 73.2% | 80.1% | 8/14 | 88.9% | 100% |
| **dev_tune v3** | **80.4%** | **86.1%** | **9/14** | **92.1%** | **98.8%** |
| parity v2 | 64.1% | 72.8% | 10/30 | 77.6% | 99.45% |
| **parity v3** | **72.7%** | **80.8%** | **14/30** | **82.1%** | **96.2%** |
| test v2 | 70.4% | 79.4% | 14/29 | 79.2% | 99.44% |
| **test v3** | **74.4%** | **82.0%** | **19/29（65.5%）** | **84.9%** | **98.0%** |

test v3 已作答 25/29，已作答准确率 76.0%，弃权 4。

### test v3 分类

| 类别 | 选项 accuracy | 选项 macro-F1 | 答案 exact | 弃权 |
| --- | ---: | ---: | ---: | ---: |
| 研究 | 81.0% | 90.1% | 3/4 | 1 |
| 财务 | 73.9% | 86.2% | 3/5 | 1 |
| 保险 | 69.2% | 77.7% | 5/6 | 0 |
| 合同 | 82.1% | 83.6% | 5/7 | 0 |
| 法规 | 66.7% | 73.2% | 3/7 | 2 |

## 结论

1. E1+E2 有效：test exact 从 48.3% 升到 **65.5%**，micro-F1 从 79.2% 升到 **84.9%**，选项 macro-F1 从 79.4% 升到 **82.0%**。
2. 保险改善最大：answer 2/6 → **5/6**；合同 3/7 → **5/7**；研究/财务也提升。
3. `thinking=disabled` 不是更优：虽然快，但 parity 退化，最终保留 `thinking=enabled + max_tokens=4000`。
4. 剩余弱项是法规（66.7%/73.2%，answer 3/7）和保险引用（40/43 有效）；仍需 E3 reader-guided retry / E4 邻页扩展。
5. test v3 已跑一次；reader-v3 冻结，不再用 test 调 prompt。

## 复现

```text
.\.venv\Scripts\python.exe -X utf8 .cache\build-doc-identities.py

$env:READER_THINKING="enabled"
$env:READER_MAX_TOKENS="4000"

.\.venv\Scripts\python.exe -X utf8 .cache\reader-deepseek.py --split test `
  --evidence data/eval/complex-pdf-reader-evidence-test.json `
  --output data/eval/complex-pdf-reader-judgments-test-v3-think.json

.\.venv\Scripts\python.exe -X utf8 .cache\reader-eval.py
```

输出：

- `data/eval/complex-pdf-doc-identities.json`
- `data/eval/complex-pdf-reader-judgments-{dev_tune,parity,test}-v3-think.json`
- `data/eval/complex-pdf-reader-eval-v3.json`

## 限制

- 文档身份对部分合同封面/OCR 页只能回退到“第 N 份文档”；已知 `text12/text13` 无对应 PDF。
- 引用有效率从 99.4% 降到 98.0%，主要是个别 quote 与原文空格/截断差异。
- test 已用于 v2 和 v3；后续 reader-v4 必须重新评估，不能再根据 test 改 prompt。
- 本地满血版 parity 仍未跑。
