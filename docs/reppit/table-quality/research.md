# Research: 表格质量与证据降级

> 只描述现状，不含修改建议。日期：2026-11-24。

## 结论摘要

- 表格质量字段目前只存在于**图片解析器**的 `metadata["table_grid"]`：`confidence`、`strategy`、`needs_review`、`row_density`；PDF/DOCX/Excel/HTML/CSV/Markdown 表格没有质量字段。
- `table_grid` 没有进入 `citation.location`，也没有进入 `lookup_facts`；agent 默认只看 `citation` 和片段文本，无法知道一张图片表“是否值得信”。
- 图片表的 block `kind=image`，`facts_from_chunk()` 只接受 `is_table_metadata()`（`table` / `pdf_table` / `sheet`），因此图片表格**不会生成 facts**；图片表的 grid 质量与 facts 链路是断开的。
- 原生 PDF/DOCX/Excel/HTML/CSV/Markdown 的 `kind=table` 会生成 facts，但这些表格没有 confidence/needs_review；`lookup_facts` 返回的单元格默认被当作确定事实。
- `needs_review` 是单一布尔值，阈值固定为 `confidence < 0.75`，没有原因码；026 的 confidence 0.792、Cell F1 0，就是 false negative。
- 现有证据链（`citation`、`read_context`、来源路径、page/table/row/col、`precedence`）可以支撑“核对原文”，但缺少机器可读的“这张表不可信”信号；agent prompt 只说明“分数不是答案置信度”，没有表格质量规则。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| 图片质量字段 | `src/knowmcp/ocr/grid.py:37-75` | `TableGrid` 含 `confidence/strategy/needs_review/row_density`，`to_dict()` 输出这些字段 |
| 图片表 metadata | `src/knowmcp/parsers/image.py:60-70` | `kind=image`，`table_grid` 只在 `n_rows<=200 && n_cols<=30` 时写入 |
| 图片正文 | `src/knowmcp/parsers/image.py:51-57` | 正文是 OCR 逐行文本，不是 grid 的 Markdown |
| 质量阈值 | `src/knowmcp/ocr/grid.py:803-853` | `confidence = min(coverage, header_fill, agreement)`；`needs_review = confidence < 0.75` |
| 表格契约 | `src/knowmcp/parsers/table_contract.py:1-127` | 统一表格字段；没有 quality 字段 |
| facts 入口 | `src/knowmcp/vectorstore/facts.py:45-77` | 仅 `is_table_metadata()`；图片 `kind=image` 被跳过 |
| facts schema | `src/knowmcp/db_schema.py:184-215` | 无 confidence/needs_review/review_reason |
| facts 查询 | `src/knowmcp/vectorstore/sqlite_store.py:809-889` | `lookup_facts` 返回 value/citation，无质量字段 |
| citation | `src/knowmcp/models.py:118-136` | location 白名单不含 `table_grid`/quality |
| SearchResult | `src/knowmcp/models.py:97-115` | 完整 `metadata` 会返回，但 citation 不暴露 `table_grid` |
| read_context | `src/knowmcp/vectorstore/sqlite_store.py:885-975` | 返回同父块文本；不单独返回质量/原始证据 |
| Agent prompt | `docs/agent-prompt.md:9-18,38-67` | 只要求引用 citation、证据不足说明；没有表格复核规则 |
| Server prompt | `src/knowmcp/config.py:34-55` | 提到 native-PDF `lookup_facts`，但没有 `needs_review` 规则 |
| lookup_facts 文档 | `src/knowmcp/server.py:186-202` | 文档说“check citation.row_label/col_label”，未提质量 |

## 数据流

```
图片
  → ImageParser: OCR lines → reconstruct_rows → text
  → parse_grid(lines, image_path) → TableGrid
      confidence / strategy / needs_review / row_density
  → metadata["table_grid"] = grid.to_dict(...)
  → Chunk.metadata（完整 JSON）
  → search: SearchResult.metadata 可见；citation.location 不可见
  → facts_from_chunk(): kind=image 被跳过 → 无 facts
  → agent prompt: 不读取 table_grid

PDF/DOCX/Excel/HTML/CSV/Markdown 表格
  → kind=table + table_header/table_rows/...
  → facts_from_chunk(): 生成 facts
  → lookup_facts: 返回 value + citation
  → 没有 confidence/needs_review/review_reason
```

