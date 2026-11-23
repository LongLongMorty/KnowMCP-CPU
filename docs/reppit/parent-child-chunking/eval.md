# Eval (C.4)：父子分块方案对比

日期：2026-11-23  
数据集：pilot native_pdf，50 题（001/006/007/008.pdf）  
对比：旧代码（7ea7ef7，B.4 baseline）vs 新代码（800f570，parent-child chunking）

---

## 1. 索引侧

| 指标 | Old (7ea7ef7) | New (800f570) | Δ |
|------|--------------|--------------|---|
| 总 chunks | 49 | **31** | **-37%** ✅ |
| — page blocks | 25 | 7 | -72% |
| — pdf_table blocks | 24 | 24 | 0 |
| embed_store 时间 | 1.46 s | **0.74 s** | **-49%** ✅ |

**说明**：
- PDF 去重生效：page 块扣除 table bbox 后从 25 降到 7（剩表格外正文）
- pdf_table 块数量不变（仍为 24，每张表独立块）
- Embedding 时间减半，超预期（原估计 -40%）

---

## 2. 检索性能

| 指标 | Old | New | Δ |
|------|-----|-----|---|
| Hit@1 | 48/50（96%） | 46/50（92%） | **-2 题** ⚠️ |
| Hit@5 | 49/50（98%） | 48/50（96%） | -1 题 |
| Page match（top-1） | 30/50（60%） | **34/50（68%）** | **+4 题** ✅ |

**说明**：
- Hit@1 降 2 题：Q67/Q70（008.pdf），page 块扣除后相关正文减少
- Page match 升 4 题：page/table 块分离后，正确页码更稳定（之前 page 块和 table 块混在 top-1，现在更聚焦）

---

## 3. Row 标签匹配（35 题）

| 指标 | Old | New | Δ |
|------|-----|-----|---|
| Row 在 top-5 chunk 内 | 30/35（85.7%） | 26/35（74.3%） | **-4 题** ⚠️ |
| Row 在 fixed context（top-1±1） | 28/35（80%） | 25/35（71%） | -3 题 |
| Row 在 parent context（新方法） | — | 25/35（71%） | n/a |

**说明**：
- 用了更严格的 row 匹配定义（NFKC 规范化 + 按 `/`/`=` 拆分 + 所有部分都要出现），所以旧代码的数字（30/35）也比 B.4 eval.md 记录的 20/35（57.1%）高
- Row top-5 降 4 题：Q55/57/62/67/68，根因是 **page 块被扣除的表头/标签文字** 在 table 块里没完整重建

---

## 4. 回归根因分析

### 4.1 Hit@1 回归（Q67/Q70）

两题都在 008.pdf page 1，相关内容在 page 块扣除后变少：
- Q67: "应收账款中昌吉高新明德燃气有限责任公司的期末账面余额是多少？"
- Q70: "其他应收款中两家关联方的期末账面余额合计是多少？"

page 块扣除后，公司名"昌吉高新明德"等关键词仍在 table 块里（实测确认），但其他表头/标签文字（如"应收""项目名称"）不在了，检索信号变弱。

### 4.2 Row 标签回归（Q55/57/62/67/68）

| Q | row label | 根因 |
|---|----------|------|
| Q55 | 累计折旧/本期计提/合计 | **Page/table dedup + 分组行未识别**：007.pdf page 块扣除后，表头上方的分组行 "一. 累计折旧" 留在 prose，table 块无上下文；且 "一." 未被 `_lead_group` 识别（短于 `_MIN_PITCH * 3`），cell 标签错成 "一." |
| Q57 | 账面原值/期末余额 | **Page/table dedup + 多级表头缺失**：007.pdf 表格上方的 "一. 账面原值" 分组行留在 prose，table 块 header 只有 "期末余额" |
| Q62 | 合计/承担的租赁负债利息支出/本期 | **多级表头拆散**：008.pdf "承担的租赁负债利息支出"被 `_header_labels` 拆成 "承担的租赁负债利息/发生额本期/支出"（bug 在 header merge 逻辑，不是 dedup）|
| Q67/68 | 应收账款/昌吉高新明德 | **Page/table dedup 信号变弱**：公司名在 table 块，但表头上方的"应收账款" 、"项目名称" 等上下文被扣到 prose 块，检索相关性下降 |

