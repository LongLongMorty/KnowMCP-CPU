# Plan: 扫描版 PDF 表格重建

> 基于 `proposal.md` 方案 B；合并单元格填满每个覆盖位置。

- 选定方案：B（生成 Markdown 表格块，接受正文重复）
- 状态：Phase 1-5 完成

## 明确不做（Non-Goals）

- 不引入 ML/VLM/表格结构模型，只用 `parse_grid` 几何启发式。
- 扫描表格一律 `review`，不授予 `ok`。
- 不保存页面图片；只存 `table_bbox` / `page_size` / `table_raw`。
- 不改原生 PDF、图片表的现有解析路径。
- 不做跨页表格合并；每页最多一个表格块。
- 不回填旧索引。
- 本轮不做“从页面文本扣除表格区域”（方案 C）。

## Phase 1：OCR 行几何

- [x] 1.1 `src/knowmcp/parsers/document.py`：新增 `_ocr_lines(blob) -> list[OcrLine]`
  - 复用现有 `image_to_lines` + `filter_lines`；
  - `_ocr_rows` 改为调用 `_ocr_lines` 后再 `reconstruct_rows`，保持现有文本行为不变。
- [x] 1.2 `src/knowmcp/parsers/document.py`：`_ocr_pdf_page` 返回 `(text, lines)`，
  调用点（约 224 行）同步修改；内部仍用 `page.get_pixmap(dpi=self._pdf_dpi)`。
- [x] 1.3 测试：`tests/test_ocr_grid.py` 补 `_ocr_lines` 保留 box 的用例（假 OCR）。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_ocr_grid.py tests/test_document_parser.py -q`
  - 注意：找不到 `test_document_parser.py` 时改用 `tests/test_pdf_table_gate.py`。

## Phase 2：Grid → Markdown

- [x] 2.1 新模块 `src/knowmcp/parsers/scan_table.py`：`render_grid_markdown(grid)`。
  - 把 `TableGrid` 展开为矩形矩阵：rowspan/colspan 覆盖的每个位置都填同一个值；
  - `header_rows = grid.header_rows or 1`，且必须小于 `n_rows`；
  - 表头按列合并多行表头（去重后空格连接）；
  - 复用 `table_contract.render_markdown_table()` 做转义与分隔行；
  - `n_cols < 2` 或没有数据行时返回 `None`。
- [x] 2.2 测试：`tests/test_scan_table.py`
  - 普通 3×3、带 rowspan/colspan、单行表头、空网格；
  - 断言每行单元格数一致、合并值填满、表头拼接正确。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_scan_table.py -q`

## Phase 3：接入扫描页

- [x] 3.1 `src/knowmcp/parsers/document.py`：OCR 分支拿到 `lines` 后调用
  `parse_grid(lines, scale=self._pdf_dpi / 72, merge=True)`。
  - `scale` 语义：`_scale_lines` 做除法，传入 `dpi/72` 才能把像素换成页面点。
- [x] 3.2 通过门槛（`n_rows >= 3`、`n_cols >= 2`）后生成表格块：
  - `render_grid_markdown(grid)` 得到 Markdown + header；
  - `make_table_metadata(table_source="pdf_scan", table_id=f"page:{i}:scan_table:0",
    table_index=0, table_header=header, table_columns=grid.n_cols,
    table_rows=[0, 数据行数], page=i, table_quality=quality_from_grid(...),
    table_bbox=grid.bbox, page_size=[page.rect.width, page.rect.height])`；
  - `table_raw = "\n".join(reconstruct_rows(lines))[:6000]`；
  - 追加 `TextBlock(text=markdown, metadata=...)`，页面文本保持不变。
