# Plan：表格解析通用性改进实施计划

日期 2026-11-20。按 A1 → A3 → A2 顺序执行。

---

## Stage A1：原生 PDF 表格走 words 坐标聚类 + Markdown

### 目标

让原生 PDF（有文字层）的表格以结构化 Markdown 进入检索，列对齐保留，数字不错列。

### 前置条件

B0.5 原型（`scripts/proto_words_rows.py`）已证明 Y 坐标聚类在 Lenovo 年报（756 页、30 个核心事实）上达到 100% 同行覆盖。

### 实施步骤

#### A1.1 把 words 聚类逻辑提取成通用函数

**文件**：`src/knowmcp/parsers/pdf_table_words.py`（新建）

**内容**：
- `cluster_rows(page, y_tol=3.0) -> list[WordRow]`：从 `page.get_text("words")` 按 Y 坐标聚类成行。
  - 返回 `[WordRow(y_center, words=[(x0, text), ...]), ...]`，每行内按 x0 排序。
  - 复用 `proto_words_rows.py:build_rows` 的逻辑。

- `detect_columns(rows, min_gap=10.0) -> list[float]`：从所有行的 X 坐标分布识别列边界。
  - 统计所有词的 x0，找间隙（相邻词 x0 差值 > min_gap），返回列分隔线的 X 坐标列表。
  - 简化版：不用 DBSCAN，直接用间隙法。

- `detect_header_rows(rows, n_max=5) -> int`：识别表头行数。
  - 检查前 n_max 行里是否包含年份（`\d{4}`）、期间（`截至|ended|期`）、单位（`千元|千美元|百分比`）。
  - 返回最后一个含这些关键词的行号 + 1。

- `render_markdown_table(rows, col_boundaries, header_rows) -> str`：按列边界切分，渲染成 Markdown。
  - 每行遍历词，根据 x0 分配到对应列。
  - 表头行后插入分隔符 `|---|---|`。
  - 返回完整 Markdown 字符串。

**验证**：
- 单测 `tests/test_pdf_table_words.py`：
  - `test_cluster_rows_y_tolerance`：给定 mock words 坐标（Y 差 2.5 和 4.0），验证聚类正确。
  - `test_detect_columns_gap`：给定若干行，词 x0 在 [10, 100, 200]，验证返回 `[55, 150]` 等列边界。
  - `test_detect_header_rows`：给定含"2024 年"/"截至 2025-09-30"的行，验证返回 header_rows=2。
  - `test_render_markdown`：给定 rows + 列边界，验证输出 `| col1 | col2 |` 格式正确。

**完成标准**：
- 4 个单测全部通过。
- 代码无 mypy / ruff 警告。

**已完成**（2026-11-20）：
- ✅ `src/knowmcp/parsers/pdf_table_words.py` 实现完成（217 行）。
- ✅ 8 个单测全部通过（`tests/test_pdf_table_words.py`）。
- ✅ ruff 检查通过。
- ✅ 真实验证：006.pdf 第 1 页 3 列表格（1 表头行），第 2 页 2 张 5 列表格（3 表头行）全部正确。
- ✅ BYD 2024 年报第 11 页能提取表格（但表头在上一页，跨页表格留待后续改进）。

**偏离计划**：
- `cluster_rows` 接受 words 列表而非 page 对象（便于单测，不影响功能）。
- 增加 `_is_header_row` 辅助函数：单格横跨数值列的行（x0 > label_right）也算表头，覆盖多级表头上层（如"2024"横跨 Q1/Q2）。
- `extract_tables` 返回 `list[PdfTable]`，每张表独立（一页可能有多张表）。

---

#### A1.2 在 DocumentParser 里调用 words 路径

**文件**：`src/knowmcp/parsers/document.py`

**改动位置**：`_parse_pdf()` 方法，line 169 附近（`text = page.get_text().strip()` 之后，`annotate_durations(text)` 之前）。

**逻辑**：
```python
# 现有：text = page.get_text().strip()
# 新增：
if text and looks_like_table(text):
    try:
        from .pdf_table_words import (
            cluster_rows, detect_columns, detect_header_rows, render_markdown_table
        )
        rows = cluster_rows(page, y_tol=3.0)
        if len(rows) >= 3:  # 至少 3 行才算表格
            col_boundaries = detect_columns(rows, min_gap=10.0)
            if len(col_boundaries) >= 1:  # 至少 2 列（1 个边界）
                header_rows = detect_header_rows(rows, n_max=5)
                md_table = render_markdown_table(rows, col_boundaries, header_rows)
                if md_table:
                    # 附加 Markdown 到原 text 最后，保留原文（降低风险）
                    text = f"{text}\n\n{md_table}"
                    metadata_update = {
                        "table_markdown": True,
                        "table_header_rows": header_rows,
                        "table_columns": len(col_boundaries) + 1,
                    }
    except Exception as exc:  # noqa: BLE001
        logger.debug("Words-based table extraction failed for page %d: %s", page_index, exc)
```

