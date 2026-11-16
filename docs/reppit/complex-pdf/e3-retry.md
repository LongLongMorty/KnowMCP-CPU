# E3：Reader-guided Retry（dev_tune）

## 方法

- 只对 reader-v3 判 `insufficient` 的选项触发。
- 每选项最多 2 次定向查询：
  1. 有分解 facts 时，用 clause/metric + 实体 path prefix；
  2. 否则用选项文本 + 题目 `doc_ids` path prefix。
- 合并原证据 + 新证据（按 source/page 去重，最高分优先，最多 20 条），再用同一 reader-v3 prompt 判一次。
- 判断题（tf）对整句做 1–2 次定向查询，合并 A/B 证据后重判。
- 不改 prompt、不改 reader 参数；test/parity 未使用。

## 结果（dev_tune 17 题）

| 指标 | v3 baseline | E3 | 变化 |
| --- | ---: | ---: | ---: |
| 选项 accuracy | 80.4% | **87.5%** | +7.1pp |
| 选项 macro-F1 | 86.1% | **90.1%** | +4.0pp |
| 答案 exact | 9/14 | **10/14** | +1 |
| 答案 micro-F1 | 92.1% | **93.8%** | +1.7pp |
| 答案 macro-F1 | 81.8% | **89.0%** | +7.2pp |
| 弃权 | 2/14 | 1/14 | -1 |

- 触发重判：12 个单元（含 1 个 tf 题），24 次唯一检索调用。
- 修正 4 个选项：`fin_a_009 C`、`fin_a_014 A`、`reg_a_003 A/B`。
- 答案级修正：`reg_a_003`（tf）从弃权变为 A。
- 8 个重判单元仍 `insufficient`，说明补查查询/证据仍不足。

## 结论

1. E3 有效但增益有限：选项 macro +4pp、答案 micro +1.7pp；成本很低（24 次检索）。
2. 主要收益来自“已有证据但 reader 保守”的选项；对完全无证据的选项（如部分法规/合同）补查一次不够。
3. 下一步 E4：对检索 miss 的选项做邻页/上下文扩展；可与 E3 的证据包合并，但单独记录归因。

## 复现

```text
.\.venv\Scripts\python.exe -X utf8 .cache\e3-retry.py
```

输出：

- `data/eval/complex-pdf-reader-evidence-e3-dev_tune.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-e3.json`

## 限制

- 只在 dev_tune 17 题验证；test/parity 未跑。
- E3 的查询策略是规则式（facts 优先、否则选项+文档前缀），不是学习型 agent。
- 8 个重判单元仍 insufficient；需要 E4 或更强的查询生成。
- 答案级样本仅 14 题，exact 的波动较大；以选项 macro-F1 和 micro-F1 为主。
