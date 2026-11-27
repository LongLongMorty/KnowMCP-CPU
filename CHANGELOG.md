# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Added
- **Table-aware claim**：`submit_answer` 的 claim 可带 `table: {table_id?, row, col, value?}`；
  服务端用 facts 按 `table_id + row + col` 验证单元格，`ok` 且值匹配才 `supported`，`review`
  为 `partial`，`abstain` 为 `unsupported`，`unknown` 为 `partial`；缺 row/col 的 table citation
  降为 `partial/unverified_cell`。`lookup_facts` 新增 `table_id` 过滤。图片表没有 facts，
  继续走文本/质量策略；不做自动坐标推断或单位换算。
- **submit_answer 可执行反馈与重试策略**：返回 `feedback`（逐 claim/citation 的 reason、
  missing_numbers、unit_mismatches、suggested_quote、suggested_action、severity）和
  `retry`（attempt/max_attempts/retryable/do_not_retry/next_action）。服务端按 client scope +
  collection + question 记 attempt（30 分钟 TTL、最多 3 次），成功提交后清零；不改变 `status`
  语义，也不做 soft-fail。`answer_audits.support` JSON 持久化 feedback/retry，旧记录为空。
- **Evidence ledger 持久化**：读工具返回的 chunk 记入客户端维度账本；scope 由 MCP
  `clientInfo.name/version`（及可选 `_meta.client_id`）的 SHA-256 生成，写入 manifest SQLite
  的 `evidence_ledger` 表，TTL 2 小时、每 scope 500 条。服务重启/重连后同一客户端仍可验证
  `submit_answer` 引用；拿不到 clientInfo 时退回进程内账本。不是严格 per-conversation。
- **Agent 提交前语义自检**：`submit_answer` 协议要求 agent 在提交前用自身模型逐 claim
  对照引用做语义核对；`support.status=ok` 只代表词面/数字/方向检查通过，不代表语义支持。
  离线 LLM judge 校准 36 例得到 supported 13/13、contradiction 20/20、false positive 0，
  但平均 9.13s/claim，故不进入默认运行时；默认继续使用本地词面检查。
- **Claim-level 支持校验**：`submit_answer` 新增可选 `claims=[{text, citations}]`；不传时
  自动拆分答案并对顶层引用检查。本地 `lexical_numeric_v2` 校验数字（Decimal 归一）、
  单位冲突（元/万元/亿元/美元/%/‰ 等）、IDF 词面覆盖、否定线索与方向词冲突，返回
  `support.status`（`supported/partial/unsupported/unchecked`）、逐 claim 证据句和顶层
  `warning`；`status` 纳入支持结果（引用有效且无 `partial/unsupported` claim 才 `ok`）。
  `answer_audits` 新增 `support` JSON 列，旧记录为 `None`。该检查是词面/数字覆盖，
  不是语义蕴含；同义改写、反义和未覆盖的单位换算会保守误报。
- **表格质量回归基线**：新增 `scripts/table_quality_regression.py` 与
  `tests/fixtures/table_quality/expected.json`，对 22 个原生 PDF、`tests.xlsx` 及 6 个
  扫描/图片样本做解析级黄金快照，锁定每张表的质量状态、行列数、表头与整表文本哈希。
  源文件 sha1 变化或结构变化会失败；基线需人工审查 diff 后 `--update`。fast 层随
  `pytest` 默认运行，slow 层（OCR，约 2 分钟）需 `KNOWMCP_TABLE_REGRESSION=1`。
- **表格质量与证据降级**：表格 block 携带 `table_quality`（`ok/review/abstain/unknown`）；图片表从
  `table_grid` 推导，低置信度/疑似合并行标 review，极低置信度标 abstain；`citation.location` 和
  `lookup_facts` 暴露质量与 `review_required`，abstain facts 默认过滤。其他表格来源先标 unknown，
  不伪造质量。
- **表格复核提示进入返回文本**：`search` / `search_across` 命中 `review/abstain` 表格时，在
  `result.text` 前插入 `REVIEW_WARNING`，要求先核对 raw OCR 再引用数字。受控实验（20 个静默
  错位 case）中，仅放 metadata 时 reader 正确 3/20，放入文本后 20/20（McNemar p≈1.9e-6）。