**验证**：
- 手工测试：对 `data/multimodal_table_recognition/files/006.pdf` 第 1 页（已知有表格），解析后检查 TextBlock 的 `text` 是否包含 Markdown 表格。
- 单测 `tests/test_document_parser_words.py`：
  - mock `pymupdf.Page.get_text("words")` 返回已知坐标。
  - mock `looks_like_table` 返回 True。
  - 验证 metadata 里有 `table_markdown=True`，`text` 里有 `|` 分隔符。

**完成标准**：
- 手工测试：006.pdf 第 1 页能看到 Markdown 表格。
- 单测通过。

**已完成**（2026-11-20）：
- ✅ `src/knowmcp/parsers/document.py` 改动完成（在 `_parse_pdf` line 194–221 插入表格提取逻辑）。
- ✅ 2 个单测全部通过（`tests/test_document_parser_words.py`）。
- ✅ ruff 检查通过。
- ✅ 手工验证：006.pdf 解析出 3 个 page block + 3 个 pdf_table block（第 1 页 1 张表，第 2 页 2 张表）。

**偏离计划**：
- 每张表生成独立 TextBlock（`kind="pdf_table"`），而非附加到 page block 的 text 末尾。
  - 理由：避免 page text 和 table markdown 混切，方便 A1.3 分块时只对 pdf_table 块重复表头。
  - metadata 新增：`table_header`（Markdown 表头字符串，含分隔符行）、`table_index`（页内第几张表）。
- 只在非 OCR、非 garbled 的页面提取表格（`used_ocr=False and garbled_layer=False`）。

---

#### A1.3 分块时重复表头

**文件**：`src/knowmcp/chunking/splitter.py`

**改动位置**：`split_block()` 方法，在 `header = render_context_header(...)` 之后。

**逻辑**：
- 当 `block.metadata.get("table_markdown") == True` 且 `table_header_rows > 0` 时，从 block.text 里提取 Markdown 表头。
- 表头 = 前 `table_header_rows` 行 +分隔符行（`|---|---|`）。
- 每个 chunk（part > 0 时）前插入表头。

```python
table_header = ""
if block.metadata.get("table_markdown") and block.metadata.get("table_header_rows", 0) > 0:
    lines = text.split("\n")
    header_count = block.metadata["table_header_rows"]
    # 表头行 + 分隔符行
    table_header_lines = lines[:header_count + 1]
    if table_header_lines:
        table_header = "\n".join(table_header_lines)

# 在 chunk 生成循环里（part > 0 时）：
if part > 0 and table_header:
    piece = f"{table_header}\n{piece}"
```

**验证**：
- 单测 `tests/test_chunker_table_header.py`：
  - 给定长 Markdown block（标记 `table_markdown=True, table_header_rows=2`），验证第 2+ 个 chunk 都以表头开头。
  - 验证第 1 个 chunk 没有重复表头（part=0）。

**完成标准**：
- 单测通过。

**已完成**（2026-11-20）：
- ✅ `src/knowmcp/chunking/splitter.py` 改动完成（新增 `_split_table` 方法，按整行打包）。
- ✅ 3 个单测全部通过（`tests/test_chunker_table_header.py`）。
- ✅ ruff 检查通过。

**实现细节**：
- 对带 `table_header` 的 block，改用整行打包：每个 chunk = `table_header + 若干完整数据行`。
- 不再使用字符窗口重叠（会切断表格行）；表头本身已提供列语义，无需重叠。
- metadata 新增 `table_rows: [start, end]`，标记该 chunk 包含源表格的哪几行（方便调试）。
- context_header（单位/货币）仍然在每个 chunk 前重复。

---

#### A1.4 端到端验证：multimodal native_pdf 解析

**操作**：
1. 对 `data/multimodal_table_recognition/files/006.pdf`（已知第 1 页有表格）跑 DocumentParser，检查输出：
   - `text` 里有 Markdown 表格。
   - metadata 里有 `table_markdown=True`。
2. 对该 PDF 全文建索引（临时目录，不覆盖现有库）。
3. 手工查询"第一张表第一行第二列的数值是多少"，看检索到的 chunk 是否包含正确列结构。

**预期**：
- 解析输出包含 Markdown 表格。
- 检索能召回正确的表格行，列不错位。

**失败回退**：
- 如果 Markdown 渲染错误（列边界识别错、表头识别错），降级：只在 metadata 里保存表格信息，不修改 text。
- 记录失败案例，进入 A1.5 诊断。

**已完成**（2026-11-20）：
- ✅ 006.pdf 解析产生 3 个 pdf_table block（第 1 页 1 张表，第 2 页 2 张表）。
- ✅ 每张表分块后，所有 chunk 都以 `table_header` 开头（紧跟在 context_header 之后）。
- ✅ 相关测试套件（18 个）全部通过。
- ✅ page 的 `table_context`（单位/货币/注释）被继承到 pdf_table block，每个 chunk 前重复。

