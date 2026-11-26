# Proposal: grid 恢复改进（020 / 028）

> 基于 `research.md`。目标：修 020 少 1 行、028 少 2 行/1 列，同时不回归 010/089。

## 方案对比

| 方案 | 做法 | 改动范围 | 优点 | 缺点 | 风险 |
| --- | --- | --- | --- | --- | --- |
| A：现有策略内最小修复 | 020 改 `_drop_unit_row()` 保留首列；028 在 `_rule_grid()` 补表头列边界、按时间锚点拆行、相邻重复单元格合并 rowspan | `ocr/grid.py`、`tests/test_ocr_grid.py` | 改动集中、见效快、不新增策略 | 028 的规则仍绑定 rule/time 启发式；阈值/合并条件需小心 | 中低 |
| B：新增锚点 grid 策略（推荐） | 新增 `_anchor_grid()`：表头最大不同列中心定列，第一列时间/节次锚点定行，相邻相同单元格合并 rowspan；020 共用行保留修复；锚点不可用时回退现有策略 | `ocr/grid.py`、`tests/test_ocr_grid.py`、评测脚本 | 028 原型 11×6、Cell/TEDS 1.0；对课程表类通用；与现有 rule/box 解耦 | 新增策略与选择逻辑；需要防止 010/089 回归 | 中 |
| C：候选评分 + abstain | 同时生成 box/rule/shaded/anchor 候选，用 coverage、header fill、维度一致性、行列密度评分选优；歧义时 `needs_review` | `ocr/grid.py`、评测/回归 | 最稳，能处理多策略冲突；可解释置信度 | 改动最大；评分需标定；可能仍选不到好候选 | 中高 |

## 方案 A：现有策略内最小修复

### 做法

1. **020**
   - `_drop_unit_row()` 命中“单位单元格 + 长首列文本”时，不再删除整行：
     - 清空列 1..N 的单位单元格；
     - 首列保留最后一行非单位文本（`Revenue from Government`），或保留整段文本作为回退。
   - 保持 `_drop_year_row()` 不变。
2. **028**
   - 在 `_rule_grid()` 中：
     - 用表头 OCR 行（不同 x 中心最多的行）补缺失列边界；周三/周四之间补到 x≈1236。
     - 对每个 rule 行，若首列出现多个时间锚点（如第一节/第二节），按锚点中点拆成多行。
     - 对拆分后的相邻相同单元格合并 `rowspan`（仅时间/节次表或显式开关）。
3. 测试：
   - 020：单位行 + 标题 + 数据行同组时，行数保持 8，Revenue 不丢。
   - 028：rule 漏检竖线/横线时，锚点补列、拆行、合并 rowspan，得到 11×6。
   - 010/089 回归不变。

### 预期

- 020：8×6，Cell F1 ≈0.836，TEDS-like ≈0.82–0.83。
- 028：11×6，Cell F1 1.000，TEDS-like 1.000（原型）。
- 010/089：保持当前指标。

### 明确不做（A）

- 不新增 strategy，不改 `parse_grid()` 的选择顺序。
- 不降低全局 rule 二值化/投影阈值（避免误检其他表）。
- 不做通用 rowspan 推断，只在时间/节次表启用。

## 方案 B：新增锚点 grid 策略（推荐）

### 做法

1. 新增 `_anchor_grid(lines, ...) -> TableGrid | None`：
   - **表头行**：取“不同 x 中心数最多”的 OCR 行组（028 为 6 个：时间 + 5 个星期）。
   - **列**：用表头中心生成列边界；若表头已含时间列，不再额外插入左列。
   - **行锚点**：第一列中匹配 `\d{1,2}[:：]\d{2}` 或“第N节”的文本行；至少 2 个才启用。
   - **分配**：按最近表头中心/最近行锚点把 OCR line 放入 cell；表头以上的标题行忽略。
   - **rowspan**：相邻行同列文本归一化后相同，则合并为 `rowspan`（仅锚点策略）。