- **facts 默认不返回未核对值**：`lookup_facts` 命中 `review`/`abstain` fact 时，`value` 和
  `value_num` 默认为 `null`、`suppressed=true`，payload 顶部带 `warning`，要求先用
  `search` / `read_context` 核对原文；`include_review=true` 才返回原始值。实测仅加 warning
  时 9/10 仍直接引用错误值，因此改为默认扣留数字。
- **无 grid 图片不再没有质量状态**：图片无法恢复 grid 时，像表格的文本标 `abstain`
  （`no_grid`），非表格图片标 `unknown`（`no_table_detected`）；旧索引无 grid 的图片
  chunk 从 `None` 改为 `unknown`，不再被误读为“无需检查”。
- **PDF 表格行合并修复**：`merge_wrapped` 不再合并两个都含金额的物理行，避免紧凑财报把相邻
  数据行拼成一行。41 张表抽检中，长单元格（>120 字符）表格从约 9 张降到 2 张；077 从
  2 个碎片恢复为 33 行完整表；006/058 等干净表行数不变。
- **答案级归因**：新增 `submit_answer`、`list_answer_audits`、`get_answer_audit`。提交答案时校验
  每个 chunk 存在；可选 `quote` 经 NFKC/空白/大小写归一化后必须出现在 chunk 原文中，
  汇总为 `ok`/`partial`/`invalid` 并写入 manifest SQLite 的 `answer_audits` 表。
  归因依赖 agent 主动提交，且只校验引文存在，不做语义蕴含判断。
- **客户端证据账本**：读工具把返回的 chunk_id 记入 `EvidenceLedger`，`submit_answer` 要求
  引用是账本子集，否则 `not_retrieved`；无 `Context` 的直接调用标 `session_unavailable`。
  初始版本为进程内，现已升级为客户端维度 SQLite（见上方“Evidence ledger 持久化”）。
- **扫描版 PDF 表格重建**：OCR 行框先裁到表格区域（多列金额行为数据起点，向上找表头），
  再按 0.5× 行高聚类，生成矩形 Markdown 表格块（`table_source=pdf_scan`）。质量一律
  `review`，带 `table_bbox`/`page_size`/`table_raw`；facts 与 `read_table_source` 自动可用。
  页面文本暂不扣除表格区域，同一页会同时有页面文本和表格块。
- **引文 v2**：选句前把硬换行续行拼成逻辑文本并保留原文偏移映射，修复 PDF 引文被截断
  （“应收”/“账款”分行）；表格型文本（双空格列、多数字行、短单元格行）不拼接，tabular
  文本优先匹配含数字的数据行；打分改用 span 内 IDF。`quote` 保留原始换行，
  `text[start:end] == quote` 不变。
- **查询相关引文**：`search` / `search_across` 的 `citation` 增加 `quote` 和 `quote_span`，
  返回 chunk 内与 query 词面最匹配的句子或表格行及其字符区间。选择在查询时完成，
  不需要重建索引；CJK 按二元组匹配，Markdown 表头行降权。
- **表格原始证据复核**：PDF 表 chunk 增加 `table_bbox` / `page_size` / `table_raw`（区域内原始
  词流，按阅读顺序，≤6000 字符）；新增 `read_table_source` 工具，同时返回 `parsed` Markdown
  与 `raw` 词流，用于复核 `review`/`abstain` 表格。图片表返回 OCR 文本与
  `table_bbox`/`image_size` 供定位原图。
- **PDF 表格采用保守 `ok` 规则**：修复行合并后重新验证 37 张原生 PDF 表；只有四信号全满、
  表头短（≤24 字符）且唯一、行数≥3、填充率≥0.8、无长单元格（>80 字符）的 7 张干净财报
  恢复 `ok`，其余仍为 `review`（含 `long_cell`/`long_header`/`duplicate_headers`/
  `too_few_rows` 等诊断 reason）。
