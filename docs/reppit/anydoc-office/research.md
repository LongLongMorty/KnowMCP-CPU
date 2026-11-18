# Research：引入 anydoc（firecrawl-anydoc）做 Office 解析

日期 2026-10-30。只描述现状，未改项目代码。anydoc 装在临时 venv（`%TEMP%/anydoc-venv`），未进项目 `.venv`。

## 结论摘要

1. **最大收益在旧格式 `.doc` / `.ppt`**：本机未装 LibreOffice，这两种格式现在**完全读不了**；anydoc 不依赖 LibreOffice，能直接解析，实测 5 个样本全部成功，每个用时 0.1–0.5 ms。
2. **docx 文字覆盖与现有解析基本一致**：真实 docx 两份的双向字符覆盖率 0.98–0.999。anydoc 不比现有解析多抽出内容。
3. **anydoc 不能直接替换现有 pptx/docx 解析**：
   - pptx：幻灯片边界只体现为标题，无标题幻灯片就丢失边界，产不出现有的 `slide` 元数据。
   - 嵌入图片不做 OCR，只给原始字节；真实 pptx 正文都在图片里，这部分文字两者都没抽到。
4. **顺带发现（待确认）**：开发机 `.venv` 缺 `openpyxl`、`xlrd`，`.xlsx` / `.xls` 目前在这台机器上也读不了。

## 1. anydoc 本身

| 项 | 内容 | 来源 |
|---|---|---|
| 包名 | `firecrawl-anydoc`，import 为 `anydoc`。PyPI 上的 `anydoc` 是 2023 年他人上传的同名包，无关 | PyPI JSON |
| 版本 / 许可证 | 0.2.4（2026-08-27）、MIT；Python ≥3.10；有 `cp310-abi3-win_amd64` wheel | PyPI JSON、LICENSE |
| 格式 | doc/docx/docm、ppt/pps/pot/pptx…、xls/xlsx/xlsm/xlsb、odt/ods/odp、rtf、epub、csv、有文字层的 pdf | python/README.md |
| OCR | 本地不做；扫描页抛 `NeedsOcrError`；`ocr="hosted"` 会把**整份文档**上传 Firecrawl Parse | README 第 137–145 行 |
| API | `to_markdown(path)`、`to_markdown_bytes(data, fmt)`、`to_document(data, fmt)` | `_anydoc.pyi:64-74` |
| 文档模型 | `Document.blocks / notes / assets`；块类型只有 heading、paragraph、list、table、block_quote、code_block、rule、math，**没有页、幻灯片、工作表** | `_anydoc.pyi:83-104` |

## 2. 实测对比

样本在 `%TEMP%/anydoc-samples`，共 12 个：
- anydoc 仓库的测试样本 6 个：`text.doc`、`handmade-blockstyle.doc`、`pres.ppt`、`handmade-sparsenotes.ppt`、`sheet.xls`、`handmade-sheet.xlsb`；
- 项目 `test/` 下的真实 docx 2 个和 pptx 1 个；
- 自己生成的已知结构文件 3 个：docx 含标题、表格和图片；pptx 3 页，每页有备注，第 2 页有图片；xlsx 2 个工作表，其中一个 100 行。

现有解析在关闭 OCR 的情况下运行。脚本为 `%TEMP%/anydoc-work/{probe,ours}.py`。

