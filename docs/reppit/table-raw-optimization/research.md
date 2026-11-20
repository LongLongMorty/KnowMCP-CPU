# Research：multimodal_table_recognition 和 raw 两个数据集的优化方向

日期 2026-11-20。只描述现状，未改任何代码。

## 1. 两个数据集是什么

### 1.1 `data/multimodal_table_recognition`

表格理解基准，20MB，92 个文件。

| 类型 | 文件数/题数 | 说明 |
|---|---|---|
| native_pdf | 26 个 PDF / 220 题 | 有文字层的原生 PDF |
| scanned_pdf | ~6 个 PDF / 20 题 | 扫描 PDF，文字层很少 |
| image | 66 个图片 / 668 题 | png/jpg/webp，主要是截图和照片 |

题目共 908 题，有答案的只有 101 题（pilot set）。三类题型：
- `structure`（39 题）：恢复表格网格（JSON 格式，cell triplet F1 评测）
- `extract`（653 题）：从表格提取数值或文字
- `thinking`（216 题）：跨行/跨表推理

持有集（frozen）：024（多级表头）、026（合并列）——已评测，general 策略 F1 = 0。

**当前管线覆盖**：`image.py` 对图片做 OCR + `parse_grid` + `extract_table_context`；`document.py` 对 PDF 用 `page.get_text()` 加 `table_context`，不调 `find_tables`。

### 1.2 `data/raw`

实际场景语料，343MB，五个子类。

| 子类 | 文件 | 大小 | 格式 |
|---|---|---|---|
| financial_contracts | 14 PDF | 106MB | 合同 / 募集说明书 |
| financial_reports | 10 PDF | 105MB | 年报（BYD、CATL、中移动、招商银行、中建、美的，2024/25 年） |
| insurance | 16 PDF | 7.2MB | 保险条款 |
| regulatory | 377 HTML + 130 PDF + 6 TXT | 72MB | CSRC 法规 + 附件 |
| research | 20 PDF | 54MB | 行业研究报告 |

配套题目：`data/public_dataset_a/public_dataset_upload/questions/group_a/`，每类 20 题，共 100 题，答案字段全部为空（split A，尚未标注答案）。题目引用 `doc_ids`，指向 raw 子目录里的文件名。

---

## 2. 两个数据集的核心问题各是什么

### 2.1 multimodal_table_recognition：通用表格结构恢复

**当前状态**（`docs/table-generalization-plan.md`）：

- dev 表（010/020/028/089）：只有 010/089 在 general 下有较好 F1（0.952/0.955）；020 在 general 下是 0.000，只有 budget profile 才到 0.920；028 一直是 0.390。
- held-out（024/026）：**两张都是 0**。024 多了一列，列路径/表头全错；026 把 16 行压成了 5 行。
- 消融结论：020/010 的高分依赖表特定规则（budget/schedule profile），不代表泛化。
- confidence/abstain 信号：OCR 覆盖率 + 表头填充率 + 策略一致性；024 能正确 abstain，026 false positive（`needs_review=False` 但 F1=0）。

失败的根本原因已被定位：
- 024：多级/合并表头，列数识别错误。
- 026：行合并，OCR 把邻行文字归到同一格，导致行数从 16 变成 5。
- 028：列合并/rowspan，启发式没有覆盖。

这三类问题在财务报表里普遍存在，不是个例。

**extract/thinking 题目的检索路径**：这 653+216 题在当前 RAG 链路里的问题不是表格结构，而是：
- PDF 表格文字用 `get_text()` 抽取后，列对齐丢失，数字可能错列。
- 图片表格走 OCR→plain text，连列对齐都没有，数字更难关联到行/列头。
- 分块后，表头单位/货币/注释可能落在不同 chunk，`extract_table_context` 能补回一部分，但不覆盖列头本身。

### 2.2 `data/raw`：实际场景的端到端检索

**当前状态**：已有评测基线（`docs/reppit/complex-pdf/blind-v2-run.json`）。这就是之前的 `data/complex_documents`。

- **评测指标（blind-v2，140 选项，40 题）**：
  - 逐选项判断：准确率 95.7%，macro F1 = 0.972
  - 答案抽取：exact match 35/40 = 87.5%
  - 后端：DeepSeek-V4.1-Flash-1017（dev-api）

raw 题目的关键特点：
- 多文档：每题 `doc_ids` 包含 2–4 个文件，需要跨文档检索。
- 题型混合：判断题 / 单选 / 多选 / 计算题 / 推理判断，不只是事实查找。
- 表格密集：financial_reports 是年报，financial_contracts 是债券募集说明书，两类都有大量财务表格。
- 法规 HTML：377 个 HTML 文件，当前 `html.py` 解析器存在。

**错误原因未分类**（尚无失败案例的根因归纳）：
- 6/140 选项判断错误：4 个判成 insufficient（3 个本应 supported，1 个本应 contradicted），2 个 supported/contradicted 互判错
- 5/40 答案错误（2 个 abstain，3 个 inexact）
- 没有按根因分类（检索召回、表格解析、跨文档推理、单位/时间对齐等）

---

## 3. 优化改进点识别（不针对特定文件，要求通用）

### 3.1 表格结构恢复（multimodal_table_recognition）

**A. 多级/合并表头（024 类）**
- 当前 `_header_rows` / `_header_cols` 只看第一行/列。多级表头需要识别"同一格横跨多列"的 spanning cell，然后把这几行一起算作表头。
- OCR 检测：合并格通常无垂直线（rule/box 策略）或背景色相同（shaded）。
- 通用改法：在 `_rule_grid` 和 `_shaded_grid` 里，当相邻行的起止 x 坐标重叠超过阈值，推断为合并格，计入 `header_rows`。这不依赖具体内容，只依赖几何信息。