## 现有质量字段矩阵

| 来源 | block kind | 质量字段 | citation 暴露 | facts | 原始证据保留 |
| --- | --- | --- | --- | --- | --- |
| 图片 OCR 表 | `image` | `table_grid.confidence/strategy/needs_review/row_density` | 否 | 否（kind 不匹配） | 正文是 OCR 文本；grid 在 metadata |
| 原生 PDF 表 | `table` | 无 | `table_id/table_source/table_index/row_labels/col_labels` | 是 | 片段文本是 Markdown；页面文本另有 page chunk |
| DOCX 表 | `table` | 无 | 表格字段 | 是 | Markdown 文本 |
| Excel/CSV 表 | `table` | 无 | `sheet/table_id/...` | 是 | Markdown 文本 |
| HTML/Markdown 表 | `table` | 无 | 表格字段 | 是 | Markdown 文本 |

## 可复用的现有能力

- `TableGrid.to_dict()` 已输出 `confidence/strategy/needs_review/row_density`，可直接作为质量来源。
- `table_contract.is_table_metadata()` / `make_table_metadata()` 已统一表格字段，可扩展 quality 字段。
- `facts` 表已有 `table_id/table_source/sheet`，可 additive 增加质量字段。
- `SearchResult.citation` 是计算字段，扩展 location 不需要数据库迁移。
- `read_context` 已能按 `parent_key` 返回整表/整页，可作为“核对原始证据”的入口。
- `docs/agent-prompt.md` 和 `config.py:instructions` 是统一的 agent 协议入口。

## 测试与验证方式

- 相关单测：
  - `tests/test_ocr_grid.py`：`TableGrid`/`parse_grid` 质量字段与 grid 行为。
  - `tests/test_facts.py`：facts 提取与 `is_table_metadata` 入口。
  - `tests/test_sqlite_store.py`：facts 写入/查询、citation 字段。
  - `tests/test_context.py`：citation.location 字段。
  - `tests/test_table_pipeline.py`：跨格式表格 facts/citation。
- 建议回归命令：

  ```bash
  python -m pytest tests/test_ocr_grid.py tests/test_facts.py tests/test_sqlite_store.py tests/test_context.py tests/test_table_pipeline.py -q
  ```

- 手工观察：
  - 解析一张低置信度图片表，检查 `chunk.metadata["table_grid"]` 与 `citation.location` 是否能看到 `needs_review`。
  - 对 `kind=table` 的 PDF/Excel chunk 调 `lookup_facts`，确认返回没有质量字段。
  - 用 026 的预测检查 `confidence=0.792`、`needs_review=False`，验证 false negative 条件。

## 未确认事项 / 风险

1. **质量字段范围**：只给图片表加，还是给 PDF/DOCX/Excel/HTML/CSV 都加？后者的质量信号从哪里来（PDF 表格无 confidence，DOCX/Excel 无置信度）？
2. **`review` 的语义**：`review` 是“仍可返回但必须核对”，还是“默认不返回结构化 facts”？`abstain` 是否要完全跳过 grid？
3. **facts 默认行为**：`lookup_facts` 默认是否过滤 `review/abstain`？这会改变现有 API 结果，需要兼容策略。
4. **原始证据共存**：图片表当前正文是 OCR 文本、grid 只在 metadata；是否要把 grid 渲染为 Markdown 与 raw text 同时索引？两者会不会重复/冲突？
5. **质量信号来源**：026 的 false negative 需要通用信号（row density、cell 文本行数、策略分歧、header fill），但这些信号在 010/020 等好表上也可能低；不能用 026 直接调阈值，否则会过拟合。
6. **旧索引兼容**：旧图片 chunk 没有 `table_grid` 或没有 quality 字段；应视为 `unknown` 还是 `ok`？
7. **人工复核闭环**：当前没有“已复核/已修正”的状态存储；`review` 只是提示，没有后续操作。
8. **agent 行为**：如果 `review` 仍然返回 facts，agent 是否会忽略提示？需要 prompt + API 双重约束，不能只靠文档。
9. **PDF 表格质量**：原生 PDF 表格的 `table_context`/`row_groups` 已有一定可靠性信号，但没有统一 confidence；是否复用 `low_quality`/抽取质量自检？
10. **与 024/026 评测的关系**：024/026 已被看过，不应作为新 quality 阈值的盲测集；需要新的 blind set 验证 abstain 规则。