| 文件 | 现有解析 | anydoc | 文字覆盖（现有⊂anydoc / anydoc⊂现有） |
|---|---|---|---|
| text.doc / blockstyle.doc | 失败：需要 LibreOffice | 成功，1225 / 65 字符，含表格、标题、脚注 | — |
| pres.ppt / sparsenotes.ppt | 失败：需要 LibreOffice | 成功，含备注（引用块） | — |
| sheet.xls | 失败：缺 xlrd | 成功，2 个工作表 → 2 个标题加表格 | — |
| handmade-sheet.xlsb | 识别为二进制，建库时跳过（`pipeline.py:1173-1176`） | 成功，1 个表格 | — |
| synthetic.xlsx | 失败：缺 openpyxl | 成功，工作表名作为 `##` 标题 | — |
| synthetic.docx | 3 块，`heading` / `table` 元数据 | 一致，表格多出一行空表头 | 0.968 / 0.968 |
| 消息队列.docx / 职位.docx | 各 1 块 | 一致 | 0.999 / 0.997，0.992 / 0.984 |
| synthetic.pptx | 3 块，每块带 `slide` 元数据，含备注 | 标题、正文、备注齐全；第 2 页图片只剩文件名 "image.png" | 0.987 / 0.884 |
| 沙哑声音恢复方案.pptx（14 页） | 14 块，只有备注文字 | 每页多出一个短标题（如 "Cover"），备注一致 | 1.0 / 0.576 |

**观察**
- **pptx 边界**：自生成 pptx 的幻灯片标题变成 `##`，边界可以恢复。`pres.ppt` 的标题是普通段落，Markdown 里无法区分幻灯片，`slide` 元数据会丢失。
- **嵌入图片**：
  - docx 图片在 Markdown 里没有任何文字，原始字节在 `document.assets`；
  - 现有解析对 docx/pptx 嵌入图片会做 OCR（`parsers/document.py:280`），anydoc 要接 OCR 需要自己处理 assets。
- **真实 pptx 几乎全是图片**：正文都在图片里，两者都抽不到，靠的是现有的嵌入图 OCR。
- **速度**：anydoc 每份 0.1–25 ms；现有解析 9–326 ms，前两份含 import 预热。这个差距对建库总时间影响很小，建库的大头是 OCR 和嵌入。
- **格式识别**：anydoc 把 `.xls` 和 `.xlsb` 都报成 "xlsx"，但解析结果正常。

## 3. 项目中的接入点

- 解析器注册：`parsers/__init__.py` 按扩展名映射，`unsupported_reason()` 在扫描时把不支持的文件提前排除（`pipeline.py:1173`）。
- 旧格式：`parsers/office_legacy.py:39-97`，`LegacyOfficeParser` 调 LibreOffice 转为 docx/pptx，再交给 `DocumentParser`；找不到 soffice 时抛错，文件记为失败。
- 解析在子进程池里运行（`indexing/parser_pool.py`），原生库崩溃或超时只影响该文件，anydoc 的 Rust 扩展可以放在同样的位置。
- 测试：`tests/test_office_formats.py` 用 openpyxl、xlwt 生成样本，缺依赖时 `importorskip` 跳过；旧格式只测"缺 soffice 时报错"。

## 待确认

1. 开发机 `.venv` 缺 `openpyxl`、`xlrd`（`pip show` 确认）。`pyproject` 的 `docs` extra 和 `requirements-package.txt` 都列了它们，是本机安装不全，不是代码问题。这次不处理，只记下。
2. 是否接受新增一个原生依赖（Rust 扩展，0.x 版本，API 可能变化）。
3. 是否把 `.xlsb`、`.odt`/`.ods`/`.odp`、`.rtf`、`.epub` 也纳入支持，还是只解决 `.doc` / `.ppt`。
4. 没有真实的中文 `.doc` / `.ppt` 样本，anydoc 对中文旧格式的效果未验证（官方样本有 cyrillic、shiftjis 编码的 `.doc`，没有 GBK）。

## 用户决定（2026-10-30）

- **暂不引入 anydoc**，到 Research 为止，不进入 Propose。以后要重启时，这份调研就是起点；其中最值得做的是用它支持 `.doc` / `.ppt`。
- **暂不补装 openpyxl、xlrd**。开发机读不了 `.xlsx` / `.xls` 的情况保持现状。
- 临时 venv、样本和脚本已删除；要复现，按第 2 节的样本清单重新准备。
