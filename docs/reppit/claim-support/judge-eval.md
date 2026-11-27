# Evaluation: semantic LLM judge

- 日期：2026-11-27
- 模型：`opencode-go/deepseek-v4.1-flash`
- 数据集：`tests/fixtures/claim_support/cases.jsonl`（36 例）
- 脚本：`scripts/eval_claim_judge.py`
- 原始结果：`data/eval/claim_judge/results.jsonl`（gitignored）

## 做法

对每个 case，把 `claim` + **被引用的 evidence** 发给 reader 模型，要求只输出：

```json
{"verdict": "supported | unsupported", "reason": "<short>"}
```

规则：允许 paraphrase；矛盾、数字/单位/主体错误、无证据都判 unsupported；不得使用外部知识。
每次调用一次，串行执行，记录耗时。

## 结果

| 指标 | 词面 checker | LLM judge |
| --- | ---: | ---: |
| supported recall | 9/13 (0.69) | **13/13 (1.00)** |
| contradiction rejection | 20/20 (1.00) | **20/20 (1.00)** |
| unchecked 处理 | 3/3 unchecked | 3/3 unsupported |
| false positives | 0 | **0** |
| false negatives | 4（全部 paraphrase） | **0** |
| errors | 0 | 0 |

分类：

| 类别 | judge 结果 |
| --- | --- |
| exact | 7 supported |
| wrong_number | 5 unsupported |
| wrong_unit | 4 unsupported |
| missing_subject | 4 unsupported |
| negation | 3 unsupported |
| direction | 4 unsupported |
| paraphrase | 4 supported（词面版全部漏报） |
| unchecked | 3 unsupported |
| multi_evidence | 2 supported |

延迟（36 次调用，串行）：

```text
mean 9.13s
p50  9.03s
max  10.53s
总耗时约 5.5 分钟
```

## 解读

- 在这个 36 例合成集上，LLM judge 补上了词面 checker 的 4 个 paraphrase 漏报，且没有引入 false positive。
- 这证明“语义判断”本身是可行的，但**不证明**它在真实答案上也稳定：
  - 样本只有 36 条，claim 较短；
  - 单模型、单次运行；LLM judge 可能受 prompt/顺序影响；
  - 没有覆盖长答案、多 claim、矛盾证据并存、跨文档冲突；
  - 9 秒/claim 的延迟不适合作为默认运行时检查。
- 结论：**词面 checker 继续做默认安全网；LLM judge 作为离线/可选复核，不进入默认路径。**

## 建议

1. **默认路径不变**：`submit_answer` 继续用 `lexical_numeric_v2`，0 FP、可解释、无模型依赖。
2. **Agent 协议增强**：要求 agent 在 `submit_answer` 前对每个 claim 做一次语义自检；`claims` 必须逐句给出引用。这样利用 agent 自身模型，不增加服务端依赖。
3. **可选 judge**：只有在明确需要“语义复核”时，才离线/显式调用 judge；不要把外部 LLM 变成默认依赖。
4. 若未来要接运行时 judge，先满足：
   - 用真实 reader 答案扩到 ≥100 claim；
   - 双次运行一致性 ≥90%；
   - 单 claim 延迟和成本可接受；
   - judge 不可用时能回退到词面 checker。

## 复现

```powershell
python scripts/eval_claim_judge.py --limit 2   # smoke
python scripts/eval_claim_judge.py             # 36 例
python scripts/eval_claim_judge.py --json
```

脚本会跳过 `data/eval/claim_judge/results.jsonl` 中已有的 id，可断点续跑。
