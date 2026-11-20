# Proposal：证据优化方案对比

日期：2026-11-20

---

## 背景

硬件受限环境下，性能有上限，**证据质量是差异化优势**。当前 `citation.location` 只有 page，缺 row/col/cell，评测集期望完整的 `{page, row, col, cell}` 证据。

用户参考架构：SQLite 文档地图（docs/facts/atoms/visuals 表 + trigram/别名）。

---

## 方案 A：轻量级 metadata 扩展（不改 schema）

### 做法

**索引时**：
1. 在 `pdf_table` block 生成时（`document.py:223`），解析行/列标签：
   - `table.header: list[str]` → metadata `col_labels`
   - 从 Markdown 数据行首列提取 → metadata `row_labels: list[str]`
2. 在 `_split_table` 分块时（`splitter.py:118`），继承 `row_labels[table_rows[0]:table_rows[1]]`

**检索时**：
- `SearchResult.citation.location` 新增 `row_labels`、`col_labels` 字段（从 metadata 提取）
- Agent prompt 扩展：`"Cite row and column when available"`

### 改动范围

| 文件 | 改动 |
|---|---|
| `parsers/pdf_table_words.py` | 新增 `extract_row_labels(rows) -> list[str]` |
| `parsers/document.py` | pdf_table metadata 添加 `row_labels`/`col_labels` |
| `chunking/splitter.py` | `_split_table` 继承子集 row_labels |
| `models.py` | `citation.location` 添加 row_labels/col_labels |
| `config.py` | MCP prompt 提及行列标签 |

### 优点

1. **最小改动**：不改 schema，不新增表，只扩展 metadata JSON
2. **向后兼容**：旧数据无 row_labels，新数据有，渐进升级
3. **实现简单**：纯解析逻辑，无额外存储/查询成本
4. **覆盖评测集 50% 场景**：101 题中 50 题有 row 期望

### 缺点

1. **无单元格级定位**：metadata 只有行列**列表**，不知道具体值在第几行第几列
2. **无结构化事实**：无法支持"查某公司某年某指标"的精确匹配
3. **无别名归一化**：主体名/指标名的变体无法统一
4. **无 trigram 模糊匹配**：FTS5 对 CJK 分词依赖 jieba（外部依赖）

### 风险

- **评测指标不达标**：评测集期望 `evidence.cell`（单元格值），A 方案无法提供

---

## 方案 B：结构化 facts 表（中等改动）

### 做法

**索引时**：
1. 在 `pdf_table` 提取后，解析表格生成 `facts` 记录：
   ```python
   {
     "collection": "...",
     "source_path": "...",
     "page": 1,
     "table_index": 0,
     "row_index": 2,
     "row_label": "1年以内",
     "col_index": 1,
     "col_label": "期末余额",
     "value": "160,112,139.83",
     "normalized_value": 160112139.83,  # 数值型
     "unit": "元",
     "entity": "新疆东方环宇燃气股份有限公司",
     "period": "2025"
   }
   ```
2. 写入新表 `facts`（与 chunks 同库，随文件重建/删除同步）：
   ```sql
   CREATE TABLE facts (
     id INTEGER PRIMARY KEY,
     collection TEXT NOT NULL, source_path TEXT NOT NULL, file_hash TEXT NOT NULL,
     chunk_id TEXT,                     -- 指回包含该行的 chunk，供 read_context
     page INTEGER, table_index INTEGER,
     row_index INTEGER, row_label TEXT,
     col_index INTEGER, col_label TEXT, -- 扁平化多级表头，如"期末余额 坏账准备 金额"
     value_text TEXT NOT NULL,          -- 原文，不改写
     value_num REAL,                    -- 仅当 is_amount() 成立
     unit TEXT                          -- 来自已有 table_context
   );
   CREATE VIRTUAL TABLE facts_fts USING fts5(row_label, col_label, tokenize='trigram');
   ```
   已验证：本机 SQLite 3.53.1 支持 `tokenize='trigram'`，`'坏账准备'` 能命中 `'单项计提坏账准备的应收账款'`。
3. 新增 MCP 工具 `lookup_facts(collection, row, col, source?, page?)`：trigram 匹配行/列标签，返回单元格 + 完整 citation（page/table/row/col/chunk_id）。
4. `search` 结果中命中 pdf_table 的 chunk，`citation.location` 增加 `table_index`、`table_rows`。

### 改动范围

| 文件 | 改动 |
|---|---|
| `parsers/pdf_table_words.py` | `PdfTable` 已有 header/rows，新增 `cells()` 迭代 (row, col, label, value) |
| `parsers/document.py` | pdf_table block metadata 附带 cells（或由 pipeline 从 block 重算） |
| `db_schema.py` | 新增 facts / facts_fts 迁移 |
| `indexing/pipeline.py` | 写入/删除 facts，与 chunk 写入同事务 |
| `services/facts.py`（新） | 查询服务 |
| `server.py`、`config.py` | `lookup_facts` 工具 + agent 说明 |

