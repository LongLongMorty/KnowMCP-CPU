# DeepSeek Reader 结果（Phase 3，API 侧，v2）

> 后续 reader-v3 已加入文档身份与抽取/计算 prompt：test exact 48.3%→65.5%，micro-F1 79.2%→84.9%。v3 结果见 `reader-v3.md`；本文件保留 v2 历史对照。

## 配置

- 后端：DeepSeek 官方 API（`https://api.deepseek.com`）
- 模型：`deepseek-flash`
- 模型版本：`DeepSeek-V4.1-Flash-1017`
- Prompt：`reader-v2`（逐选项/判断题；只允许使用证据；严格 JSON；最多 2 条引用）
- temperature=0，max_tokens=1200，单选项证据上限 10,000 字符
- 输出：`data/eval/complex-pdf-reader-judgments-{split}.json`

## 运行集

| 集 | 题数 | 用途 | 是否调参 |
| --- | ---: | --- | --- |
| dev_tune | 17 | prompt 迭代 | 是 |
| parity | 40 | API/本地一致性 + 验证 | 否 |
| test | 38 | 最终 API 验收（只跑一次） | 否 |

test 已运行一次；reader-v2 冻结，不再根据 test 改 prompt。检索证据覆盖：test 93/125 选项、全选项 19/38 题。

## 结果

| 集 | 选项 accuracy | 选项 macro-F1 | 答案 exact | 答案 micro-F1 | 弃权 | 引用有效 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| dev_tune | 73.2% | 80.1% | 8/14（57.1%） | 88.9% | 2/14 | 79/79（100%） |
| parity | 64.1% | 72.8% | 10/30（33.3%） | 77.6% | 6/30 | 181/182（99.45%） |
| **test** | **70.4%** | **79.4%** | **14/29（48.3%）** | **79.2%** | **6/29** | **179/180（99.44%）** |

test 答案级：已作答 23，已作答准确率 60.9%，micro precision 95.2%、recall 67.8%、macro-F1 69.7%。

### test 分类

| 类别 | 选项 accuracy | 选项 macro-F1 | 答案 exact | 答案 micro-F1 |
| --- | ---: | ---: | ---: | ---: |
| 研究 | 76.2% | 86.3% | 3/4 | 87.5% |
| 财务 | 73.9% | 86.2% | 3/5 | 71.4% |
| 保险 | 57.7% | 69.7% | 2/6 | 66.7% |
| 合同 | 75.0% | 78.3% | 3/7 | 81.5% |
| 法规 | 70.4% | 77.1% | 3/7 | 84.6% |

### test 选项混淆

- supported：TP 54，误判 contradicted 5，insufficient 16。
- contradicted：TP 34，误判 supported 2，insufficient 14。

## 结论

1. **DeepSeek reader 可用**：test 选项 macro-F1 79.4%，答案 micro-F1 79.2%；比 R0（57.9% / 答案 15.9%）显著提升。
2. **主要问题是保守/弃权**：test 有 30/125（24%）选项判 insufficient；答案级 6/29 弃权。precision 95.2% 但 recall 67.8%，说明它偏向“证据不足”。
3. **exact match 低于 micro-F1**：多选经常只差一个选项；exact 48.3% 但 micro 79.2%，报告必须同时给两个口径。
4. **保险仍最难**：选项 accuracy 57.7%、macro 69.7%；产品条款/主体指代是主要原因。
5. **引用质量高**：99.4% 的 citation 能在证据中找到 source/page/quote；未发现编造引用。
6. **parity 低于 test**：parity 是未调参的验证子集，64.1%/72.8%；test 70.4%/79.4%。两者都保留，不用 test 反向调参。

## 本地满血版 parity（待跑）

客户环境用同版本满血 DeepSeek，执行同一 reader-v2、同一证据：

```text
$env:READER_BASE_URL="http://<local-deepseek>:<port>"
$env:READER_MODEL="deepseek-flash"
$env:READER_API_KEY="<local-key>"

.\.venv\Scripts\python.exe -X utf8 .cache\reader-deepseek.py `
  --split parity `
  --evidence data/eval/complex-pdf-reader-evidence.json `
  --output data/eval/complex-pdf-reader-judgments-parity-local.json
```

比较 API 与本地：

- JSON 合法率
- 选项判定一致率（supported/contradicted/insufficient）
- 答案 exact / micro-F1 差值
- 引用有效率
- P95 延迟

门槛：JSON ≥99%、判定一致率 ≥90%、答案差值 ≤3pp、引用有效率 ≥90%。

## 复现

```text
.\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split test
.\.venv\Scripts\python.exe -X utf8 .cache\reader-deepseek.py --split test --evidence data/eval/complex-pdf-reader-evidence-test.json
.\.venv\Scripts\python.exe -X utf8 .cache\reader-eval.py
```

输出：

- `data/eval/complex-pdf-reader-judgments-dev_tune-v2.json`
- `data/eval/complex-pdf-reader-judgments-parity.json`
- `data/eval/complex-pdf-reader-judgments-test.json`
- `data/eval/complex-pdf-reader-eval.json`

test 用量：prompt 432,498 / completion 69,441 / total 501,939 tokens。

## 限制

- test 已用于 API 验收；后续改 prompt 必须升 `reader-v3` 并重新冻结，不能再用同一 test 调参。
- 本地满血版 parity 尚未跑；API 结果不能直接当客户环境结果。
- 答案键来自人工标签；含 insufficient 的题只做选项级。
- 多选 exact match 口径严格；micro-F1 更接近实际可用性。
- 证据上限 10,000 字符；超长条款可能被截断。
