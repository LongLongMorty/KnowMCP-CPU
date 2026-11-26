# Plan: grid 恢复改进（020 / 028）

- 选定方案：B（新增 anchor 策略 + 020 行保留）
- 状态：Phase 1-5 已完成

## 明确不做（Non-Goals）

- 不引入 ML/VLM/Table Transformer，不做 GPU 依赖。
- 不替换或修改 RapidOCR 引擎/模型。
- 不对 020/028 写死文件名或尺寸。
- 不改 `TableGrid` 的 JSON schema（`n_rows/n_cols/header_rows/header_cols/cells/confidence/strategy/needs_review`）。
- 不改表格契约、facts、citation、检索排序。
- 不自动重建索引。
- 不把 TEDS 评测脚本/`apted` 作为生产依赖提交。
- 不降低全局 rule 二值化/投影阈值；线检测保持现状，028 由 anchor 解决。

## Phase 1：020 单位行误删修复

- [x] 1.1 `src/knowmcp/ocr/grid.py`：修改 `_drop_unit_row()`
  - 命中“单位单元格占比 ≥80% 且首列文本 >10 字”时，不再删除整行。
  - 首列按行拆分，保留最后一个非空行作为行标签（020 为 `Revenue from Government`）；若只有一行则保留整段。
  - 清空列 1..N 的单位单元格，保留新行，后续行号不下移。
- [x] 1.2 `tests/test_ocr_grid.py`：新增 `_drop_unit_row` 单元测试
  - 输入行：`["Program 1.1...\nactivity...\nRevenue from Government", "S'000", "$'000"]`
  - 断言输出仍有一行，首列为 `Revenue from Government`，单位单元格为空。
  - 输入普通单位行（首列短/无多行）时仍按原逻辑删除。
- [x] 1.3 验证
  - `python -m pytest tests/test_ocr_grid.py -q`
  - 重新生成 020：`python scripts/table_structure_baseline.py --image 020.png --merge --profile budget`
  - 断言 020 为 8×6；`table_eval_report.py --only structure` 的 Cell F1 应约 0.836（当前 0.200）。

## Phase 2：anchor 策略

- [x] 2.1 `src/knowmcp/ocr/grid.py`：新增行分组/表头/锚点 helper
  - `_group_rows(lines, tolerance)`：复用 `_box_grid` 的按 `center_y` 聚类逻辑，避免复制。
  - `_distinct_centres(group, tolerance=20)`：合并相近 x 中心。
  - `_header_group(groups)`：取“不同 x 中心数最多”的行组；数量相同取最靠上的一组。
  - `_time_anchors(lines, first_col_right, header_bottom)`：第一列中匹配 `\d{1,2}[:：]\d{2}` 的行，按 y 排序。
- [x] 2.2 新增 `_anchor_grid(lines, *, merge=True) -> tuple[TableGrid, float] | None`
  - 条件：表头不同列中心 ≥3，第一列时间锚点 ≥2；否则返回 `None`。
  - 列：表头中心 → 列边界；表头已含时间列时不额外插入左列。
  - 行：`[header_center] + time_anchor_centers`；只分配表头底部以下的 OCR line，忽略标题/院系信息。
  - 分配：按最近列中心/最近行中心把 line 放入 cell；多行文本用 `\n` 连接。
  - `header_rows=1`、`header_cols=1`；相邻行同列文本归一化后相同则合并 `rowspan`（仅 anchor 策略）。
  - 返回 `(grid, coverage)`；coverage = 已分配 line 数 / 表头及以下 line 数。
- [x] 2.3 `tests/test_ocr_grid.py`：新增 anchor 单元测试
  - 合成 3×3 课程表：表头 3 列、第一列 2 个时间锚点、相邻重复课程单元格。
  - 断言 `n_rows=3`、`n_cols=3`、重复课程合并 `rowspan=2`、单元格文本正确。
  - 无时间锚点时 `_anchor_grid` 返回 `None`。
- [x] 2.4 验证
  - `python -m pytest tests/test_ocr_grid.py -q`
  - 直接调用 `_anchor_grid` 对 028 的真实 OCR line，断言 11×6、Cell F1 1.000（临时脚本或 pytest 手动观察）。

## Phase 3：策略选择与回归

