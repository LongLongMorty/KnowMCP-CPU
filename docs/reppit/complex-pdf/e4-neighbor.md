# E4：邻页/上下文扩展（dev_tune）

## 方法

- 只对 E3 后仍 `insufficient` 的选项触发。
- 取该选项现有证据的前 5 个 anchor，按同 source 的 page ±1 从索引中取相邻块（最多 4 块/anchor）。
- 合并现有证据 + 邻页证据（去重、最多 20 条），用同一 reader-v3 prompt 重判。
- 不改 prompt；test/parity 未使用。

## 结果（dev_tune 17 题）

| 指标 | v3 baseline | E3 | E4 |
| --- | ---: | ---: | ---: |
| 选项 accuracy | 80.4% | 87.5% | **89.3%** |
| 选项 macro-F1 | 86.1% | 90.1% | **90.8%** |
| 答案 exact | 9/14 | 10/14 | **11/14（78.6%）** |
| 答案 micro-F1 | 92.1% | 93.8% | **95.4%** |
| 答案 macro-F1 | 81.8% | 89.0% | **90.4%** |
| 弃权 | 2/14 | 1/14 | 1/14 |

- E4 触发 6 个单元，6 次 reader 调用；邻页查询走本地 SQLite，无额外 API 检索。
- 修正：`fc_a_001 B`（supported）→ 答案从 `A,D` 变为 `A,B,D`。
- E4 后仍剩 4 个已测量 insufficient（`ins_a_016 A/B`、`fc_a_009 C`、`reg_a_019 B`）和 1 个未测量 insufficient（`res_a_017 C`）。

## E3 + E4 累计

- 选项 accuracy 80.4% → **89.3%**；macro-F1 86.1% → **90.8%**。
- 答案 exact 9/14 → **11/14**；micro-F1 92.1% → **95.4%**。
- 成本：E3 24 次检索 + 12 次 reader；E4 6 次 reader + 本地邻页查询。

## 结论

1. E4 增益小于 E3，但成本极低，适合作为 E3 的收尾补丁。
2. 邻页扩展能修复“事实在相邻页/分块”的合同题（`fc_a_001 B`）。
3. 剩余 insufficient 多是完全缺证据或需要跨文档比较，邻页不够；再往上应改查询生成/证据选择，而不是继续加半径。
4. 下一阶段：在 dev_tune 上冻结 E3+E4 策略，跑 test 回归；parity 仍留到最终验收。

## 复现

```text
.\.venv\Scripts\python.exe -X utf8 .cache\e4-neighbor.py
```

输出：

- `data/eval/complex-pdf-reader-evidence-e4-dev_tune.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-e4.json`

## 限制

- 仅 dev_tune 17 题；答案级 14 题，exact 波动大。
- 邻页查询依赖索引 metadata 的 page/part，OCR/分块异常页可能取不到。
- 未做 test/parity；未做独立人工复核。
