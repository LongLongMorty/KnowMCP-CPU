# blind-v2 Day 0 状态

## 已完成

1. **选材矩阵初稿**
   - `blind-v2-selection-matrix.md`
   - 五类各 8 题：4 multi / 2 mcq / 2 tf；共 40 题、140 选项的候选结构。
   - 标注了候选文档、主题、格式和硬例；具体事实/证据页仍待逐题核对。

2. **标注规范**
   - `annotation-guideline.md`
   - 定义 supported/contradicted/insufficient、证据 quote、计算题、否定题、双人标注、Kappa、仲裁和冻结规则。

3. **5 题 pilot 草稿**
   - `data/eval/blind-v2/pilot/pilot_questions.json`
   - `data/eval/blind-v2/pilot/pilot_labels.json`
   - 覆盖 multi / mcq / tf，五类各 1 题，共 18 个选项。
   - pilot 仅用于校准，不进入 blind-v2 最终 Kappa。

## 尚未完成

- A/B 独立标注：pilot 目前只有一份草稿，尚未双人独立标注，因此还没有 Kappa。
- 40 题定稿：选材矩阵中部分文档/事实仍需逐题核对。
- blind-v2 冻结、lock、证据生成、reader 运行均未开始。

## 下一步

1. 标注人 A/B 独立完成 pilot 5 题（不看本草稿），C 仲裁，计算 Kappa。
2. 若 Kappa ≥0.70，按矩阵定稿 40 题；否则先修规范/重做 pilot。
3. 进入 40 题正式标注；完成后再冻结 blind-v2。

## 说明

pilot 草稿可以作为一个标注参考，但不能替代独立标注；如果只有一个人标注，blind-v2 不能宣称“独立盲测”。