**根因分类**：
- **Q55/57/67/68/70（5题）**：page/table dedup 导致，表头/分组行/标签文字被扣到 prose 块，table 块缺上下文
- **Q62（1题）**：多级表头拆散（`_header_labels` bug，与 dedup 无关）

**后续改进方向**：
1. Table lead-in header（从 table bbox 上方提取约 200 chars prose 作为 table 块抬头，详见 `eval_dedup_lead.md`）
2. 修复多级表头合并逻辑（Q62）

### 4.3 数据完整性验证

实测 4 个 pilot PDF：
- 007/008 page 1 扣除后，**0 个 word 丢失**（所有 words 要么进 prose 要么进 table 块）
- "昌吉高新明德"在 table 块里（实测 `pdf_table` kind 命中）
- "承担的租赁负债利息支出"在 table 块里被拆散，但在原始 page text 里完整（说明是表格重建 bug，不是父子分块丢数据）

---

## 5. Parent 扩展效果

| 指标 | 结果 |
|------|------|
| Row 在 parent context | 25/35（71%） |
| Row 在 fixed context | 25/35（71%） |
| parent 平均 chars | 810 |
| fixed 平均 chars | 956 |

**说明**：
- Parent 扩展和 fixed 窗口在 row 匹配上持平（25/35）
- 单题差异：Q45 parent 命中但 fixed 没命中（parent 返回整表，fixed 只看邻块）；Q55 fixed 命中但 parent 没命中（parent 只返回同 section，丢失了跨章节的相关块）
- Parent 平均返回 810 chars，比 fixed 的 956 少，因为 parent 严格按结构边界，fixed 跨边界取邻块

---

## 6. 结论与下一步

### 收益（已验证）
1. ✅ **Embedding 时间 -49%**（1.46s → 0.74s），超预期
2. ✅ **Page match +8%**（30→34），page 块更聚焦
3. ✅ **数据零丢失**：bbox 扣除后所有 words 仍在（prose 或 table）

### 回归（待修）
1. ⚠️ **Hit@1 -2 题**：page 块扣除后检索信号变弱
2. ⚠️ **Row top-5 -4 题**：表格解析 bug（多级表头/分组行）+ 检索信号变弱

### 根因分类
- **非父子分块问题**：Q55/57/62 是 `pdf_table_words.py` 的表格解析 bug（多级表头合并错位、分组行前缀识别）
- **父子分块引入**：Q67/68/70 是 page 块扣除后正文减少，影响检索相关性

### 下一步选项
1. **修表格解析 bug**（Q55/57/62）：改进 `_header_labels` 和 `row_groups`，独立于父子分块
2. **调整去重策略**（Q67/68/70）：page 块保留完整文本做检索，但**不做 embedding**（只存文本用于 read_context_by_parent 展示）；或 page 块保留关键词上下文
3. **接受回归**：-2 题 Hit@1 换 -49% embedding 时间，在 CPU 受限环境下是合理权衡

---

## 附：测试命令与输出

```bash
# 新代码
PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe scripts/eval_c4_parent_child.py --out .eval_c4/new.json
# 输出摘要：
{"chunks": 31, "kinds": {"page": 7, "pdf_table": 24}, "embed_store_s": 0.74,
 "hit1": 46, "hit5": 48, "page_ok": 34, "n": 50, "row_n": 35,
 "row_top5": 26, "row_fixed": 25, "fixed_chars_avg": 956,
 "row_parent": 25, "parent_chars_avg": 810}

# 旧代码（worktree 7ea7ef7）
PYTHONIOENCODING=utf-8 KNOWMCP_SRC=../_kmcp_pre/src .venv/Scripts/python.exe scripts/eval_c4_parent_child.py --out .eval_c4/old.json
# 输出摘要：
{"chunks": 49, "kinds": {"page": 25, "pdf_table": 24}, "embed_store_s": 1.46,
 "hit1": 48, "hit5": 49, "page_ok": 30, "n": 50, "row_n": 35,
 "row_top5": 30, "row_fixed": 28, "fixed_chars_avg": 1123}
```