- [x] 3.1 `src/knowmcp/ocr/grid.py`：`parse_grid()` 接入 anchor
  - 保留现有 `box`、`shaded`、`rule` 计算。
  - 计算 `anchor = _anchor_grid(scaled, merge=merge)`。
  - 选择顺序：
    1. shaded 可用 → shaded；
    2. `anchor` 可用，且 `rule`/`box` 维度一致性 `<0.7`（或 rule 为 None 且 box 维度/coverage 明显异常）→ anchor；
    3. rule 可用 → rule；
    4. 否则 box。
  - `strategy="anchor"`，沿用 coverage/header/agreement 置信度与 `needs_review`。
  - 不改变 `TableGrid` 字段。
- [x] 3.2 `tests/test_ocr_grid.py`：选择逻辑测试
  - rule 与 box 维度冲突时选 anchor。
  - 无 anchor 时保持原策略顺序。
- [x] 3.3 回归
  - 重新生成 010/020/028/089：
    - `010 --merge --profile schedule`
    - `020 --merge --profile budget`
    - `028 --merge --profile general`
    - `089 --merge --profile general`
  - `python scripts/table_eval_report.py --only structure`：010/089 不降；020 Cell F1 ≥0.83；028 Cell F1 =1.000。
  - 运行临时 TEDS-like 脚本：028 TEDS-like ≥0.99；020 记录实际值；010/089 不降。
- [x] 3.4 验证
  - `python -m pytest tests/test_ocr_grid.py tests/test_ocr_layout.py -q`
  - `python -m pytest -q --ignore=tests/test_index_interruption.py --ignore=tests/test_onnx_reranker.py`
  - `ruff check src/knowmcp/ocr/grid.py tests/test_ocr_grid.py`

## Phase 4：文档与证据

- [x] 4.1 更新 `docs/reppit/grid-recovery/research.md`：把“原型”改成“实现后实测”，补 020/028 最终指标。
- [x] 4.2 更新 `docs/table-generalization-plan.md`：020/028 从失败项改为已恢复，注明 anchor 策略和 rowspan 合并。
- [x] 4.3 把预测命令、`table_eval_report` 输出、TEDS-like 输出写入「最终验证证据」。

## Phase 5：shading 性能修复

- [x] 5.1 `src/knowmcp/ocr/grid.py`：`_shaded_grid()` 改用 `np.bincount` 过滤尺寸 + `ndimage.find_objects` 取包围盒，去掉逐组件全图 `np.where`
- [x] 5.2 `tests/test_ocr_grid.py`：新增“大量 1px 彩色噪声组件返回 None”测试
- [x] 5.3 验证
  - 66 张 smoke 修复前后 `status/n_rows/n_cols/strategy/confidence/needs_review/cells` **0 差异**
  - 累计耗时 `5886.7s -> 388.7s`（约 15×），median `9.99s -> 5.02s`，max `2126.1s -> 17.78s`
  - `pytest tests/test_ocr_grid.py tests/test_ocr_layout.py -q`：19 passed
  - `pytest -q --ignore=tests/test_index_interruption.py`：476 passed, 3 skipped
  - `ruff`：All checks passed

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-24 | Phase 1 | 只修 `_drop_unit_row` | 同时修 `_header_rows`：多行年份表头按单行长度判断，而不是整段长度 | 020 行恢复后 `2011-12 / Estimated / actual` 被误判为数据行，导致 `header_rows=0`、triplet 列路径变成 `cN` |
| 2026-11-24 | Phase 2 | 新增 anchor 策略 | 同时把 `_box_grid` 的行聚类抽成 `_group_rows()` 共用；rowspan 合并用 NFKC + 去空白后的 key | 避免两套行聚类漂移；兼容全角括号/空白差异 |
| 2026-11-24 | Phase 3 | 按 rule/box 维度冲突选 anchor | 额外要求 anchor 同时增加行数和列数；010 的 anchor 是 11×12、Cell F1 0，因此不启用 | 010 的 box 已经正确，避免 anchor 误伤 |
| 2026-11-24 | Phase 5 | 计划外追加 shading 性能修复 | 66 张 smoke 发现 `_shaded_grid` 逐组件 `np.where` 导致 051 单张 2126s；改为 `bincount + find_objects` | 不改变 grid 结果，但解决噪声图片的 O(组件×像素) 长尾 |