- **图片表不再授予 `ok`**：65 张图的盲测里，唯一一张 `confidence=1.0` 的 `ok` 表存在两列合并
  （`field_id` 与 `slug`），`empty_data_column` 等廉价信号无法可靠捕获列漂移。图片表现在一律
  `review`，仅空 grid 或 `confidence < 0.3` 为 `abstain`。
- **图片表区域定位**：图片表 chunk 增加 `table_bbox`（原图像素坐标 `[x0,y0,x1,y1]`）和
  `image_size`，随 `citation.location` 暴露给 `search` / `read_context`，客户端可据此裁剪原图；
  控制台“检索详情”显示区域坐标。
- **控制台展示表格质量**：搜索结果与上下文引用行增加 `表格需复核` / `表格不可用` 徽标
  （hover 显示 reasons），并显示 `table_id` 与行列标签，便于人工定位原始证据。
- **非图片表格质量信号**：结构化来源（CSV/TSV/Markdown/HTML/XLSX/XLS/DOCX）标为 `ok`
  （`structured_source`）；原生 PDF 表格按 `header_coverage`/`row_consistency`/`fill_rate`/
  `label_coverage` 判 `ok`/`review`，不再一律 `unknown`。扫描版 PDF 不产表格块；
  旧索引 PDF 表格仍为 `unknown`，重新索引后生效。
- **统一表格契约**：PDF / DOCX / Excel / CSV/TSV / HTML / Markdown 的表格统一为 `kind=table` +
  `table_source` + Markdown 表头；分块器按 `table_rows` 偏移重复表头；facts 增加
  `table_id/table_source/sheet`，`citation.location` 暴露新字段。旧 `pdf_table/table/sheet`
  索引仍可读，新字段需重新索引后生效。
- B0 全量 PDF 表格质量 gate：`scripts/bench_pdf_tables.py`、30 个核心事实的坐标复核及交互核对页。Lenovo 756 页两种策略均完成；默认策略核心业务行映射 19/30，gate 未通过，C 暂缓；见 [实测报告](docs/report-table-b0-2026-10-16.md)。
- 报告检索 A 阶段：持久报告目录、`list_reports` / `update_report` / `refresh_reports` / `search_reports` MCP 工具及 REST，控制台人工选择报告；唯一明确范围才自动检索，歧义与冲突停止检索。Lenovo 60 题回归保持已知来源 R@10=0.850；见 [使用与行为策略](docs/report-retrieval-stage-a.md)。
- 公司报告测试集 `scripts/eval_queries_lenovo.json`（5 份 Lenovo 年报/中期报告，60 问及原文证据页）、独立冷/热建库与检索资源基准 `scripts/bench_corpus.py`、SVG/交互式资源曲线脚本 `scripts/plot_benchmark_resources.py`；首次全量实测见 [Lenovo 报告](docs/lenovo-benchmark-2026-10-16.md)。
- dense sentence-transformers 的 tokenizer 长度检查：复用模型实例，计入归一化、默认文档 prompt 和特殊 token，仅对超限块二次切分，保留原文和元数据。
- `scripts/bench_token_guard.py`：独立评测库全量重建、132 问三轮查询、固定块尾配对及资源测量。2026-10-16 实测与原评测库复核见 [报告](docs/token-guard-benchmark-2026-10-16.md)。
- 知识库持久描述、资料类型及同步记录，MCP describe_collection 与 REST PATCH 编辑。
- 结构化 failed_files/skipped_files、任务 user_summary 与恢复建议；MCP / REST 支持仅重试已记录失败文件。
- 控制台区分上传完成和索引处理中，展示处理摘要、来源位置、全文、引用复制及相邻上下文；REST GET /api/context 共用读取服务。
- search / search_across 返回 effective_mode，控制台按模型能力禁用 sparse。
- 面向本地 Agent 的 `read_context` MCP 工具：读取同文档同版本相邻块，中心块优先分配字符预算；SQLite / Qdrant 均支持。
- 搜索与上下文结果的结构化 `citation`（片段 ID、来源位置与时间）。
- 异步任务 `outcome`、`summary.errors`、耗时和轮询间隔；默认任务历史持久化到 `data/tasks.json`，重启后的未完成任务标记为 `interrupted`。
- 解析子进程逐文件进度、Web 任务刷新与部分失败展示；新增上下文隔离及任务恢复测试。
- `llama-cpp` embedding provider（`LlamaCppEmbeddingProvider`）：直接加载 `.gguf`（Qwen3-Embedding 等），
  支持 `MODEL_PATH`/`N_THREADS`/`N_CTX`/`N_BATCH`；`query_prompt_name=auto` 自动为 Qwen3 套查询指令。
