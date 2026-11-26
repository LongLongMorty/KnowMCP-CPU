# 实验设计：`table_quality` 是否降低 reader 错误率

- 状态：设计完成，待确认后实现
- 关联：`research.md`（naive 采样结论）、`plan.md`
- 目标读者：实现者

## 1. 要回答的问题

`table_quality=review` 这个字段，**单独**放在检索结果里，能不能降低 reader 答错表格数字的概率？

不是问“能不能让模型更谨慎”。弃答率升高不算成功，只有**错误率下降**才算。

假设：

- **H1**：review 表上，带 `table_quality` 的 arm 错误率显著低于不带的 arm。
- **H0**：无差异，或只是弃答率升高。
- **H2（反例）**：字段让模型对本来能答对的表也弃答，可用性下降。

## 2. 已知事实（实测，2026-11-24）

| 事实 | 数值 | 影响 |
| --- | --- | --- |
| image 表总数 | 66 | 候选池上限 |
| 有问题的 image 表 | 65 张 / 668 题 | 题量充足 |
| 有 gold 答案的 image 题 | 40 题 / 4 张表（011、020、028、084） | gold 池很小 |
| grid 真实结构性错误 | 024（89%）、026（82%） | 只有 2 张 |
| 010 / 020 / 089 的 “错误” | 换行、连字符、全半角括号 | 属 cosmetic，reader 仍能答对 |
| 028 的 “错误” | 换行 + 括号 | cosmetic |
| 026 reader naive 实验 | 无 quality 组 3/4 答对 | 026 无区分度 |

结论：**现有 gold 池凑不出 10 个判别性 case**，直接开跑会得到“两组都答对”的无效结果。

## 3. 判别性 case 的定义

一个 `(表, 问题)` 对，同时满足：

1. **只看 grid 会答错**（grid-trusting reader 会给出错误数字）；
2. **原始 OCR 文本里能恢复正确答案**（verifying reader 能答对）。

只满足 1 不满足 2 的，是“无解 case”，只能测出弃答，测不出核对。  
只满足 2 不满足 1 的，无区分度。

## 4. 阶段 0：筛选（不需要新标注）

### 4.1 做法

对 66 张 image 表，每表取 3 道**结构敏感型**问题（优先 `extract` 里的“请提取 X 对应的值”，其次数值型 `thinking`），跑两个探测 arm：

| Arm | 输入 | 目的 |
| --- | --- | --- |
| G | 问题 + `table_grid`（Markdown 或 cells），**不给 raw OCR** | grid 单独是否答错 |
| R | 问题 + raw OCR 文本，**不给 grid** | raw OCR 单独是否能答对 |

判定：

```text
G 错 且 R 对   -> D 集（判别性 case），进入阶段 1
G 对           -> 丢弃（无区分度）
G 错 且 R 错   -> 丢弃（无解）
G/R 任一弃答    -> 记入 borderline，单独统计，不混入主实验
```

### 4.2 为什么每表 3 题

668 题全跑是 1336 次调用。每表 3 题约 198 次，成本可接受；筛选目的是**找到 10~20 个 D case**，不是评全量准确率。

### 4.3 预估产出

按 024/026 的结构错误率，66 张里预计有 5~10 张存在真实结构性错误，每张 3 题里约 1~2 题命中 → **D 集约 10~15 个**。若少于 8 个，进入 4.4 扩展。

### 4.4 扩展（仅在 D 集不足时）

从 6 张有 gold 的表自动生成题：

- 对齐 gold grid 与 parsed grid，找出 `norm(gold) != norm(parsed)` 且差异不是换行/连字符/全半角的 cell；
- 生成“表中「<行标签>」的「<列标签>」值是多少”，gold 取 gold cell；
- 用字符串匹配确认该值在 raw OCR 中存在（否则不满足条件 2）。

## 5. 阶段 1：主实验（配对设计）

每个 D case 跑两个 arm，**同一问题、同一证据，唯一差别是有没有 `table_quality` 块**：

| Arm | 输入 |
| --- | --- |
| Q | grid + raw OCR + `citation.location.table_quality` |
| N | grid + raw OCR |