## 最终验证证据

> Test 阶段填写；命令和输出摘要照实记录。

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m pytest tests/test_ocr_grid.py -q` | 7 passed | 单位行保留 + 多行表头 |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m ruff check src/knowmcp/ocr/grid.py tests/test_ocr_grid.py` | All checks passed | Phase 1 lint |
| 2026-11-24 | `python scripts/table_structure_baseline.py --image 020.png --merge --profile budget` | 020: 8x6 cells=35 | 行数恢复 |
| 2026-11-24 | `python scripts/table_eval_report.py --only structure` | 020 Cell F1 0.920；010 1.000；089 0.955 | 010/089 未回归 |
| 2026-11-24 | `python <temp>/table_teds_eval.py --tables 020` | TEDS-like 0.888，Cell F1 0.920 | Phase 1 目标 ≥0.83 达成 |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m pytest tests/test_ocr_grid.py -q` | 9 passed | Phase 2 anchor + Phase 1 |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m ruff check src/knowmcp/ocr/grid.py tests/test_ocr_grid.py` | All checks passed | Phase 2 lint |
| 2026-11-24 | `python <temp>/anchor_real_eval.py`（028 真实 OCR） | 11×6，28 cells，coverage 1.0，Cell F1 1.000，TEDS-like 1.000 | Phase 2 目标达成 |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m pytest tests/test_ocr_grid.py tests/test_ocr_layout.py -q` | 18 passed | Phase 3 grid/layout |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py --ignore=tests/test_onnx_reranker.py` | 469 passed, 3 skipped | Phase 3 全量回归 |
| 2026-11-24 | `python scripts/table_eval_report.py --only structure` | 010 1.000；020 0.920；028 1.000；089 0.955 | 4 张表 Cell F1 |
| 2026-11-24 | `python <temp>/table_teds_eval.py` | 均值 TEDS-like 0.944，TEDS-Struct 0.970，Cell F1 0.969 | 4 张表最终指标 |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py` | 475 passed, 3 skipped | 包含 ONNX reranker；仅排除既有 Windows disk I/O 文件 |
| 2026-11-24 | `python scripts/table_generalization_report.py` | 024: 9×8, Cell 0.102, review=True；026: 5×8, Cell 0.000, review=False | held-out 未泛化 |
| 2026-11-24 | `python <temp>/generalization_teds_eval.py` | 024 TEDS 0.817/Struct 0.765；026 TEDS 0.340/Struct 0.390 | held-out TEDS-like |
| 2026-11-24 | `pytest tests/test_ocr_grid.py tests/test_ocr_layout.py -q` | 19 passed | Phase 5 shading 修复 |
| 2026-11-24 | 66 张 smoke 前后对比 | 字段差异 0；累计 5886.7s → 388.7s；median 9.99s → 5.02s；max 2126.1s → 17.78s | 性能修复且结果不变 |
| 2026-11-24 | `pytest -q --ignore=tests/test_index_interruption.py` | 476 passed, 3 skipped | 最终全量 |
| 2026-11-24 | `ruff check src/knowmcp/ocr/grid.py tests/test_ocr_grid.py` | All checks passed | 最终 lint |

- 未覆盖项：其他版式表格、PDF 原生表格、扫描 PDF 表格；本轮只针对 OCR grid。
- 手工观察：待 Test 阶段填写。

## 交接与阻塞信息

- 当前进度：Phase 1-5 全部完成（020 8×6/Cell 0.920；028 11×6/Cell/TEDS 1.0；010/089 未回归；66 张 smoke 0 崩溃；性能 15× 提升；476 passed）。
- 未决问题：无（方案 B、020 保留最后一行已确认）。
- 已尝试与报错摘要：020 行恢复后曾因 `_header_rows` 的总长度阈值导致 `header_rows=0`，已改为按单行最大长度判断；010 的 anchor 是 11×12/Cell 0，因此选择条件要求 anchor 同时增加行数和列数；`_shaded_grid` 逐组件 `np.where` 已改为 `bincount + find_objects`。
- 下一步：由用户决定是否提交；提交前先看 `git status`，不要混入 `docs/reppit` 过程文档（除非用户要求留档）。
