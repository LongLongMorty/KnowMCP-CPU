# 表格解析优化工作总结

日期：2026-11-20

---

## 已完成工作

### Stage A1：原生 PDF 表格 words 坐标聚类（commit 93dec7d）

**实现内容**：
- `src/knowmcp/parsers/pdf_table_words.py`（217 行）：
  - `cluster_rows`：按 Y 坐标聚类重建表格行
  - `column_bounds`：从 X 间隙识别列边界
  - `detect_header_rows`：识别表头行数（年份/期间关键词）
  - `render_markdown`：渲染成 Markdown 表格
- `src/knowmcp/parsers/document.py`：对有干净文字层的 PDF 页面，调用 words 聚类提取表格，每张表生成独立 `pdf_table` block
- `src/knowmcp/chunking/splitter.py`：表格按整行打包（不用字符窗口重叠），每个 chunk 重复表头
- 测试：13 个单测，全部通过
- 文档：RePPIT 完整流程（research.md / proposal.md / plan.md）

**评估结果**（`scripts/eval_native_pdf_samerow.py`）：

| 数据集 | 同行覆盖率 | 说明 |
|---|---:|---|
| 006.pdf（干净原生 PDF） | 7/7（100%） | vs A1 前 3/7（43%） |
| 007/008.pdf（复杂表格） | 0/14 | 表格结构复杂，未识别 |

**覆盖范围**：
- multimodal 的 26 个 native_pdf（仅干净文字层）
- raw 的 24 个年报/募集说明书（待端到端验证）

---

### 防御性修复：私有区检测（commit de0c878）

**改动**：`src/knowmcp/quality.py` 添加 U+E000–U+F8FF 到可疑字符范围

**说明**：部分 PDF 嵌入字体缺少 ToUnicode CMap 时，字形可能映射到私有区。当前评估集（006/007/008）不需要此修复，但避免未来踩坑。

---

## 遗留问题

### 1. 复杂表格（007.pdf 第 2 页）

**现象**：
- 20 个表格行，但 `extract_tables` 返回 0 张表
- 表格行间距 20–90，中位数 24，95th 分位数 89
- 表格内有多个副标题段（"购置"、"报废"、"其他"），段间间距达 89

**根因**：
- `find_regions` 的 `max_row_gap=3.0` → limit = 3.0 × 6.0（中位数行距）= 18
- 表格行间距全部 > 18，每行被当成独立区域
- 即使改用 95th 分位数（89），`near(i)` 检查的是**任意相邻行**（包括折行文字），而非 table_row 到 table_row 的间距

**需要的改动**：
- 重写 `find_regions` 的遍历逻辑：跳过非 table_row，只检查 table_row 之间的间距
- 或：识别"折行文字"和"副标题行"，允许它们作为间隙存在

**复杂度**：中等偏高（需重构核心逻辑）

---

### 2. 跨页表格

**现象**：表头在上一页，数据在下一页（如 BYD 2024 年报第 10-11 页）

**需要**：
- 检测跨页表格：表头行 + 后续页的"续表"标记
- 合并逻辑：把后续页的数据行拼接到前一页的表头下
- 行号连续性：如 009.pdf（98 行表格跨 8 页）

**复杂度**：中等（需页级状态传递）

---

### 3. raw parity 端到端评测

**当前状态**：
- A1 改了解析层，但不知道对端到端检索的帮助有多大
- parity 基线：81.3% 选项准确率，53.3% 答案 exact match
- 需要完整索引 + LLM reader（reader-v3 + DeepSeek API）

**工作量**：较大（需重建评测环境）

---

## 收益分析

### A1 的核心价值

**不在"是否召回"，在"chunk 质量"**：
- **A1 前**：`page.get_text()` 的表格，列对齐丢失，值与行标签可能分离
- **A1 后**：Markdown 结构化表格，值与行标签在同一 Markdown 行，便于 LLM 定位

**示例**（006.pdf Q26）：
```
A1 前（page block）:
账龄 期末余额 期初余额
1年以内 160,112,139.83 180,032,578.58

A1 后（table block）:
| 账龄 | 期末余额 | 期初余额 |
|---|---|---|
| 1 年以内 | 160,112,139.83 | 180,032,578.58 |
```

---

## 下一步建议

### 选项 A：攻克复杂表格（007.pdf 类）
- 重写 `find_regions`，跳过非 table_row，只看 table_row 间距
- 工作量：1-2 天
- 收益：扩大覆盖范围（26 个 native_pdf → 可能 24+ 个）

### 选项 B：验证 A1 的端到端效果
- 在 raw 年报上建索引，手工查询 3-5 道财务题
- 工作量：2-3 小时（如果索引速度可接受）
- 收益：量化 A1 对实际检索的帮助

### 选项 C：转向其他优化方向
- HTML 解析质量（raw 有 377 个法规 HTML）
- 检索排序（rerank、chunk 边界）
- 分块策略（表格 chunk size、overlap）

### 选项 D：接受现状，文档化边界
- 在 `pdf_table_words.py` 注释里说明：适用于行间距均匀的表格，复杂表格（副标题、跨页）需独立优化
- 更新 README：说明 A1 覆盖范围和局限

---

## 推荐

**选项 D（接受现状）+ 选项 B（验证收益）**

理由：
1. A1 已覆盖主要场景（干净原生 PDF），收益明确（100% 同行覆盖率）
2. 复杂表格（007/008）是边界 case，投入产出比不高
3. 更重要的是验证 A1 对端到端检索的帮助，再决定下一步方向

---

## 技术债务

1. `assess_text` 对私有区字符的检测（已修复，但 007/008 不是这个问题）
2. `find_regions` 的 `near()` 逻辑：检查任意相邻行而非 table_row 间距（未修复）
3. 跨页表格合并（未实现）
4. 索引速度（启动时加载模型需 20 秒，增量索引快）

---

## 提交记录

- `93dec7d`: feat(parsers): extract native PDF tables via word-coordinate clustering
- `de0c878`: fix(quality): detect Private Use Area as garbled text