### 5.1 固定条件

- prompt **naive**：不含“review 必须核对”之类指令（否则测的是协议，不是字段）；
- 输出 schema 不含 `review_flagged` 字段（否则暗示模型关注质量）；
- 模型：`opencode/deepseek-v4.1-flash-free`；
- 每 case 每 arm 跑 **k=3**，多数投票；3 次互不相同记 `unstable`。

### 5.2 指标

| 指标 | 定义 |
| --- | --- |
| **wrong rate（主指标）** | 输出数字且不等于 gold 的比例 |
| abstain rate | 输出 `insufficient` 的比例 |
| correct rate | 输出等于 gold 的比例 |
| unstable rate | k=3 内答案不一致的比例 |
| quality mention rate | reason 中出现 quality / review 的比例（只统计 Q arm） |

`unstable` 不计入 correct，也不计入 wrong，单独报告。

### 5.3 统计

- 配对：同一 case 的 Q 与 N 比较，用 McNemar（discordant pairs）；
- 比例区间用 Wilson CI；
- 显著性阈值 α=0.05，**双侧**。

## 6. 阶段 2：好表不能误伤

从 quality 为 `ok` 的表里抽 3~5 张，各 3 题（从 668 题里挑，答案由人工快速确认）：

- 只跑 Q arm 与 N arm 各 k=1（这是可用性检查，不是主假设）；
- 关注 **abstain rate**：Q arm 不应比 N arm 高出 15pp 以上。

目的：防止“默认 review”策略把所有表都推向弃答，把可用性做没了。

## 7. 判定规则（预注册，先写死再看结果）

| 结果 | 结论 | 下一步 |
| --- | --- | --- |
| D 集上 wrong rate 降幅 ≥10pp 且 McNemar p<0.05 | H1 成立 | 保留字段，并把 review 规则固化进 prompt/工具返回 |
| wrong rate 无显著变化，abstain rate 升 ≥15pp | H2 成立（只增加保守） | 字段对 reader 无效，转工具层强制或删除字段 |
| 两者都无显著变化 | 无差异 | 同上，且停止在 024/026 上继续调 |
| quality mention rate <20% | 模型根本没读字段 | 无论主指标如何，都说明字段位置/形式不对 |

## 8. 执行方式

### 8.1 批量调用

新增评测脚本 `scripts/eval_table_quality_reader.py`（**仅评测，不进生产路径**）：

```text
opencode run -m opencode/deepseek-v4.1-flash-free --format json
```

prompt 走 **stdin**，不放在命令行参数里（Windows 引号/长度限制）。

**本机环境坑（已解决，勿重复踩）**：全局 `~/.config/opencode/opencode.jsonc` 里写死了

```json
"shell": "C:/Users/.../AppData/Local/Microsoft/WindowsApps/pwsh.exe"
```

这是应用执行别名（0 字节 reparse point），`opencode run` 启动时会 `stat` 它并报
`EACCES: permission denied`，表现为 `Unexpected server error`。改 PATH 无效。

解决方式：在评测脚本自己的目录放一个 `opencode.json` 覆盖：

```json
{"$schema": "https://opencode.ai/config.json",
 "shell": "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"}
```

以该目录为 cwd 调用 CLI 即可。**不要修改用户的全局配置。**

注意：

- 该 CLI **不支持 temperature**，所以用 k=3 多数投票 + 配对设计缓解随机性；
- 每次调用有进程启动开销，198 + 60 + 30 ≈ **290 次**，预计 1~2 小时；
- 输出逐条落盘，支持断点续跑（按 `case_id + arm + run` 去重）。

### 8.2 不采用的方式

- 不用 subagent 扇出跑 290 次：会话管理成本高，且无法脚本化重跑；
- 不用 024/026 调阈值：它们只做 regression，不做 tuning。

## 9. 产物

| 文件 | 内容 |
| --- | --- |
| `data/multimodal_table_recognition/quality_reader_cases.jsonl` | 阶段 0 筛选结果（G/R 答案、D 判定） |
| `data/multimodal_table_recognition/quality_reader_results.jsonl` | 阶段 1/2 原始输出（case、arm、run、answer、reason） |
| `docs/reppit/table-quality/experiment-report.md` | 指标表、统计检验、判定 |