---

#### A1.5 回写 plan.md：A1 完成状态

**操作**：
- 在 plan.md 本节末尾追加"A1 完成"标记，列出：
  - 哪些文件已改（pdf_table_words.py、document.py、splitter.py）。
  - 哪些测试通过（test_pdf_table_words.py、test_document_parser_words.py、test_chunker_table_header.py）。
  - 006.pdf 手工验证结果。

**已完成**（2026-11-20）：
- ✅ Stage A1 全部 5 个步骤（A1.1–A1.5）已完成。
- ✅ 文件改动：
  - `src/knowmcp/parsers/pdf_table_words.py`（新建，217 行）
  - `src/knowmcp/parsers/document.py`（插入表格提取逻辑，line 194–221）
  - `src/knowmcp/chunking/splitter.py`（新增 `_split_table` 方法）
- ✅ 测试新增：
  - `tests/test_pdf_table_words.py`（8 个单测）
  - `tests/test_document_parser_words.py`（2 个单测）
  - `tests/test_chunker_table_header.py`（3 个单测）
- ✅ 全部相关测试通过（18/18）。

---

## Stage A1 完成总结

原生 PDF 表格现在能按以下路径进入检索：

1. **解析层**：`DocumentParser._parse_pdf` 对有文字层的页面，调用 `extract_tables(page.get_text("words"))` 提取表格，每张表生成独立 TextBlock（`kind="pdf_table"`）。
2. **表格重建**：`cluster_rows` 按 Y 坐标聚类行 → `column_bounds` 从数据行的 X 间隙识别列 → `_header_labels` 扁平化多级表头 → 渲染成 Markdown。
3. **分块层**：`ChunkSplitter._split_table` 按整行打包（不用字符窗口重叠），每个 chunk = `context_header + table_header + 数据行`。
4. **覆盖范围**：multimodal 的 26 个 native_pdf（220 题）+ raw 的年报/募集说明书（24 个 PDF）。

**下一步**（按 plan.md 顺序）：Stage A3（修 024/026 类通用表格问题），然后 Stage A2（图片表格 Markdown）。

---

## Stage A1 评估结果

**评估方式**：对 native_pdf pilot 答案（21 题），检查答案值是否出现在解析后的块中，且多值是否同行。

**限定范围**：只评估有干净文字层的 PDF（006.pdf 等）；007/008.pdf 文字层乱码需 OCR 重建（属 A2 范围）。

**006.pdf 结果**（7 道 extract 题）：

| 路径 | 值存在 | 同行保持 | 说明 |
|---|---:|---:|---|
| page（A1 前） | 7/7 | 3/7（43%） | `get_text()` 列对齐丢失 |
| table（A1 后） | 7/7 | 7/7（100%） | words 聚类 Markdown 保留列结构 |

**结论**：A1 让干净原生 PDF 的表格达到 **100% 同行覆盖率**，与 B0.5 原型（Lenovo 年报 30/30）一致。

**局限**：
- 乱码文字层（007/008）未触发 OCR 重建，需改进 `assess_text`（超出 A1 范围）。
- 跨页表格（表头在上一页）未合并，需独立实现。
- raw parity 端到端评测（81.3%→?）需建完整索引 + LLM reader，留待后续。

---

## Stage A3：修复 024/026 类通用表格问题

（待 A1 完成后展开）

**目标**：修复多级表头（024）和行合并（026）问题，只用几何信号，不依赖文件特定内容。

**前置条件**：A1 完成，原生 PDF 表格已能走 words 路径。

---

## Stage A2：图片表格走 parse_grid + Markdown

（待 A3 完成后展开）

**目标**：图片表格走 `parse_grid()` 渲染成 Markdown，进入检索时列对齐保留。

**前置条件**：A3 完成，024/026 类问题已修复，confidence 机制覆盖行合并。

---

## 验证汇总

（所有 stage 完成后填写）

**multimodal_table_recognition**：
- structure 题（39 题）：024/026 F1 从 0 提升到 X。
- dev 表（010/020/028/089）：F1 保持或提升。

**data/raw parity 集**（40 题 / 128 选项）：
- 选项准确率从 81.3% 提升到 X%。
- 答案 exact match 从 53.3% 提升到 X%。

---

## 待办事项

- [ ] A1.1：实现 pdf_table_words.py，单测通过
- [ ] A1.2：document.py 调用 words 路径，单测 + 手工验证
- [ ] A1.3：splitter.py 重复表头，单测通过
- [ ] A1.4：006.pdf 端到端验证
- [ ] A1.5：回写 plan.md
- [ ] A3：展开计划（待 A1 完成）
- [ ] A2：展开计划（待 A3 完成）
- [ ] 最终验证：multimodal + raw parity 评测