**B. 行合并（026 类）**
- OCR 把多个物理行的文字放进同一个包围框，导致行数丢失。
- 通用改法：在 box 聚类前，检测 OCR line 的 y 中心间距分布；当间距明显小于主分位数时，拆分该 line（依赖 `OcrLine.bbox`）。这不依赖内容，依赖 OCR 的几何输出。

**C. confidence/abstain 覆盖"行合并"这类共同错误**
- 当前信号无法识别 026 这种情况（三种策略都犯同样错误）。
- 通用改法：加入"网格行数 / OCR 文本行数" 比例信号（`row_density`），但当前实验结论是 dev/held-out 重叠，单独靠它不够。更可靠的信号是：在 rule/shaded 策略下，检查每个推断出的"表格行"里有多少 OCR line（如果一行对应超过 N 条 OCR line，很可能是行合并）。

**D. 结构评测链路自动化**
- 当前 `questions.jsonl` 里 908 道题，answer 有值的只有 101 道（pilot set）。
- 增加 answer 标注覆盖，尤其是 structure 类 39 题（都有 gold JSON），才能让评测驱动改进。
- 评测脚本已有（`table_eval_report.py`）；缺的是 structure 题的 `structure_pred/` 目录里有多少 pred JSON 是由生产代码自动生成的。

### 3.2 RAG 链路对原生 PDF 表格的覆盖（raw + multimodal 的 native_pdf）

**A. PDF `find_tables` 路径目前被绕过**
- `document.py:169` 调 `page.get_text()`，拿到的是不带列对齐的 plain text。
- pymupdf 的 `page.find_tables()` 返回结构化单元格，能正确识别 merged cell 和多级表头，实测 `006.pdf` 第 1 页找到 2 张表，第一张 10×13。
- 通用改法：在 PDF 解析器里，当一页用 `get_text()` 得到的文字里有表格特征（`looks_like_table()`），**且** `find_tables()` 找到至少一张表，则把该表格以 Markdown 格式（`|` 分隔）附加到 TextBlock，或者替换 plain text。这不针对某个报告，对所有原生 PDF 表格都适用。
- 风险：合并格的 `extract()` 返回 `None` 占位符，需要向前填充才能让每个 cell 都有标题。

**B. 分块后表头丢失**
- `table_context.py` 能提取单位/货币/注释并重复到每个 chunk，但不能重复列头。
- 通用改法：在 Markdown 表格拆块前，把表头行复制到每个子块的第一行。这已经在 `spreadsheet.py` 里为 Excel 实现过（`spreadsheet_rows_per_block + header repeat`），可以复用同样的逻辑给 PDF 表格和图片表格。

**C. 法规 HTML 解析覆盖**
- `data/raw/regulatory/html/` 有 377 个 HTML 文件，附件 PDF 有法规条款。
- `html.py` 解析器已存在，能转 Markdown（`markdownify` 路径）。但 raw 语料目前没有任何索引，也没有对应的评测基线。
- 优先级：先标注答案 → 建索引 → 跑评测 → 再优化。

### 3.3 raw 语料：从已有基线找剩余错误

- blind-v2 已经冻结并跑过一次（95.7% / 87.5%），blind 集不能再拿来调参。
- 剩余 6 个选项错误、5 个答案错误需要先归因：其中 4 个 insufficient 更像检索没召回证据，2 个互判错更像证据读错（表格错列、单位或年份没对齐）。
- 归因只能在 dev/parity 集上做，不能看 blind 集的具体题目再改代码，否则 blind 结果失效。

---

## 4. 关键文件路径

| 文件 | 作用 |
|---|---|
| `src/knowmcp/ocr/grid.py:618 parse_grid` | 表格网格恢复入口，含 profile 和 confidence |
| `src/knowmcp/ocr/layout.py` | OCR line 过滤与行重建 |
| `src/knowmcp/parsers/image.py` | 图片解析，调 `parse_grid` |
| `src/knowmcp/parsers/document.py:169` | PDF 解析，`page.get_text()`，不调 `find_tables` |
| `src/knowmcp/parsers/table_context.py` | 单位/货币/注释提取，重复到每个 chunk |
| `src/knowmcp/parsers/spreadsheet.py` | Excel 解析，含表头重复逻辑（可供参考） |
| `scripts/table_eval_report.py` | 五套表格评测一键运行 |
| `data/multimodal_table_recognition/questions.jsonl` | 908 道题，807 道无答案 |
| `data/public_dataset_a/public_dataset_upload/questions/group_a/` | raw 对应的 100 道题，全无答案 |

---

## 5. 待确认

1. **multimodal_table_recognition 的优先级**：是先把 structure 类 39 题的 answer 标注完，让评测能驱动改进；还是直接在代码里攻 024/026 类的问题？
2. **raw 语料的第一步**：是否先在 dev/parity 集上对错误做根因归类（检索召回 vs 表格读错），再决定改解析还是改检索？
3. **PDF `find_tables` 路径**：是否接受在现有 `document.py` 里为有文字层的 PDF 增加一条 Markdown 表格路径（`find_tables` → 结构化 Markdown 替代 plain text）？这个改动对所有原生 PDF 表格都生效，不针对特定报告。
4. **图片表格的 structure 路径**：当前 `parse_grid` 只在 `image.py` 里保存 `table_grid` 到元数据，但检索时用的是 `text` 字段（plain OCR 文字）。是否要把 grid 渲染成 Markdown 加入 text？
