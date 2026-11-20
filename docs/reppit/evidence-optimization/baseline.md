# Baseline (B.0)：方案 B 实施前

日期：2026-11-20  
数据集：pilot native_pdf，50 题（001/006/007/008.pdf）  
索引：4 个文件，49 chunks

---

## 检索性能

| 指标 | 结果 |
|---|---|
| Hit@1 | 48/50（96.0%） |
| Hit@5 | 49/50（98.0%） |

**说明**：检索性能很好，96% 的题第一名就命中正确文件。

---

## 证据字段覆盖

| 字段 | 当前支持 |
|---|---|
| `citation.location.page` | ✅ 50/50（100%） |
| `citation.location.table_index` | ❌ 0/50（metadata 无此字段） |
| `citation.location.row_label` | ❌ 0/50（**不支持**） |
| `citation.location.col_label` | ❌ 0/50（**不支持**） |

**说明**：当前只有 page，缺 table/row/col 细粒度定位。

---

## 证据匹配

| 指标 | 结果 | 说明 |
|---|---|---|
| Page 匹配 | 30/50（60.0%） | top-1 的 page == evidence.page |
| Row 标签文本在 chunk 内 | **9/35（25.7%）** | 35 题标注了 row，只有 9 题的 top-5 chunk 包含该标签文字 |

**关键发现**：
- **Row 标签覆盖率只有 25.7%**，说明很多 chunk 虽然来自正确文件/页，但**行标签不在检索到的 chunk 文本里**（可能因为：分块边界切断、行标签在表头 metadata 未暴露、查询未命中该行）
- 这是方案 B 要解决的核心问题：通过 facts 表 + trigram 查询，**直接定位到包含目标行标签的单元格**

---

## 下一步

进入 B.1（建 facts 表），目标：
- Row 标签覆盖率从 25.7% 提升到 80%+
- 新增 `lookup_facts` 工具，支持单元格级证据