- `scripts/fetch_model.py`（下载可选 Qwen3 GGUF 质量档）、`scripts/seed_demo.py`（索引内置 `sample/`）。
- 分发包打包脚本 `package.ps1`（源码 + 本地 HF 模型缓存 + 示例语料，可选 GGUF、`-Zip`/`-Wheels`）；缓存和依赖齐备时支持离线运行。
- 内置示例语料 `sample/`；`LICENSE`、`CHANGELOG`、CI（ruff + pytest）。
- 模型选型实测（168 条标注）：`bge-base-zh` / `bge-small-zh` / `bge-m3` / `harrier` / `Qwen3-Embedding`（torch 与 GGUF）。
- 真实业务集测试：`scripts/eval_queries_408.json`（`408-main`，132 条标注）+ `scripts/bench_index_folder.py`（内存/CPU 监控）。
  结果：`408-main` 182 文件 / 312MB，Qwen3 建库 23 分钟；**Qwen3 top-1 领先 bge-small 约 10.6 分**（0.917 vs 0.811），但建库慢 30×。
  详见 [`真实业务测试集测试结果.md`](docs/真实业务测试集测试结果.md)。
- 被判定乱码的 PDF **自动整页 OCR 重抽**（`KNOWMCP_OCR__REOCR_LOW_QUALITY`，默认开）；`HealthStatus.retrieval_ready`。早期按字符数与 token 上限比较的分块告警，已由 dense sentence-transformers 的实际 tokenizer 检查替代。

### Changed
- **CSV/TSV 改为 `ContentType.SPREADSHEET`**，由 `SpreadsheetParser` 按表头 + 行流式解析；旧的
  `type=text` 过滤结果会变化，需要重新索引 CSV 文档后生效。
- 默认分块从 1000/166 改为 **480/166 字符**。408-main 的 3499 块全部未超限，132 问 Hit@1 0.826、R@5/R@10 0.992、MRR 0.897（确定性并列排序下的规范值；旧行序记录为 0.833/0.901）；检查额外累计 0.95 秒。曾试用的 480/80 因 R@5 降至 0.962 未采用。升级现有 `.env` 后需重启并强制重建旧索引；普通增量不会重新处理内容未变的文件。
- **SQLite 检索改为确定性并列排序**：`vectorstore/sqlite_store.py` 按内容键（chunk id 哈希）并列、对排名分数量化（6 位小数）以消除矩阵乘法 ~1 ULP 的行序噪声，使 top-k 与插入/行序无关、可复现。
- **项目默认 embedding = `bge-small-zh-v1.5`（sentence-transformers，512 维）**：历史 1000 字符 / OCR 关闭实测，2301 块建库约 45 秒、平均查询 7.7ms；不代表新默认 480/166 的耗时。
  **质量档可选 `Qwen3-Embedding-0.6B` GGUF（llama.cpp）**：真实集 top-1 更高（408 集 0.917 vs 0.811），但建库慢 ~30×。
  （注：早先“GGUF 建库编码快 2.4–3.8×”系重复短文本测值、不可信。）
- 代码默认配置对齐发运默认（`config.EmbeddingSettings` = bge-small），裸跑不再默认尝试 BGE-M3/FlagEmbedding。
- 文档全面更新：readme / MENTOR_DEMO / PERFORMANCE / design 与 `.env.example` 以新默认为准。
- **解析进程数和线程数按硬件自动推算**（`hardware.py`）：`INDEXING__MAX_WORKERS` 默认改为 0（自动），`OCR__NUM_THREADS`、`EMBEDDING__NUM_THREADS`、`EMBEDDING__N_THREADS` 为 0 时也自动推算。
  - 规则：worker = 物理核数 // 2，限制在 1–4，内存 <12GB 时为 1；每个 worker 的 OCR 线程数 = 物理核数 // worker 数；嵌入线程数 = 物理核数。
  - 4 核的 11 代 i5 得到 2 个 worker × 2 个 OCR 线程；24 核机器仍为 4 个 worker。
  - 实际取值见 `health.resources`。显式配置的值不受影响，已有 `.env` 中写了 `MAX_WORKERS=4` 的保持原行为。
