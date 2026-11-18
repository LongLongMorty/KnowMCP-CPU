# blind-v2 40 题 A/B 标注审计

## 结果

- 40 题 / 140 选项。
- A/B 标注人均为本人（A=`A`，B=`B`）。
- status 全部合法：A 80 supported / 60 contradicted；B 相同。
- 缺失证据：0；证据校验失败：0。
- 选项级一致率 100%，**Cohen's Kappa = 1.0**。
- 答案级一致：40/40。
- quote 平均相似度 0.669；note 平均相似度 0.6204；完全相同 quote 41/140，完全相同 note 1/140。

## 警告

4 条表格 row label 警告，均在 `v2_f05` 的 B 标注：

- B 写“归属于母公司所有者的净利润（千元）”，原页是“归属于上市公司股东的净利润（千元）”。
- value/raw_text 正确，不影响答案；但冻结前应把 row 改为原页措辞。

## 结论

**技术审计基本通过。** 先让 B 修正 `v2_f05` 的 4 条 row label，再由 C 做一次快速抽检（pilot + 40 题 10% 样本），确认独立性和表格证据后冻结 blind-v2。

## 文件

- A：`data/eval/blind-v2/drafts/annotation_A.json`
- B：`data/eval/blind-v2/drafts/annotation_B.json`
- 审计：`data/eval/blind-v2/drafts/blind_v2_audit.json`

## 冻结前检查

- [ ] B 修正 `v2_f05` row label。
- [ ] C 抽检 14 个选项 + 所有表格警告。
- [ ] 确认 A/B 独立性（quote/note 不是复制；当前相似度可接受）。
- [ ] 冻结 questions/labels/split/manifest；之后不再改。

## v2 修正后（当前）

- B 已修正 2_f05 row label。
- 140/140 status 合法；缺失证据 0；证据失败 0；警告 0。
- 一致率 100%，Kappa=1.0；答案 40/40。
- quote 平均相似度 0.669；note 平均相似度 0.6167；完全相同 quote 41/140，note 1/140。

结论：技术审计通过。只剩 C 的 15 选项抽检（lind_v2_spotcheck.json）；C 确认后冻结 blind-v2。
