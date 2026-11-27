# Evaluation: Table-aware claim replay（4.4）

- 日期：2026-11-27
- 数据：`tests/fixtures/claim_support/real_cases.jsonl`（31 题）
- Reader 结果：`data/eval/real_claim_support/results.jsonl`（2026-11-27，30 题有效，1 题超时）
- 脚本：`scripts/eval_table_claim_support.py`
- 原始输出：`data/eval/table_claim_support/{results.jsonl,summary.json}`（gitignored）
- 代码：`src/knowmcp/table_claims.py`、`src/knowmcp/services/audit.py`

## 目标

真实表格评测里有两个 `wrong but supported`：

1. `real-024-r2c1`：reader 答 `297`，gold `236`；297 是同一张表 Total 列的值。
2. `real-011-q106`：reader 答“文物信息学算法原理”，gold 是“生物信息学算法原理”；
   raw OCR 本身就是“文物”。

本实验回答：从题目的行/列标签构造 table claim 后，这两个 false positive 是否会被
`cell_value_mismatch` 拦住；同时统计正确回答是否被误伤。

## 方法

31 题里只有 **25 题**在题面中给出了行/列标签（15 道真实表 + 10 道 synthetic）。
011/084 共 6 题无法按题面构造 `table: {row, col}`：011 没有行/列标签且是 key-value
布局；084 虽在自然语言里给了 row/col，但没有结构化 gold grid，OCR grid 合并严重。

对 25 题跑两个 replay 臂：

| 臂 | 单元格来源 | 说明 |
| --- | --- | --- |
| `exact` | case id 的 `rXcY` 对应的 gold 单元格 | 已知“出题人想要的那一格”，只测值比较 |
| `lookup` | gold 表中所有 row/col 标签匹配的单元格 | 模拟 agent 用题面标签调用 `lookup_facts`，包含合并表头导致的歧义 |

- 真实表用 `structure_gold` / `generalization_gold` 的手工校对 grid；
- synthetic 用 `raw_text` 重建真值 grid（10/10 与 gold 一致），fixture 里的 grid 是
  故意错位/交换的；
- gold 单元格质量记为 `ok`（人工校对结构），不模拟图片表的 `review` 策略；
- `lookup` 的标签匹配复刻 `lookup_facts`：NFKC、去空白、按 `/` 拆分后子串匹配；
- 质量策略沿用 `assess_table_claim`：`review → partial`、`abstain → unsupported`、
  `unknown → partial`。

另跑一个边界臂 `corrupted`（仅 synthetic）：拿 fixture 里被污染的 grid 当 facts，
看“facts 本身错了”时会发生什么。

## 覆盖与口径

| 项 | 数量 |
| --- | ---: |
| 总题数 | 31 |
| 可 replay（有行/列标签） | 25 |
| 跳过（011/084，无法构造 row/col claim） | 6 |
| Reader 超时（`syn-10`） | 1 |
| 弃答（`010-r8c6` 空值、`024-r5c2` insufficient evidence） | 2 |

有效作答 22 题：真实 13 题（11 correct + 2 wrong），synthetic 9 题（9 correct）。
弃答和超时不进入 correct/wrong 比率，但保留在明细里。

## 结果

### 总表

| 臂 | 有效 correct | correct → supported | 有效 wrong | wrong 仍 supported | wrong 被拒绝 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `exact` | 20 | 20/20 | 2 | **0** | 2/2（均 `cell_value_mismatch`） |
| `lookup` | 20 | 19/20 | 2 | **0** | 2/2（1 mismatch + 1 ambiguous） |
| `corrupted`（仅 synthetic） | 9 | 0/9 | 0 | 0 | —（正确回答被误伤 9/9） |

### 真实表 15 题逐题

| case | reader | gold | exact | lookup |
| --- | --- | --- | --- | --- |
| `real-010-r2c4` | 产品开发推进… | 同左 | supported | supported |
| `real-010-r5c6` | 家长结营交接（有序返程） | 自由调整 + 阶段整理 + 晚餐 | unsupported/cell_value_mismatch | unsupported/cell_value_mismatch |
| `real-010-r8c6` | （空，弃答） | 晚间休息 | unsupported/cell_value_mismatch | unsupported/cell_value_mismatch |
| `real-020-r2c1` | 19,155 | 19,155 | supported | supported |
| `real-020-r5c1` | 22,429 | 22,429 | supported | supported |
| `real-020-r7c2` | 129 | 129 | supported | supported |
| `real-024-r2c1` | 297 | 236 | **unsupported/cell_value_mismatch** | **partial/ambiguous_cell** |
| `real-024-r5c2` | insufficient evidence | 17 | unsupported/cell_value_mismatch | partial/ambiguous_cell |
| `real-024-r8c6` | 8 | 8 | supported | partial/ambiguous_cell |
| `real-026-r1c2` | 0 | 0 | supported | supported |
| `real-026-r8c5` | 3 | 3 | supported | supported |
| `real-026-r15c7` | 51 | 51 | supported | supported |
| `real-028-r1c3` | 大学生心理健康教育（1-4周） | 同左 | supported | supported |
| `real-028-r6c1` | 网络设备及应用（1-16周） | 同左 | supported | supported |
| `real-028-r10c5` | 网络设备及应用（1-16周） | 同左 | supported | supported |

### Synthetic 10 题

- `exact`：9/9 正确 → supported；`syn-10` 超时。
- `lookup`：9/9 正确 → supported；标签是精确表头，没有歧义。
- `corrupted`：9/9 正确 → `unsupported/cell_value_mismatch`；quality 是 `review`，
  但值不匹配先于质量判断返回，所以正确回答被误伤。

