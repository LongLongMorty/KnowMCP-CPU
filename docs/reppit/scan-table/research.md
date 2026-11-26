# Research: 扫描版 PDF 表格重建

> 只描述现状，不含修改建议。
> 状态：调研完成，扫描样本已实测。

## 结论摘要

- 扫描/OCR 页当前**只输出页面文本**：`document.py:239` 在 `used_ocr=True` 时跳过 `extract_tables`。
- OCR 引擎已经返回带 box 的行（`OcrLine`），但 `_ocr_rows` 只保留字符串，几何信息被丢弃（`document.py:153-166`）。
- 页面以 `dpi=150` 渲染（`config.py:270`），像素→点比例为 `72/150`；`parse_grid(scale=...)` 已支持这种回映射。
- 图片表已有 `parse_grid` + `quality_from_grid` + `read_table_source`，但**没有 `TableGrid → Markdown` 渲染器**；扫描表要进入 facts 必须补这一层。
- 页面文本目前包含表格文字；原生 PDF 用 `text_outside` 扣除表格区域（`document.py:252`），扫描页没有对应处理。
- **实测基线（2026-11-26）**：`002.pdf` 是 2 页扫描版资产负债表，索引后 8 个 chunk 全部是 `page`；
  `004.pdf` 是 2 页扫描版现金流量表，6 个 chunk 全部是 `page`。两者都没有 table、facts、table_quality。
  OCR 文本质量可用（`货币资金  注释1  324,240,761.28  389,165,...`），列间有空格。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| OCR 触发与页面文本 | `src/knowmcp/parsers/document.py:220-231` | 空文本层/乱码页触发 OCR，结果并入 `text`，置 `used_ocr=True` |
| 原生表提取条件 | `src/knowmcp/parsers/document.py:239` | `text and not used_ocr and not garbled_layer and looks_like_table(text)` |
| 页面 OCR | `src/knowmcp/parsers/document.py:425-433` | `page.get_pixmap(dpi=150)` → PNG → `_ocr_rows` |
| OCR 行处理 | `src/knowmcp/parsers/document.py:153-166` | `image_to_lines` → `filter_lines` → `reconstruct_rows`，仅返回 `list[str]` |
| PDF DPI | `src/knowmcp/config.py:270` | `pdf_dpi: int = 150` |
| 网格恢复 | `src/knowmcp/ocr/grid.py:787` | `parse_grid(lines, image_path=None, scale=1, merge=True)` |
| 网格结构 | `src/knowmcp/ocr/grid.py:39-78` | `TableGrid`（cells/confidence/coverage/strategy/bbox/image_size） |
| 图片表接入 | `src/knowmcp/parsers/image.py:65-85` | `parse_grid` → `metadata["table_grid"]` + `table_bbox` / `image_size` |
| 表格元数据契约 | `src/knowmcp/parsers/table_contract.py:98-125` | `make_table_metadata()`；结构化来源自动写 `table_quality` |
| facts 解析 | `src/knowmcp/vectorstore/facts.py:51` | 只解析 Markdown 表；`parse_markdown_table` 失败则无 facts |
| 质量策略 | `src/knowmcp/table_quality.py` | 图片 `quality_from_grid`；PDF `quality_from_pdf_signals` |

## 数据流

```text
原生 PDF:
  page.get_text("words") → extract_tables(words) → PdfTable
  → TextBlock(kind=table, Markdown) → chunk → facts_from_chunk

扫描 PDF:
  page.get_pixmap(dpi=150) → OCR image_to_lines → filter_lines → reconstruct_rows
  → page text → TextBlock(kind=page) → chunk（无 table、无 facts、无 table_quality）

图片:
  OCR image_to_lines → parse_grid → TableGrid
  → metadata["table_grid"] + table_bbox/image_size；正文仍是 OCR 文本
```

关键差异：图片保留 `table_grid` 元数据但没有 Markdown/facts；扫描 PDF 连 grid 都没有。

## 可复用的现有能力

- `ocr/grid.parse_grid()`：box 聚类可用于 OCR 行；`scale` 参数可把像素坐标换算回页面点。
- `table_quality.quality_from_grid()`：图片网格的质量推导，默认 `review`。
- `parsers/table_contract.make_table_metadata()`：统一表格元数据。
- `vectorstore/facts.facts_from_chunk()`：Markdown 表 → 单元格 facts。
- `server.read_table_source`：只要 metadata 有 `table_raw` / `table_bbox` / `page_size`，复核链自动可用。
- **缺口**：没有 `TableGrid → Markdown` 渲染器；没有扫描页的行几何入口。

## 测试与验证方式

- 单元测试：`tests/test_ocr_grid.py`（`parse_grid`、`ImageParser`、`_FakeOcr` 带 box）、`tests/test_pdf_table_words.py`（原生表）、`tests/test_table_pipeline.py`（表格 → facts/citation）。
- 全量：`.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py`
- lint：`.\.venv\Scripts\python.exe -m ruff check <changed files>`
- 端到端：索引 `002.pdf` / `004.pdf`，当前结果已实测（见上）；期望出现 `kind=table`、`table_quality`、facts。

## 未确认事项 / 风险

- `003.pdf` / `005.pdf` 未逐页确认（005 为横向页面）；样本以 002/004 为准。
- 扫描 OCR 的行框质量未知；`parse_grid` 的 box 策略在低清扫描件上可能不可用。002/004 的 OCR 文本质量尚可，但行框是否稳定未验证。
- `TableGrid` 含 rowspan/colspan，渲染 Markdown 时是重复值还是留空，会影响 `facts_from_chunk` 的行列标签。
- 页面文本与新增表格块会重复；原生 PDF 的 `text_outside` 不能直接复用到扫描页。
- `looks_like_table` 基于文本/金额特征，对 OCR 文本的召回未知。
- 顺带发现（不处理）：`_ocr_rows` 同时服务嵌入图片和扫描页，改动需避免影响现有图片 OCR 行为。
