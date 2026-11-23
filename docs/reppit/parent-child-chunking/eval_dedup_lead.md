# Eval：Page/Table Dedup & Table Lead-In Header

**日期**：2026-11-23  
**数据集**：pilot native_pdf，50 题（001/006/007/008.pdf）  
**对比配置**：
- **A** (old default)：dedup off, lead 0  
- **B**：dedup on, lead 0  
- **C**：dedup on, lead 200 chars  
- **D**：dedup off, lead 200 chars

**背景**：C.4 eval 表明 dedup-on 导致 Hit@1 和 row 匹配回归，根因是表头/分组行/单位文字被扣到 prose 块，table 块里只剩数值。本次测试 (1) dedup 开关独立配置，(2) table lead-in header（从 table bbox 上方提取约 200 chars prose 作为每个 table 块的抬头）能否抵消回归。

---

## 结果对比

| Config | Dedup | Lead | Chunks | embed_s | Hit@1 | row_top5 | row_fixed | row_parent |
|---|---|---|---|---|---|---|---|---|
| A (old, default) |  |  | 49 | 1.08s | 48/50 | 30/35 | 28/35 | 27/35 |
| B (dedup) | Y |  | 31 | 0.75s | 46/50 | 26/35 | 25/35 | 25/35 |
| C (dedup + lead) | Y | Y | 34 | 0.79s | 48/50 | 28/35 | 28/35 | 27/35 |
| D (lead only) |  | Y | 52 | 1.15s | 48/50 | 31/35 | 29/35 | 29/35 |

**阈值判定**（用户要求：Hit@1 ≥ 48/50 且 row_top5 ≥ 30/35）：
- B：**不达标**（hit1=46, row=26）
- C：**不达标**（hit1=48, row=28）
- D：**达标+1**（hit1=48, row=31）

---

## 核心发现

1. **Dedup 单独开启回归严重**（B）：  
   - Hit@1 -2 题（46/50），row_top5 -4 题（26/35）
   - Embedding 时间 -31%（1.08s → 0.75s），但证据质量代价太大

2. **Lead-in header 在 dedup 下部分缓解回归**（C）：  
   - Hit@1 恢复到 48，row_top5 仅恢复到 28（仍 -2 题）
   - 根因：lead 只抓上方 prose，对表头 / 分组行不全在 bbox 上方的情况不起作用（例如 Q62 多级表头拆散、Q32）

3. **Lead-in header 在无 dedup 下有净收益**（D）：  
   - Hit@1 持平（48），row_top5 **+1 题**（31 vs 30）
   - Embedding 时间 +6.5%（1.08s → 1.15s），**可接受**
   - Chunk 数 +3（49 → 52）：部分 table 因 lead 超 chunk_size 拆两块；parent 扩展仍返回完整单元

4. **Lead text 质量问题**：  
   - 当前实现抓取的 "上方 prose" 包含页眉重复文字（"新疆东方环宇燃气股份有限公司 2025 年度 财务报表附注"）
   - 该页眉文字对检索有轻微噪音但不严重（Q67/70 仍命中）
   - 未来可改进：从 PDF page header detection 中过滤页眉，或按 block_no 距离截断

---

## 推荐配置

**默认**：**Config D** (`pdf_dedup_tables=False`, `pdf_table_lead_chars=200`)  
**理由**：
- Row 匹配 +1 题（31/35 vs 30/35），证据质量提升  
- Embedding 时间 +6.5% 在可接受范围（硬约束是 "证据 > 性能"）  
- 无数据丢失风险（dedup off），page 块保留完整文本用于 parent 扩展  
- Chunk 数微增（+3）不影响检索（parent 仍返回完整单元）

**不推荐 dedup-on**（B/C）：即使加上 lead，row 匹配仍达不到基线（28/35 < 30/35）。

---

## 逐题差异（A vs D）

Config D 相对 A 的变动：

| Q | Metric | A | D | 说明 |
|---|---|---|---|---|
| Q25 | row_top5/fixed/parent | False | True | Lead 补上了缺失的表头上下文 ✓ |
| Q28/30/31/44 | page_ok | False | True | Page match 提升（+5 题） ✓ |
| Q55 | row_parent | False | True | Parent 扩展返回更多相关 ✓ |
| Q68 | rank | 2 | 4 | 检索排序轻微波动（4 仍在 top-5） |

**净收益**：
- Row 匹配：+1 题（Q25）
- Page match：+5 题（Q28/30/31/44，page_ok 从 30→35）
- 检索排序轻微波动（Q68 rank 2→4），仍在 top-5

无新回归（Q55/Q62 在 A 和 D 下 row_top5 都是 False，属于多级表头 bug，与 lead 无关）。

---

## 实现细节

### 新增配置项（`src/knowmcp/config.py::ParsersSettings`）

```python
# PDF page/table dedup: subtract table bboxes from page text. When off,
# page chunks contain the full text (tables + prose); parent_key still set.
pdf_dedup_tables: bool = False

# Prepend N chars from prose directly above each table bbox as a lead-in
# to the table chunk (table name, group row, unit line).  0 = off.
pdf_table_lead_chars: int = 200  # 推荐值
```

环境变量：
- `KNOWMCP_PARSERS__PDF_DEDUP_TABLES=true`  
- `KNOWMCP_PARSERS__PDF_TABLE_LEAD_CHARS=200`

### Lead text 提取逻辑（`src/knowmcp/parsers/pdf_table_words.py::text_above_bbox`）

从 `page.get_text("words")` 中提取：
1. Words 的 bottom edge 位于 table `bbox.y0` 以上  
2. Words 的 top edge 位于上一个 table 的 `bbox.y1` 以下（防止跨表串扰）  
3. Words 不在任何 table bbox 内部（中心点判定）  
4. 按 `(block_no, line_no)` 排序重建阅读顺序  
5. 返回最后 ~`max_chars` 字符（lstrip 避免半句）

**已知局限**：页眉文字（"XX公司 2025年度 财务报表附注"）会被抓取进来，轻微噪音但不影响检索。

### Splitter 集成（`src/knowmcp/chunking/splitter.py::_split_block`）

```python
header = ""
if self._table_context_header:
    context_header = render_context_header(block.metadata.get("table_context"))
    lead = block.metadata.get("table_lead", "")
    if context_header and lead:
        header = f"{lead}\n{context_header}"
    elif context_header:
        header = context_header
    elif lead:
        header = lead
```

Lead 拼在 `table_context` 上方，一起计入 chunk size budget。

---

## 下一步

1. **应用推荐配置**：设置 `pdf_table_lead_chars=200` 为默认值（dedup 保持 off）  
2. **修复多级表头 bug**（Q55/Q62）：独立于本次改动，提升 row 匹配基线  
3. **（可选）页眉过滤**：从 lead text 中去除重复页眉文字（`text_above_bbox` 加一个 "跳过前 N 行" 或 header detection 逻辑）  
4. **（仅 dedup-on 时相关）Q32/Q38**：C 配置下回归，D 配置下无此问题，dedup 默认关故暂不处理