- **`qdrant-client` 改为可选依赖**（`pip install 'knowmcp[qdrant]'`，`all`/`dev` 已包含）。默认 sqlite 后端启动时不再导入它，`import knowmcp.app` 不再加载 qdrant_client。设置 `STORE__BACKEND=qdrant` 但未安装时会给出安装提示。

### Fixed
- **`search_across` 接入证据账本**：此前该工具返回的 chunk 未记入 `EvidenceLedger`，
  只通过跨集合检索看到的引用在 `submit_answer` 会得到 `not_retrieved`。现在它接受 MCP
  `Context` 并记录 chunk id，补了“跨集合检索 → 答案审计”的会话测试。
- OCR grid 恢复：020 的单位行不再误删同组的 `Revenue from Government` 行；多行年份表头按单行长度识别。028 新增 `anchor` 策略，用表头列中心 + 第一列时间锚点重建，并对相邻重复课程合并 `rowspan`；010/089 不回归。另修复 `_shaded_grid` 逐组件 `np.where` 的性能长尾：66 张 smoke 累计耗时 5886.7s → 388.7s，grid 结果 0 差异。
- `start.ps1` 现在先设置内置模型缓存（`HF_HOME`、`HF_HUB_OFFLINE`），再运行首次 seed demo。之前顺序相反，没有用户级 HF 缓存的新机器上 seed 可能找不到模型。
- `OCR__NUM_THREADS` 此前不生效：原来只设置 `OMP_NUM_THREADS`，而 RapidOCR 的 ONNX Runtime 不读这个变量，每个解析进程都占满所有核。现在改为把线程数作为 `intra_op_num_threads` 直接传给 RapidOCR。实测同一页识别 3 次：设为 2 时占用约 2.4 核、耗时 7.0 秒；设为 0（占满所有核）时约 22 核、9.1 秒。
- 上下文后端读取期间中心块消失时返回 `not_found`，不再抛出未处理异常。
- 解析进度逐文件上报后，基准脚本不能再以首个解析回调分割耗时；新增 `IndexStats.phase_seconds` 直接测量扫描、解析/分块、嵌入/写入阶段。
- 基准脚本 `--threads` 同时配置 sentence-transformers 的 `NUM_THREADS` 与 llama.cpp 的 `N_THREADS`。
- 文档清理旧默认模型、无认证及无条件加速描述；更新中英文 Agent 协议、上下文读取与任务状态说明。
- llama.cpp 长序列向量失真：强制 `n_batch=n_ubatch=n_ctx`（默认 512 会让 >512 token 的块 cos 掉到 0.34）。
- `.env.example` 中残留的 `DIMENSION=768`/`QUERY_PROMPT` 会覆盖默认（已清理）。
- `package.ps1` 中局部 `$zip` 与 `[switch]$Zip` 变量名冲突（PowerShell 大小写不敏感）。

### Removed
- 放弃的 ONNX 量化实验产物、根目录误入库的示例 PDF、旧实验目录（`data/eval_chunk_opt` 等）。

## [0.1.0] - 2026-10

### Added
- MCP Server（SSE + Streamable HTTP + REST，同端口；Web 控制台）。
- 多源解析（Markdown/文本/代码/PDF/Word/PPT/Excel/HTML/图片 OCR）、分块、增量索引与去重。
- 内嵌 SQLite + numpy 向量库（默认）/ 远程 Qdrant 可选；混合检索 + 词法重排 + 过滤表达式。
- 后台任务队列（`index_path` 异步 + `task_status` + 进度）、响应字符预算、Host/Auth 守卫。
- 知识库自动保持同步（同步源登记 + 启动/定时对账 + 自愈）、Windows/macOS 一键启动脚本。