### 优点

1. 单元格级证据：`{page, table, row, col, value}`，值原样返回，可逐字核对
2. 不依赖 embedding：trigram 查询在 CPU 上是毫秒级，适合受限硬件
3. 通用：只用表格几何结果，不看文件名或领域关键词
4. 是方案 C 的子集，schema 可平滑扩展

### 缺点

1. 覆盖面受限于表格提取：目前只有原生 PDF 的 `pdf_table`；扫描件/图片表格（OCR）、docx/xlsx 表格需后续接入
2. 存储增加：一张 20×5 表约 100 行 facts（相对 chunk 向量很小）
3. 行标签质量决定召回：折行/空标签（如"其中："）会影响匹配
4. agent 多一个工具，需要在 prompt 里讲清何时用

### 风险

- 删除/重建一致性：facts 必须随文件变更同步删除，否则返回过期证据（必须写测试）
- 多级表头扁平化后的列标签较长，trigram 匹配可能返回多个候选列，需要排序规则

---

## 方案 C：完整文档地图（docs/chunks/facts/atoms/visuals + 别名）

### 做法

按用户参考架构完整实现：
- `docs`：文档元数据主表（主体、期间、报告类型，复用 `reports` 表推断结果）
- `chunks`：现有页级块，加页码坐标（bbox）
- `facts`：同方案 B，另加 `entity`、`period` 列
- `atoms`：领域原子（条件/动作/文档/章节），面向法规类 HTML
- `visuals`：图片/图表的视觉事实（OCR 结果 + bbox）
- 主体名、指标名 trigram 索引；标题别名映射表

### 改动范围

方案 B 全部 + `reports.py`（docs 表）、法规 HTML 解析器（atoms）、OCR 管线（visuals + bbox）、别名表维护工具。

### 优点

1. 证据覆盖所有数据类型（表格、法规条款、图片）
2. 主体/期间过滤可做跨文档精确查询（"A 公司 2024 年 X 指标"）

### 缺点

1. 工作量大（估计是 B 的 3~4 倍），且多个子系统并行改
2. **atoms 和别名表有启发式风险**：条件/动作的抽取需要领域规则；别名映射（"中国平安"→"平安保险"）需人工维护或外部数据，违反"不做文件特定启发式"的约束，除非别名来源是文档自身（如"以下简称"声明）
3. visuals 需要 bbox，OCR 管线要改输出格式

### 风险

- 范围过大，难以在一个阶段内验证收益

---

## 方案对比

| 维度 | A（metadata 扩展） | B（facts 表） | C（完整地图） |
|---|---|---|---|
| **证据粒度** | page + row/col 列表 | page + table + row + col + cell | 全类型（表格/法规/图片） |
| **schema 改动** | 无 | +2 表（facts/facts_fts） | +5 表（docs/facts/atoms/visuals/aliases） |
| **存储增量** | 0（metadata JSON） | 中（~100 facts/表） | 大（+文档级主表+别名） |
| **索引时间** | 基本不变 | 小幅增加（未测，facts 写入为纯 SQL） | 增加较多（未测，涉及 OCR bbox） |
| **查询工具** | search 增强 | +lookup_facts | +lookup_facts +query_atoms +visual_search |
| **评测证据字段** | page + row 标签（pilot 101 题中 50 题标了 row） | page/table/row/col/value | 同 B，另加法规条款、图片 |
| **通用性** | 高（纯几何） | 高（纯几何） | 中（atoms 需领域规则，别名需维护） |
| **实现复杂度** | 低 | 中 | 高（B 的数倍） |
| **风险** | 证据不完整 | 删除同步测试 | 范围过大，启发式风险 |

---

## 推荐

**方案 B（结构化 facts 表）**

理由：
1. **投入产出比最优**：中等工作量，证据可到单元格，且值原样返回可逐字核对
2. **向前兼容**：是 C 的子集，后续可扩展 docs/atoms/visuals 而无需推倒重来
3. **无启发式风险**：facts 提取只用几何规则（行列坐标+单元格文本），不依赖领域知识或外部数据
4. **硬件友好**：trigram 查询是 SQLite 原生能力，无需额外依赖或 GPU

**下一步**：
- 用户确认选择方案 B
- 进入 Plan 阶段，拆解实施步骤（B.1 schema → B.2 解析 → B.3 查询 → B.4 测试）

**备选**：
- 若想先低成本见效，选方案 A（证据只到行标签）
- 若需要法规/图片证据，选方案 C（但要接受启发式风险和长周期）
