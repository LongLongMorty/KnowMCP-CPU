# Proposal: 扫描版 PDF 表格重建

> 基于 `research.md`。每条方案都能独立落地。

## 方案对比

| 方案 | 做法 | 改动范围 | 优点 | 缺点 | 风险 |
| --- | --- | --- | --- | --- | --- |
| **A. 只挂网格元数据** | 扫描页 OCR 后保留行框 → `parse_grid` → 把 `table_grid` + `table_quality` 挂到现有 page block 的 metadata；不新增表格块、不生成 Markdown/facts | `parsers/document.py`、`ocr/grid.py`（只读复用） | 改动最小；立刻暴露“这页有表格/质量如何”；不产生重复正文；不影响检索 | 没有单元格级 facts；`read_table_source` 没有 parsed Markdown；表格仍不可按行列查询 | 低 |
| **B. 生成 Markdown 表格块（推荐）** | A + 新增 `TableGrid → Markdown` 渲染；产出独立 `kind=table` block，带 `table_quality`（review）、`table_bbox`、`page_size`、`table_raw`；页面文本保持不变（接受重复） | `parsers/document.py`、`ocr/grid.py`、`parsers/table_contract.py`、`vectorstore/facts.py`（自动）、测试 | 打通 facts、质量、警告、`read_table_source` 全链；与图片/原生 PDF 表格行为一致 | 需要渲染器；合并单元格的 Markdown 语义要定；页面文本与表格重复 | 中 |
| **C. B + 从页面文本扣除表格区域** | 在 B 的基础上，把 OCR 行框映射到页面点，扣除表格区域后的文本作为 page block | B + `document.py` 文本扣除、坐标映射、更多回归 | 不重复；检索更干净；与原生 PDF 行为一致 | 坐标映射易错；可能误删正文；测试面更大 | 较高 |

## 明确不做（Non-Goals）

- 不引入 ML/VLM/表格结构模型；只用现有 `parse_grid` 几何启发式。
- 不给扫描表格授予 `ok`：一律 `review`，走警告 + facts 扣留。
- 不保存页面图片；`table_bbox`/`page_size` 只提供坐标。
- 不改原生 PDF、图片表的现有解析路径。
- 不做跨页表格合并；每页独立。
- 不回填旧索引；需重新索引后生效。
- 不在本轮做扫描页表格的 `ok` 阈值校准。

## 推荐

- **推荐：方案 B**
- 理由：
  - 唯一能打通 `facts` / `lookup_facts` / `read_table_source` 的方案，收益与现有证据链一致；
  - 复用 `parse_grid`、`quality_from_grid`、`make_table_metadata`、`facts_from_chunk`，新增代码集中在“行几何 + Markdown 渲染”；
  - 重复正文是已知代价，先不扣正文，避免误删风险；C 可在 B 稳定后单独做。
- **不推荐 A**：只加元数据，用户仍然查不到单元格，和现有图片表能力倒退。
- **不推荐本轮做 C**：收益是“去重”，但坐标映射和误删风险明显高于 B，适合作为后续优化。

## 待用户决策

- [ ] 选哪个方案？（建议 B）
- [ ] Non-Goals 是否认可，尤其是“扫描表格一律 review、不扣正文、不回填旧索引”？
- [ ] 合并单元格的 Markdown 渲染规则：重复合并值，还是只保留左上角、其余留空？（影响 facts 的行列标签）