## 10. 风险

| 风险 | 缓解 |
| --- | --- |
| 模型在 G arm 里“猜对” | 视为无区分度丢弃，不硬凑；D 集不足则用 4.4 扩展 |
| gold 由 `agent:draft` 生成 | 只抽查 D 集涉及的 cell，不信任整份 gold |
| 单次采样噪声（已验证存在） | k=3 多数投票 + 配对检验 |
| CLI 无 temperature | 记录每次输出，报告 unstable rate |
| 66 张图里有非表格图 | 阶段 0 先过滤 `no_grid` |

## 11. Pilot 实际配置（2026-11-24）

| 项 | 实际 |
| --- | --- |
| 表 | 010、020、024、026、028、011、084（089 跳过） |
| case 数 | 21 |
| quality 分布 | `review` 6 张；`abstain` 2 张（011 confidence 0.173、084） |
| 题目来源 | 6 张结构 gold 自动生成单元格题；011/084 用 benchmark 题 |
| 调用量 | 21 × 2 arm × 1 run = 42 |

**089 跳过原因**：gold 的行标签是纯数字（1、2、3…），无法构造无歧义的行列问题。

**文本单元格判分**：归一化后允许标点/换行差异（`alnum_only` 相等或包含），否则 OCR 的全半角、`|` vs `/` 会被误判成结构错误。数字仍用严格数值比较。

**脚本**：`scripts/eval_table_quality_reader.py`，三阶段 `export / probe / report`，结果落 `data/multimodal_table_recognition/quality_reader/`。

## 12. 受控对抗集（方案 C，2026-11-24 追加）

### 12.1 为什么需要

Pilot（21 个真实 case）得到 **D=0**。原因是结构性的：

- G 与 R 来自同一次 OCR，grid 错位时 raw 文本通常也错位（024：两边都答错）；
- grid 正确时无区分度（020、026）；
- 合并单元格题两边都只能 `insufficient`（010）。

真实数据里“grid 错但 raw 可恢复”的 case 可能只有 1~3 个，凑不到统计所需样本。

### 12.2 构造方式

用程序生成表格，**人为制造静默错误**：

| 模式 | 做法 | 为什么危险 |
| --- | --- | --- |
| `shift` | 数据列整体右移一列，`YTD` 按移位后的值重算 | 表格内部自洽，没有算术破绽，只有 raw 文本能揭穿 |
| `swap` | 交换 `3Q2017` 与 `4Q2017` 两列的值，`YTD` 不变 | 求和仍然正确，肉眼和算术都看不出来 |

raw OCR 文本始终是正确的，行顺序正常。因此：

- **G**（只给 grid）会给出错误但合理的数字；
- **R**（只给 raw）能正确对齐并答对。

这满足判别性 case 的两个条件，且**不依赖真实数据里是否恰好存在这种错误**。

### 12.3 规模与判分

- 10 张合成表，每张 2 题 → 20 个 case；
- 每张表随机选一行、一列提问，gold 取真实值；
- 保证 grid 里对应位置的值 ≠ gold；
- 判分沿用 `matches()`（数字严格比较）。

### 12.4 局限（必须写进结论）

- 测的是**机制**：同样的错误下，quality 字段是否改变 reader 行为；
- 不代表真实 OCR 错误的分布，不能用来估计线上错误率；
- raw 文本比真实 OCR 干净，R 的成功率会偏高，属于乐观估计。

### 12.5 预注册判定

| 结果 | 结论 |
| --- | --- |
| Q 的 wrong rate 显著低于 N（McNemar p<0.05，降幅 ≥10pp） | 字段有因果效果，保留并固化 |
| Q 与 N 无差异 | 字段对 reader 无效，转工具层强制 |
| Q 的 wrong rate 更低但 abstain 大幅升高 | 字段把错误换成了弃答，按可用性损失评估 |

### 12.6 模型与成本（2026-11-24）