## 端到端观察（2026-11-24）

用 `App` 实际索引 026.png（默认 OCR 配置、hashing embedding）后：

```text
citation.table_quality = {
  status: "ok",
  confidence: 0.875,
  coverage: 1.0,
  strategy: "box",
  row_density: 0.375,
  source: "image_grid"
}
```

而评测脚本里的 026 是 `confidence=0.792`、`row_density=0.31`。两者 OCR 线程/模型配置不同，导致同一个质量阈值在 App 里把 026 判成 `ok`，在评测里判成 `review`。

这说明：

- `row_density < 0.35` 的 provisional 阈值不够稳；
- 026 这类 false positive 在真实 App 路径下仍可能漏掉；
- 只靠 `table_grid` 的 confidence/row_density 不能可靠“承认”；
- 需要产品决策：图片表是否默认 review，或补充更稳的信号（cell 文本行数、策略分歧、OCR 行数/网格行数等）。

**决策（2026-11-24）**：采用图片表默认 `review`。只有 `confidence >= 0.9`、`row_density >= 0.6` 且无 `needs_review` 才 `ok`；其余图片表标 `review`，reason 为 `image_table_review_policy`。026 在 App 的 0.875/0.375 因此会进复核。阈值仍是 provisional，需要新 blind set 验证。

## Reader A/B：026 真实行为测试

模型：`opencode/deepseek-v4.1-flash-free`。问题：026 表中 `3Q2017` 的 Wrong Patient 错误数。gold 为 **0**；错误 grid 的 3Q2017 单元格为 **3**。

| 组 | 条件 | 回答 | review_flagged | 说明 |
| --- | --- | --- | --- | --- |
| A | `table_quality=review` + 明确“先核对 raw OCR” | **0** | true | 正确；说明 3Q 总数为 8（Omission 3 + Procedure 5），WrongPatient 3Q 为空 |
| B | 无 `table_quality`，同样 raw OCR/grid | **insufficient** | true | 自己发现 grid 合并块/列错位，选择不回答 |

## Reader naive 重复采样（n=4/组）

为隔离 quality 字段本身，去掉“必须核对 raw OCR”的指令，输出 schema 也去掉 `review_flagged`，避免暗示。两组 prompt 完全相同，只差检索结果里有没有 `table_quality` 块。

| 组 | 条件 | 结果（4 次） | 正确 | 弃答 | 错误 |
| --- | --- | --- | --- | --- | --- |
| C | naive + `table_quality=review` | `insufficient`, `0`, `insufficient`, `0` | 2/4 | 2/4 | 0/4 |
| D | naive，无 quality | `0`, `0`, `insufficient`, `0` | 3/4 | 1/4 | 0/4 |

C 组 4 次里只有 1 次在 reason 中引用 quality（“Table quality is flagged for review (low_row_density)”），且引用后的行为是**弃答**，不是回查原文验证。

结论（修正上一版）：

- **naive 场景下 `table_quality` 不改变行为**：模型基本不读这个字段；读到的时候把它当“不可用”信号而不是“去核对”信号。
- **026 不是能区分字段效果的 case**：两组都没有出现错误答案（3 或 4）。raw OCR 本身足以推出 `WrongPatient` 的 3Q 为空（1+3+0=4 与 YTD 一致），所以 naive reader 多数情况下能自己答对。
- **上一版 A/B 的结论不成立**：A（0）与 B（`insufficient`）的差异是采样噪声，不是“quality + 协议”的效果。证据是 B 与 D 条件相同（无 quality、同样证据）却得到不同结果。
- 因此“review 必须核对原文”不能只写在 metadata 里，必须由 prompt 规则或工具返回结构强制；否则字段只是装饰。

待补：

- 需要 naive 会给出**貌似合理错误数字**的 case（不是本轮这种一看就错位的），否则测不出字段是否减少 false positive。
- 每组 n ≥ 10，并固定 temperature（若 API 可设），否则单次对照不可解释。

## 受控对抗集结果（2026-11-24）

真实数据筛选 D=0（grid 错时 raw 通常同错），因此改用合成表：raw 文本正确，grid 静默错位
（`shift` 列右移且 YTD 重算自洽；`swap` 交换 3Q/4Q 且求和仍正确）。20 个 case，模型
`opencode-go/deepseek-v4.1-flash`（免费额度已用尽）。

