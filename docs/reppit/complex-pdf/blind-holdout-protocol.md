# 盲测锁定协议

## 当前状态

- 锁定文件：`data/eval/complex-pdf-blind-holdout-lock.json`
- parity 40 题：`parity_qids` 与 split/parity SHA-256 已记录。
- 状态：**locked regression, not pristine blind**。

## 重要说明

parity 40 题在 reader-v2 和 reader-v3 阶段已经跑过，且查看过汇总和部分逐题错误。因此它**不能再称为“从未看过的干净盲测集”**。从现在起只能作为：

- **锁定的回归集**：最终交付前跑一次，不能根据其结果改 prompt/检索策略；
- 不能作为“唯一干净盲测基准”对外宣称。

如果必须保留一个真正干净的盲测基准，需要新增 8–12 道全新题（从未参与任何调优），并在任何 reader 运行前冻结 labels/hashes。当前没有这样的集合。

**已决定：暂不补新题。** 等 E3/E4 调优收敛、准备验收前，再一次性补 8–12 道新题并冻结；在此之前 parity 只作 locked regression。

## 今后的使用规则

1. **E3/E4 调优**：只用 `dev_tune` 17 题。
2. **原 test 38 题**：只能作为回归/对比，已经看过，不是盲测；不要把它当最终无偏估计。
3. **parity 40 题**：
   - 开发期禁止逐题看错误、禁止按错误改 prompt/检索/阈值；
   - 只在最终候选冻结后跑一次；
   - 结果只用于验收，不回流到开发。
4. 任何 prompt/检索策略变更都升版本（reader-v4、P5 等），并记录变更原因；不得引用 parity 错误作为变更依据。

## 运行前校验

```text
.\.venv\Scripts\python.exe -X utf8 .cache\check-blind-lock.py
```

校验 split/parity 的 SHA-256 和 parity qids 是否仍与 lock 文件一致；不一致则拒绝继续。

## 最终验收流程

1. 在 dev_tune 上冻结 reader-v4 / 检索策略。
2. 跑 test 38 作为回归（标注为 `seen`，不是盲测）。
3. 跑 `check-blind-lock.py`。
4. 只跑一次 parity 40，输出 `*-final.json`。
5. 不再根据 parity 结果做任何修改；报告中注明 parity 是 locked regression。

## 锁定文件字段

- `parity_size` / `parity_qids`
- `split_sha256` / `parity_sha256`
- `rules`
- `history_note`：说明 parity 已在 v2/v3 阶段被观察，不能声称 pristine。

## 当前执行状态（2026-11-15）

- blind-v1 已建立并冻结：10 题、40 选项，五类各 2 题；在任何 reader 运行前冻结。
- blind-v1 已跑一次：E3+E4 选项 97.5%/97.0%，答案 9/10、micro-F1 98.3%。
- parity 40 已按 lock 跑一次 API 最终回归：E3+E4 选项 81.3%/85.5%，答案 16/30、micro-F1 84.3%。
- 客户本地满血版 blind/parity 尚未跑；本地通过后才算最终验收。
