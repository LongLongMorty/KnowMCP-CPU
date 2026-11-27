# Evaluation: claim support 校准集

- 日期：2026-11-27
- 数据集：`tests/fixtures/claim_support/cases.jsonl`
- 脚本：`scripts/eval_claim_support.py`
- 方法：`lexical_numeric_v2`（数字、单位、IDF 词面覆盖、否定、方向词）

## 数据集

36 个带标签样例。标签是语义标签，不是当前实现的输出：

| 类别 | 数量 | gold | 目的 |
| --- | ---: | --- | --- |
| exact | 7 | supported | 精确句、数字、百分比、表格行、否定一致 |
| wrong_number | 5 | unsupported | 改数字、年份、百分比 |
| wrong_unit | 4 | unsupported | 万元/元、%/‰、美元/元、亿元/万元 |
| missing_subject | 4 | unsupported | 主题/实体/概念不匹配 |
| negation | 3 | unsupported | 未/无/not 与证据相反 |
| direction | 4 | unsupported | 增长/下降、增加/减少、流入/流出、高于/低于 |
| paraphrase | 4 | supported | 语义支持但词面不同，用于测量漏报 |
| unchecked | 3 | unchecked | 无证据、过短、无引用 |
| multi_evidence | 2 | supported | 多引用中选出含正确数字的 chunk |

## 结果（当前阈值 0.8 / 0.5）

```text
cases: 36
supported recall: 9/13 (0.69)
contradiction rejection: 20/20 (1.00)
unchecked correct: 3/3
false positives: 0
false negatives: 4
abstentions: 0
```

分类：

| 类别 | 预测 |
| --- | --- |
| exact | 7 supported |
| wrong_number | 5 unsupported |
| wrong_unit | 4 unsupported |
| missing_subject | 3 unsupported + 1 partial |
| negation | 3 partial |
| direction | 4 partial |
| paraphrase | 4 unsupported |
| unchecked | 3 unchecked |
| multi_evidence | 2 supported |

结论：

- **没有 false positive**：所有 contradiction 类别（20/20）都没有被报告为 supported；
- **4 个 false negative 全部是 paraphrase**：语义支持、词面不同；
- **unchecked 全部正确**：没有把“无法检查”当成 supported。

## 阈值扫描

`python scripts/eval_claim_support.py --sweep`：

| supported / partial | FP | FN | contradiction | supported recall |
| --- | ---: | ---: | ---: | ---: |
| 0.80 / 0.50（当前） | 0 | 4 | 20/20 | 0.69 |
| 0.80 / 0.60 | 0 | 4 | 20/20 | 0.69 |
| 0.70 / 0.50 | 0 | 4 | 20/20 | 0.69 |
| 0.70 / 0.60 | 0 | 4 | 20/20 | 0.69 |
| 0.80 / 0.40 | 0 | 4 | 20/20 | 0.69 |
| 0.40 / 0.30 | 2 | 4 | 18/20 | 0.69 |
| 0.25 / 0.15 | 2 | 3 | 18/20 | 0.77 |

降低阈值到 0.40/0.30 时，先出现 2 个 wrong-subject false positive
（`msubj-en`、`msubj-entity`），paraphrase recall 没有提升；降到 0.25/0.15 才多抓到
1 个 paraphrase（`para-zh-profit`），但仍然有 2 个 false positive。

**决策：保持 0.8 / 0.5。** 降阈值是在用“错误主题也可能 supported”换极少的 paraphrase 召回，
不划算；paraphrase 需要语义模型，而不是继续调词面阈值。

## 校准发现的真实误报

首轮数据集运行时，`dir-inflow`（claim `净流入` vs 证据 `净流出`）被词面覆盖判为
supported（coverage 0.89），是一个危险的方向相反错误。

修复：

- 新增方向词冲突检查：增长/下降、增加/减少、上升/下降、提高/降低、盈利/亏损、
  流入/流出、高于/低于、扩大/缩小，以及英文 increase/decrease、rise/fall、
  higher/lower、profit/loss、inflow/outflow、growth/decline；
- 只在**最佳证据句**上检查；若证据句同时包含两个方向，不报冲突（避免把
  “营收增长但利润下降”这类对比句误伤）；
- 冲突结果：`status=partial`、`reason=direction_unverified`；
- method 从 `lexical_numeric_v1` 升为 `lexical_numeric_v2`。

修复后 contradiction 20/20，`dir-inflow` 变为 partial。

## 结论与边界

- 当前确定性检查适合作为**默认安全网**：数字、单位、方向、否定和明显无主题的 claim
  都能被拦住；代价是 paraphrase 漏报。
- 不把 paraphrase 判为 supported 是**保守选择**：false negative 让 agent 复核，
  false positive 才会把错误答案放过去。
- 未覆盖：同义词/改写、反义词表之外的方向、跨语言、单位换算（`1.2亿元` vs
  `120,000,000元`）、review/abstain 表格质量联动。
- 若 paraphrase 漏报成为主要问题，下一步应做 NLI/LLM judge，并用更大的标注集校准；
  不应继续降低词面阈值。

## 复现命令

```powershell
python scripts/eval_claim_support.py
python scripts/eval_claim_support.py --json
python scripts/eval_claim_support.py --sweep
pytest tests/test_claim_support_eval.py tests/test_claims.py -q
```