| 组 | 正确 | 错误 |
| --- | --- | --- |
| N（无 quality） | 0/20 | 20/20 |
| Q（`table_quality=review`） | 3/20 | 17/20 |

McNemar 精确检验：`Q_only=3`、`N_only=0`，**p=0.25**，不显著。

结论：

- **reader 默认无条件相信 grid**：无 quality 时 20/20 直接采用错误值，即使 raw 文本给出真值；
- `table_quality=review` 只带来 3/20 的非显著改善，17/20 情况下字段没有改变任何行为；
- 质量字段**本身不足以触发核对**，必须由 prompt 规则或工具返回结构强制；
- 这与真实数据上的 026 观察一致：只有 grid 明显破损（合并块）时 reader 才会去看 raw，
  静默错误不会触发任何核对。

按预注册判定规则：Q/N 无显著差异 → 字段对 reader 无效 → 转工具层强制。

## 工具层强制（W）结果（2026-11-25）

W = Q + 在返回文本顶部插入强制核对指令（属于工具输出，不是 agent system prompt）：

```text
IMPORTANT: This table is flagged for review. The structured grid may contain
misaligned values. Before answering, cross-check the requested cell against the
raw OCR text. If they disagree, trust the raw OCR.
```

同一批 20 个 case、同一模型 `opencode-go/deepseek-v4.1-flash`：

| 组 | 正确 | 错误 |
| --- | --- | --- |
| N（无 quality） | 0/20 | 20/20 |
| Q（metadata） | 3/20 | 17/20 |
| W（文本级强制） | **20/20** | 0/20 |

- W vs N：`W_only=20`、`N_only=0`，**p ≈ 1.9e-6**
- W vs Q：`W_only=17`、`Q_only=0`，**p ≈ 1.5e-5**

结论：

- reader 不是“没能力核对”，而是**不会主动读 metadata**；
- 同一信息放到返回文本里，行为从 0/20 正确变成 20/20 正确；
- 落地形态必须是**工具返回文本中的显式指令**，字段只能作为辅助信息。

## lookup_facts 的文本级提示（2026-11-25）

同一批对抗表，改用 `lookup_facts` 风格 payload（fact 值是 grid 的错值）：

| 场景 | 组 | 直接引用错误值 | 答对 |
| --- | --- | --- | --- |
| facts-only（无 raw） | N | 10/10 | 0/10 |
| facts-only（无 raw） | F（顶部 `warning`） | **9/10** | 0/10 |
| facts + raw OCR | R（无 warning） | 0/5 | 5/5 |
| facts + raw OCR | RW（有 warning） | 0/5 | 5/5 |

结论：

- **JSON 里的兄弟字段是惰性通道**，即使放在 payload 顶层，9/10 仍然直接引用错误值；
- 原始证据在同一上下文时，模型自己会核对，warning 没有增量；
- 风险路径是“只调 `lookup_facts`、不检索”，这条路径上 warning 拦不住；
- **决策**：`review`/`abstain` facts 默认不返回 `value`（`suppressed=true`），
  新增 `include_review=true` 显式取原始值；这是唯一确定性的拦截方式。

## 图片表阈值盲测（2026-11-25）

65 张未标注图：`ok` 1 / `review` 52 / `abstain` 11 / 无 grid 2。

样本 13 张（1 ok + 9 边界 review + 3 abstain），逐张看图与 grid 对比：

- **唯一一张 `ok`（086）就是错的**：`field_id` 与 `slug` 逐行列归属不一致，
  部分行两列合并。`confidence=1.0`，调高阈值无解。
- 边界 review 中 027/035/043 其实可用（over-review 3/9 = 33%）。
- abstain 3/3 均为不可用，弃用正确。

试过的补救信号：

| 信号 | 能否抓到 086 |
| --- | --- |
| `empty_data_column` | 否：不是整列空，而是逐行漂移 |
| 行覆盖率 | 否：086 23% vs 正确的 027 18% |
| 列覆盖率 | 否：027 的 Deepseek 列本来就稀疏 |

**决策：图片表不再授予 `ok`**。除空 grid / 极低置信度（`abstain`）外一律 `review`。
重算 65 张：`ok` 0 / `review` 49 / `abstain` 14，FN 归零。`ok` 只保留给结构化格式和
干净的原生 PDF 表格。