2. `parse_grid()` 选择：
   - 计算 anchor 候选；
   - 当 anchor 存在且 `n_rows >= 3`、`n_cols >= 3`、coverage/header fill 不低于 rule/box 时，优先 anchor；
   - 否则保持现有 shaded → rule → box 顺序；
   - `strategy="anchor"`，置信度沿用 coverage/header/agreement 机制。
3. 020 共用 A 的 `_drop_unit_row()` 行保留修复。
4. 测试：
   - 028 合成/真实图：11×6、Cell F1 1.0、rowspan=2。
   - 020：8 行、Revenue 保留。
   - 010/089：不回归；010 仍走 schedule/box 或 anchor 但指标不降。
   - 无时间列的普通表：anchor 返回 None，不影响现有路径。

### 预期

- 028：11×6，Cell F1 1.000，TEDS-like 1.000（已用临时原型验证）。
- 020：8×6，Cell F1 ≈0.836（行保留原型）。
- 010/089：保持或略升；010 若走 anchor，需回归确认不降。

### 明确不做（B）

- 不做 ML/VLM/table transformer；仍是 CPU 几何启发式。
- 不替换 OCR 引擎，不改 RapidOCR 模型。
- 不为单张表加 `if table_id == "028"` 规则。
- 不改表格契约、facts、检索链路。
- 不把 `apted` 加进运行时依赖；TEDS 仅评测用。

## 方案 C：候选评分 + abstain

### 做法

1. 保留现有 shaded/rule/box，新增 anchor 候选。
2. 每个候选计算：
   - OCR coverage（已分配到 cell 的 line 比例）
   - header fill
   - 与其它候选的维度一致性
   - `row_density` / 行锚点覆盖
3. 选择分数最高的候选；分数接近或 `needs_review` 时保留 metadata，不强行输出。
4. 020 的 `_drop_unit_row()` 修复仍需要单独做。

### 明确不做（C）

- 不引入新的表格结构模型。
- 不为了分数对单张表调参。
- 不改变 `TableGrid` 外部 schema。

### 适用判断

如果后续还有大量不同版式的表格，C 的评分层值得做；本轮只有 020/028 两个明确失败，C 的标定成本大于收益。

## 明确不做（Non-Goals）

> 三个方案共同遵守。

- 不引入 ML/VLM/Table Transformer，不做 GPU 依赖。
- 不替换或修改 RapidOCR 引擎/模型。
- 不对 020/028 写死文件名或尺寸。
- 不改 `TableGrid` 的 JSON schema（`n_rows/n_cols/header_rows/header_cols/cells/confidence/strategy/needs_review`）。
- 不改表格契约、facts、citation、检索排序。
- 不自动重建索引。
- 不把 TEDS 评测脚本/`apted` 作为生产依赖提交。

## 推荐

- **推荐：方案 B。**
- 理由：
  1. 028 的失败不是“少一条规则”，而是 rule 线本身不可靠；继续在 rule 内补线会越来越依赖图像颜色/阈值。
  2. OCR 已经提供了表头列锚点和节次行锚点，锚点策略更直接，原型已经达到 11×6、Cell/TEDS 1.0。
  3. 020 是独立的单位行删除 bug，B 共用一个小修复即可，不需要新策略。
  4. C 的候选评分是下一步的架构演进；当前只有两个明确失败，先做 B 更划算。
- 明确不推荐：
  - A：能快速提分，但 028 仍然依赖 rule 漏检补丁，后续版式变化容易再坏。
  - C：本轮范围下过重，评分标定成本高。

## 待用户决策

- [ ] 选 A / B / C？
- [ ] 020 首列保留策略：保留最后一行（`Revenue from Government`）还是保留整段标题+Revenue？
- [ ] 028 rowspan 合并是否只对“时间/节次表”启用？
- [ ] 是否接受新增 `strategy="anchor"` 以及 `needs_review` 的现有语义？
- [ ] Non-Goals 是否认可？
