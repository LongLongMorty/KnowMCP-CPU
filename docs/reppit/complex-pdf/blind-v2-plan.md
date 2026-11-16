# blind-v2 扩充与最终验收计划

## 1. 目标

把当前 10 题盲测扩展为 **40 题 / 140 个选项**的新盲测集 `blind-v2`，补 multi/mcq/tf 三种题型，完成独立复核、冻结，然后在客户本地满血版 DeepSeek 上跑 blind-v2 + parity 40，形成最终验收报告。

重要：**blind-v1 已跑过，不能扩成 v2 后继续当盲测**。新建 `blind-v2`，blind-v1 保留历史；不复用 v1 题目。

## 2. 规模与构成

- 40 题：五类各 8 题。
- 每类题型：
  - 4 道 multi（4 选项）
  - 2 道 mcq（4 选项）
  - 2 道 tf（2 选项）
- 选项总量：每类 4×4 + 2×4 + 2×2 = 28；总计 **140 个选项**。
- 全部选项必须可测量；答案键必须唯一（multi 为 supported 集合；mcq/tf 唯一）。
- 每类至少包含 2 个“硬例”：
  - 跨页/跨分块事实
  - 表格/数字计算
  - 多文档比较
  - 否定/缺失证据
  - OCR 页或条款冲突

## 3. 选材与去重

- 题目必须新写，不得复用 test/parity/blind-v1 的题干或选项。
- 优先使用现有 5 类语料中尚未被题目覆盖的文档/条款；同文档可用新事实，但需记录与旧题的差异。
- 建立选材矩阵：类别 × 文档 × 题型 × 难度 × 证据页。
- 排除：
  - 选项重复/歧义题；
  - 依赖外部知识才能判断的题；
  - 证据页 OCR 为空且无法人工核对的题；
  - 一个题多个正确答案但格式为 mcq/tf 的题。

## 4. 标注与独立复核

### 4.1 标注规范

- 每个选项标 `supported / contradicted / insufficient`。
- 每条判断附：
  - source（文件名）
  - page/part
  - 支持或反驳的原文 quote
- 计算题必须写算式和关键数字。
- 不允使用外部知识；只依据文档。
- 缺失证据只能标 insufficient，不能猜。

### 4.2 双人独立标注

- 标注人 A、B 独立完成全部 40 题，不看模型输出、不看对方标注。
- 第三人 C 仲裁分歧。
- 先做 5 题 pilot，校准口径；pilot 不计入最终 Kappa。
- 正式标注后计算：
  - 选项级 Cohen's Kappa（supported/contradicted/insufficient）
  - 答案级一致率
- 目标 Kappa **≥0.70**；低于 0.70 先修规范，不进入冻结。

### 4.3 复核清单

- [ ] 40 题、140 选项、五类各 8 题。
- [ ] multi/mcq/tf 数量符合计划。
- [ ] 无重复选项、无歧义单选。
- [ ] 每个选项有 source/page/quote。
- [ ] 所有选项可测量。
- [ ] Kappa ≥0.70；分歧 100% 仲裁。
- [ ] 与 test/parity/blind-v1 无题干复用。

## 5. 冻结

- 目录：`data/eval/blind-v2/`
  - `blind_questions.json`
  - `blind_labels.json`
  - `blind_split.json`
  - `blind_decomposition.json`（可选，但建议提供 facts/entities）
  - `blind_manifest.json`
- Manifest 记录：
  - 题数/选项数/题型分布
  - 每文件 SHA-256
  - 标注人 A/B/C、Kappa、仲裁记录
  - `status: frozen_before_any_reader_run`
- 冻结后禁止改题、改标签、改 split；任何修改升 `blind-v3`。
- 新 lock：`blind-v2-lock.json` + `check-blind-v2-lock.py`。
- parity 40 继续使用现有 lock，不改。

## 6. 运行方案

### 6.1 生成证据

- 沿用冻结配置：
  - 研究 P1 B4
  - 财务/保险 P3 B8
  - 合同/法规 P3 B16
- 生成 blind-v2 证据；先不跑 reader，检查证据覆盖并记录。

### 6.2 API 参考跑

- 在官方 API 上跑：
  - reader-v3 baseline
  - E3
  - E3+E4
- 只跑一次每个配置；记录 JSON、引用、token、延迟。
- 不根据 blind-v2 结果改 prompt/检索。

### 6.3 本地最终验收

- 客户本地满血版 DeepSeek 上跑同一套：
  - blind-v2 40 题
  - parity 40 题
- 每个只跑一次；保存 judgment JSON、evidence JSON、模型版本/精度/框架。
- 本地跑前执行 lock 校验。

## 7. 指标与门槛

### 主指标

- 选项 accuracy / macro-F1（按 supported/contradicted/insufficient）
- 答案 exact / micro-F1 / macro-F1
- 弃权率
- 引用有效率
- 每类分层结果

### API/本地 parity

- JSON 合法率 ≥99%
- 选项判定一致率 ≥90%
- 答案 exact/micro-F1 差值 ≤3pp
- 引用有效率 ≥90%
- 记录 P95 延迟

### 统计

- 按题 bootstrap 95% CI（1000 次）
- 分类别报告；不把 40 题当大样本
- 比较 API/本地用配对 bootstrap

## 8. 最终验收报告

`docs/reppit/complex-pdf/acceptance-final.md` 包含：

1. 数据集：blind-v2 40 题/140 选项、Kappa、冻结哈希。
2. API 结果：baseline/E3/E4 三档。
3. 本地结果：blind-v2 + parity 40。
4. API/本地 parity：一致率、差值、引用、延迟。
5. 分类别结果。
6. 已知错误与限制。
7. 最终结论：通过/有条件通过/不通过。

## 9. 时间安排

| 阶段 | 工作 | 产出 |
| --- | --- | --- |
| Day 0 | 选材矩阵、标注规范、pilot 5 题 | guideline、pilot 记录 |
| Day 1–2 | 40 题初稿 + 140 选项 | questions/labels draft |
| Day 3–4 | A/B 独立标注、Kappa、C 仲裁 | adjudicated labels |
| Day 5 | 冻结 blind-v2、生成证据、lock | manifest/lock/evidence |
| Day 6 | API baseline/E3/E4 | API judgments |
| Day 7 | 本地 blind-v2 + parity | local judgments |
| Day 8 | parity 对比、bootstrap CI、最终报告 | acceptance-final.md |

## 10. 角色

- 标注人 A/B：独立读文档、标选项、写 quote。
- 仲裁人 C：处理分歧，最终定稿。
- 工程：生成证据、跑 reader、冻结/校验。
- 复核：检查题目/标签/指标，确认无调参泄漏。

## 11. 风险与缓解

| 风险 | 缓解 |
| --- | --- |
| 找不到第二标注人 | 先缩小到 30 题；没有双人标注就不宣称独立盲测 |
| Kappa 低 | 先 pilot 校准；统一“不足/反驳/计算”口径 |
| 题目太难/太易 | pilot 后调整；保持每类 8 题覆盖 |
| 本地模型版本漂移 | 固定模型 hash/精度/框架；lock 校验 |
| 40 题仍偏少 | 报告 CI；不把 98% 当总体准确率 |
| 本地跑多次挑结果 | 只跑一次；保存首次结果；lock 后不改 |

## 12. 验收标准

- blind-v2 冻结且无 reader 运行记录。
- Kappa ≥0.70；分歧全部仲裁。
- API/本地 parity 达到门槛。
- 最终报告明确“API 参考、本地验收、样本量、CI、限制”。
- 不修改 blind-v2/parity 后重跑挑结果。