## 两个目标 case

### 1. `real-024-r2c1`：不再 supported，但原因取决于坐标

- `exact`（已知 gold 单元格）：297 vs 236 → `unsupported/cell_value_mismatch`。
- `lookup`（题面标签）：`Residential Customers` 命中 3 个候选 `236`、`61`、`297`
  → `partial/ambiguous_cell`。

原因不是 verifier 偷懒，而是题面本身没有区分子列。gold grid 的表头是：

```text
r0: Services Performed | Residential Customers (colspan=3) | Small Commercial Customers (colspan=3)
r1:                     | Inland | Mild | Total              | Inland | Mild | Total
```

`cell_questions`（`scripts/eval_table_quality_reader.py:207`）只用 `grid[0][c]` 作为列标签，
colspan 会把 `Residential Customers` 复制到 3 个子列，于是 236/61/297 三个格子得到同一个
列名。reader 选了 Total（297），gold 选了 Inland（236）。

结论：table-aware claim 确实把它从 `supported` 拉下来；但只有 agent 给出更具体的
`col`（如 `Residential Customers/Total`）才能得到确定的 `cell_value_mismatch`。
当前题面不足以做到这一点。

### 2. `real-011-q106`：无法表达，仍是缺口

- 题面是“请提取‘课程名称/Course Name’对应的值”，没有行/列标签；
- 011 是 key-value 卡片，OCR 把“生物”识别成“文物”：
  - grid `r2c1 = 文物信息学算法原理`
  - grid `r3c1 = 文Algorithms in computational biology`
  - gold = `生物信息学算法原理 / Algorithms in computational biology`
- 当前 `table` claim 要求 `row` 和 `col` 都非空（`services/audit.py:217`），
  这个布局无法表达；即使硬造一个二元 cell，生产 facts 也会是 OCR 的“文物”，
  验证器会同意错误答案。

结论：这是**源 OCR 错误**，不是行列关系错误。table-aware claim 不能修复它；
需要 OCR/来源质量信号或其他证据通道。两个 `wrong but supported` 里，
024 已被覆盖（以 mismatch 或 ambiguous 的形式），011 仍在覆盖范围之外。

## 结论

1. **没有 wrong 答案在任一臂里仍然是 `supported`。** 024 从 text-only 的 supported
   变为 mismatch（exact）或 ambiguous（lookup）；010-r5c6 也同时被拦住。
2. **正确回答的代价很小**：`exact` 20/20 supported；`lookup` 19/20，
   唯一降级是 024-r8c6，因为同一列名覆盖 3 个子列，返回 `ambiguous_cell`。
3. **024 的“wrong”部分是题面歧义**：gold 选 Inland、reader 选 Total，两者都在
   `Residential Customers` 下。要得到确定的 `cell_value_mismatch`，题面应带子列名。
4. **011 无法用 row/col claim 覆盖**：没有行列标签，且 OCR 源本身错字。
   这是当前契约的明确边界，不是本轮能修的。
5. **facts 质量决定结论**：synthetic 污染网格臂里，9/9 正确回答被
   `cell_value_mismatch` 误伤；`quality=review` 没有阻止 unsupported，因为值不匹配
   先返回。实际使用时应把“claim 与 facts 冲突”与“facts 不可信”分开表达，
   或至少在 review 表上把 mismatch 降为 partial 并提示复核。
6. **图片表仍无 facts**：本实验用 gold 结构测 verifier；真实图片表在生产里仍走
   `table_facts_unavailable`。要覆盖 011/084 和图片表，需要图片表 facts 或
   key-value 表 claim，属于后续工作。

## 复现

```powershell
.\.venv\Scripts\python.exe scripts\eval_table_claim_support.py
.\.venv\Scripts\python.exe -m pytest tests/test_table_claim_support_eval.py -q
.\.venv\Scripts\python.exe -m ruff check scripts/eval_table_claim_support.py tests/test_table_claim_support_eval.py
```

本次输出：

```text
== exact ==
replayed 25 (skipped 6, errors 1, abstained 2)
correct supported: 20/20
wrong rejected: 2/2 (wrong still supported: 0)

== lookup ==
replayed 25 (skipped 6, errors 1, abstained 2)
correct supported: 19/20
wrong rejected: 2/2 (wrong still supported: 0)

== corrupted ==
replayed 10 (skipped 21, errors 1, abstained 0)
correct supported: 0/9
wrong rejected: 0/0 (wrong still supported: 0)
```

### 回归基线

表格解析和质量状态另有 golden-snapshot 回归。本次改动不涉及解析器，仍跑了两层：

```powershell
.\.venv\Scripts\python.exe scripts\table_quality_regression.py --tier fast
.\.venv\Scripts\python.exe scripts\table_quality_regression.py --tier slow
```

```text
pass: checked 23 files, 60 tables; 0 failed
pass: checked 6 files, 7 tables; 0 failed
```

基线锁定每个文件的表数量、`table_quality` 状态、行列数、表头与整表文本哈希；
结构漂移必须人工审查 diff 后 `--update`。fast 层随 pytest 默认运行，slow 层需要
OCR，约 2 分钟。

## 后续

1. 重新生成 024 类题：列标签带完整表头路径（`Residential Customers / Inland`），
   避免 colspan 造成的同名列；或在生成时跳过合并表头下的子列。
2. 图片表 facts / key-value 表 claim：覆盖 011/084，以及真实图片表的 row/col 验证。
3. 质量与值冲突的策略：review 表上 `cell_value_mismatch` 是否应降为
   `partial/table_quality_review`，而不是 `unsupported`，需要单独决策。