- [x] 3.3 `src/knowmcp/parsers/table_contract.py`：`TABLE_SOURCES` 增加 `pdf_scan`（一致性）。
- [x] 3.4 测试：`tests/test_scan_table.py` 增加集成用例
  - 用 PyMuPDF 建空白 PDF，monkeypatch `_ocr_pdf_page` 返回假 `OcrLine`；
  - `force_ocr=True` 解析，断言出现 `kind=table`、`table_source=pdf_scan`、
    `table_quality.status=review`、`table_bbox`/`page_size`/`table_raw` 存在。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_scan_table.py -q`

## Phase 4：端到端与证据链

- [x] 4.1 索引 `002.pdf` / `004.pdf`，检查：
  - `kind=table` chunk 数量与 Markdown 行数；
  - `citation.location.table_quality.status == "review"`；
  - `lookup_facts` 默认 `value=None`（review 扣留）；
  - `read_table_source` 的 `parsed`、`raw`、`table_bbox`、`page_size` 均存在。
- [x] 4.2 手工观察：`002.pdf` 的“货币资金”行能否在表格 Markdown 中找到；数值列是否对位。
  - 验证：临时脚本输出 + 人工核对，结果写入「最终验证证据」。

## Phase 5：文档与回归

- [x] 5.1 `docs/design.md`：扫描 PDF 表格来源、质量策略、坐标与 raw。
- [x] 5.2 `readme.md`、`CHANGELOG.md`：能力与限制。
- [x] 5.3 全量回归：`.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py`
- [x] 5.4 lint：`.\.venv\Scripts\python.exe -m ruff check <changed files>`

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-26 | Phase 3 | 用 `parse_grid(merge=True)` | 改为 `merge=False` + 新增 `row_tolerance`，扫描件按 0.5× 行高 | 默认 1.2× 行高把紧凑财报的相邻行并成一行 |
| 2026-11-26 | Phase 3 | 直接对整页 OCR 行聚类 | 新增 `trim_scan_lines`：找首个多列金额行为数据起点，向上找 ≥3 单元格的行为表头 | 整页聚类会把公司名/标题并进表头 |
| 2026-11-26 | Phase 3 | 保留数据行上方的所有标签行 | 丢弃单单元格的分节行（“流动资产：”） | 否则 grid 会多出一个假的左侧列 |
| 2026-11-26 | Phase 3 | 渲染时用 `grid.header_rows` | 用 `header_row_count` 以首个数据行为准 | `parse_grid` 会把第一条数据行也算进表头 |

## 最终验证证据

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-26 | `pytest tests/test_ocr_grid.py tests/test_document_parser_words.py tests/test_ocr_layout.py tests/test_ocr_office.py -q` | 42 passed | Phase 1 |
| 2026-11-26 | `pytest tests/test_scan_table.py -q` | 6 passed | Phase 2/3 |
| 2026-11-26 | `pytest tests/test_ocr_grid.py tests/test_scan_table.py -q` | 23 passed | 行容差与裁剪 |
| 2026-11-26 | 索引 002.pdf / 004.pdf | 分别为 6/4 个 table chunk；quality=review；facts 返回 `value=None, suppressed=True`；`read_table_source` 有 parsed/raw/bbox/page_size | Phase 4 |
| 2026-11-26 | 人工核对 002“货币资金”、004“销售商品” | 数值与图片一致：324,240,761.28 / 389,165,885.12；1,339,654,267.65 / 1,384,805,442.42 | Phase 4 |
| 2026-11-26 | `pytest -q --ignore=tests/test_index_interruption.py` | 526 passed, 3 skipped | Phase 5 全量 |
| 2026-11-26 | `ruff check <changed files>` | All checks passed | Phase 5 lint |

- 未覆盖项：003.pdf / 005.pdf 未逐页验证；一页多表的场景未验证；跨页表格未合并；
  旧索引不回填（需重新索引）。
- 手工观察：002 的表头可能多出一个空的左侧列（列头“资产”与行标签左边界差异导致），
  但行列查找与 facts 正常；003 的横向页面未测。

## 交接与阻塞信息

- 当前进度：计划完成，待用户确认。
- 未决问题：无（方案 B、填满合并单元格已确认）。
- 下一步：确认后从 Phase 1 开始。
