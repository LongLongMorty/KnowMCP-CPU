# Plan: 引文质量（quote v2）

> 基于 `proposal.md` 方案 A；限定范围拼接；quote 保留原始换行。

- 选定方案：A（词面 v2）
- 状态：Phase 1-4 完成

## 明确不做（Non-Goals）

- 不为 quote 加载语义模型；不引入新依赖。
- 不做语义蕴含/NLI；引文仍只表示“相关句子”。
- 不改 `citation.quote` / `quote_span` 的结构。
- 不做 query 同义词扩展。
- 不改表格行 span 的现有行为。

## Phase 1：逻辑文本与偏移映射

- [x] 1.1 `src/knowmcp/quotes.py`：新增
  - `_logical_text(text) -> tuple[str, list[int]]`：把硬换行续行拼成逻辑文本，
    返回每个逻辑字符对应的原文下标；
  - 拼接条件（同时满足）：
    - 当前行非空，且不以 `。！？!?.;；:` 结尾；
    - 当前行不是表格行（`|`）、标题（`#`）、列表（`-`/`*`/`>`/`数字.`）；
    - 下一行非空，且不是表格/标题/列表；
    - 下一行首字符是 CJK、小写字母或数字（避免把新句子的大写开头拼进来）；
  - 拼接分隔：两侧都是 CJK 时不加空格，否则加一个空格；该空格映射到换行位置。
- [x] 1.2 `_spans` 改为在逻辑文本上切分；`select_quote` 把选中的 span
  映射回原文区间，`quote = text[orig_start:orig_end]`。
  - 保持不变量 `text[start:end] == quote`；
  - quote 可能包含 `\n`，不折叠。
- [x] 1.3 测试：`tests/test_quotes.py`
  - 硬换行 PDF 例子：`"…应收\n账款余额为 100 元。"`，quote 覆盖整句且切片一致；
  - 表格行不被拼接；标题/列表不被拼接；大写开头的下一行不被拼接；
  - 现有用例保持通过。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_quotes.py -q`

## Phase 2：IDF 权重

- [x] 2.1 `src/knowmcp/quotes.py`：先收集所有 span，统计每个 term 出现的 span 数
  `freq`；`score = Σ len(term) / freq(term)`，表头行仍降权 0.5。
- [x] 2.2 测试：常见词（如“公司”）不压过低频词（如“坏账准备”）；表格标签命中仍可回退。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_quotes.py -q`

## Phase 3：端到端

- [x] 3.1 索引 002.pdf，查询“应收账款 期末余额”，检查：
  - 引文包含完整的“单项计提坏账准备的应收账款…”（跨硬换行）；
  - `text[start:end] == quote`；
  - 表格引文仍是完整行。
- [x] 3.2 检查 `citation.quote_span` 在检索结果中正确（不是逻辑偏移）。
  - 验证：临时脚本输出 + 人工核对，结果写入「最终验证证据」。

## Phase 4：文档与回归

- [x] 4.1 `docs/design.md`：quote 的拼接规则、IDF、换行不变量。
- [x] 4.2 `readme.md`、`CHANGELOG.md`：行为说明。
- [x] 4.3 全量：`.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py`
- [x] 4.4 lint：`.\.venv\Scripts\python.exe -m ruff check <changed files>`

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-26 | Phase 1 | 仅按行拼接硬换行 | 增加 tabular 检测（双空格/多数字/短单元格行）并禁止拼接 | 002 页文本是行=表格行，拼接产生 246 字巨块 |
| 2026-11-26 | Phase 2 | IDF 只按 span 频率 | tabular 文本优先匹配含数字的数据行 | 002 的词分散在表头/数据行两行，表头被选中 |

## 最终验证证据

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-26 | `pytest tests/test_quotes.py -q` | 13 passed | 拼接/表格/IDF/长跨度 |
| 2026-11-26 | 002.pdf 端到端 | page 引文为数据行（42/41 字），table 引文为完整行（51 字），切片一致 | Phase 3 |
| 2026-11-26 | 006.pdf 端到端 | table 引文为完整行；page 文本判定 tabular，不拼接，引文为单行 | Phase 3 |

- 未覆盖项：语义同义词仍未处理；tabular 页文本不拼接，006 页引文仍可能是
  “单项计提坏账准备的应收”这类单元格片段（同一查询的 table 块有完整行）；
  未做大规模引文准确率评测。
- 手工观察：002 的 page 引文是 `应付账款 注释20 ...` / `应收账款 注释3 ...` 数据行；
  table 引文是 `| 应收账款 | ... |` 完整行；`text[start:end] == quote` 全部成立。

## 交接与阻塞信息

- 当前进度：计划完成，待确认。
- 未决问题：无（A、限定拼接、保留换行已确认）。
- 下一步：确认后从 Phase 1 开始。