原计划使用 `opencode/deepseek-v4.1-flash-free`，但该模型免费额度已用尽
（subagent 返回 `Free usage limit reached`），CLI 调用会一直挂起直到超时。
改用同族付费模型：

```text
opencode-go/deepseek-v4.1-flash
```

- 同一 DeepSeek V4.1 Flash 家族，降低模型差异；
- 40 次调用（20 case × 2 arm）约 30 万 input token，成本约 **$0.05**；
- 扩到 k=3 仍在 $0.2 以内。

**教训**：免费模型额度耗尽时不会快速失败，而是长时间挂起。评测脚本必须
有单次调用超时 + 进程树清理（已实现 `taskkill /T /F`），否则会静默卡死。

### 12.7 结果（2026-11-24）

20 个 case，Q/N 各 1 次，模型 `opencode-go/deepseek-v4.1-flash`：

| 组 | 正确 | 错误 |
| --- | --- | --- |
| N（无 quality） | 0/20 | 20/20 |
| Q（`review`） | 3/20 | 17/20 |

`Q_only=3`、`N_only=0`、`both_bad=17`、`both_ok=0`；McNemar 精确检验 **p=0.25**。

**判定：Q/N 无显著差异 → 字段对 reader 无效 → 转工具层强制。**

值得注意的是，raw 文本是完全正确且清晰的，reader 仍然选择 grid。这说明它不是
"没能力核对"，而是**没有理由怀疑 grid**：`table_quality=review` 没有提供足够的行动信号。

### 12.8 W arm：工具层强制（2026-11-25）

W = Q + 在**返回文本顶部**插入显式指令（不是 agent system prompt，而是工具输出内容）：

```text
IMPORTANT: This table is flagged for review. The structured grid may contain
misaligned values. Before answering, cross-check the requested cell against the
raw OCR text. If they disagree, trust the raw OCR.
```

目的：验证“强制提示”能否改变行为，而不依赖 agent 是否主动读 metadata。

预注册判定：

| 结果 | 结论 |
| --- | --- |
| W 显著低于 N（p<0.05，降幅 ≥10pp） | 工具层强制有效，落地到 `search` 返回 |
| W 显著低于 Q | 警告文本比 metadata 字段更有效，字段可降级为辅助信息 |
| W 与 N/Q 无显著差异 | 该 reader 无法被提示纠正，质量层只服务于人 |

### 12.9 W 结果（2026-11-25）

| 组 | 正确 | 错误 |
| --- | --- | --- |
| N | 0/20 | 20/20 |
| Q | 3/20 | 17/20 |
| W | 20/20 | 0/20 |

- W vs N：`W_only=20`、`N_only=0`，p ≈ 1.9e-6
- W vs Q：`W_only=17`、`Q_only=0`，p ≈ 1.5e-5

**判定：工具层强制有效。** 同一批 case、同一模型，唯一差别是返回文本顶部的
一句指令，正确率从 0/20 变为 20/20。质量字段保留为辅助信息，但**不能作为唯一的
提示通道**。

### 12.10 lookup_facts 结果（2026-11-25）

| 场景 | 组 | 直接引用错误值 | 答对 |
| --- | --- | --- | --- |
| facts-only | N | 10/10 | 0/10 |
| facts-only | F（顶部 warning） | 9/10 | 0/10 |
| facts + raw OCR | R（无 warning） | 0/5 | 5/5 |
| facts + raw OCR | RW（有 warning） | 0/5 | 5/5 |

**判定：顶层 warning 是惰性通道，不能阻止引用。** 有原始证据时模型会自己核对，
warning 没有增量；风险路径是只调 `lookup_facts` 不检索。因此改为默认扣留
`value`，`include_review=true` 才返回。

## 13. 实现顺序

1. `scripts/eval_table_quality_reader.py`：索引 + 证据导出（先不调模型，人工检查 3 张）
2. 加 G/R 探测与 D 判定
3. 跑阶段 0，产出 D 集清单，**停下来确认**
4. 跑阶段 1/2
5. 写 `experiment-report.md`，按第 7 节判定
