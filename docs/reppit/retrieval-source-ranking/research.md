# Research：真实资料评测、来源排序与重复结果

## 结论摘要

- 目标资料是本机 `毕设` 集合：此前测试记录为 25 文件、963 个片段，包含论文正本、开题、中期报告、总结、查重报告和多种文件格式；数据及完整测试响应位于 Git 忽略的 `data/`、`.cache/`，包含真实个人资料。
- 上次 10 道有依据题的一轮人工核对中，8 题前 5 条有直接依据，1 题部分相关，1 题未找到目标数值；另有 1 道无答案观察题。该结果是小样本基线，不是泛化准确率。具体问题与限制见 `data/eval/real-folder-2026-11-07.md`。
- 检索服务先查询候选，再重排，随后仅按片段文本完全相同（去除首尾空白）去重，再按可选的单来源数量限制过滤并截取结果；近似内容、跨格式副本和同一来源的多个不同片段不会因语义相近而去重。
- 默认词法重排只使用候选分数与查询词覆盖率，不使用来源角色；现有单来源数量限制默认关闭。正文、开题、查重报告之间既可能有重复，也可能表达不同阶段的方案。
- 现有脚本能用文件名和证据片段做首个命中排名评测，但它从语料重建独立评测库，按“同一文件 + 任一片段”匹配，不能直接表达多来源等价证据、无答案题、证据组合或结果重复度。

## 关键文件与位置

| 关注点 | 文件 | 现状 |
| --- | --- | --- |
| 单库检索顺序 | `src/knowmcp/services/retrieval.py:108` | 默认候选数为 limit × 候选倍数，重排后调用去重和每来源上限。 |
| 跨库检索 | `src/knowmcp/services/retrieval.py:145` | 各库分别召回后合并，再统一重排、去重和限制。 |
| 结果去重 | `src/knowmcp/services/retrieval.py:183` | 使用 `result.text.strip()` 作为 key，保留排序靠前的完全相同文本。 |
| 来源数量上限 | `src/knowmcp/services/retrieval.py:195`、`src/knowmcp/config.py:153` | 按 source_path 计数；默认 `max_per_source=0`，表示不限制。 |
| 重排算法 | `src/knowmcp/rerank/lexical.py:12`、`src/knowmcp/text.py:29` | 默认线性混合归一化召回分数和词覆盖；中文以单字、英文以词 token 化。 |
| SQLite 召回 | `src/knowmcp/vectorstore/sqlite_store.py:550`、`src/knowmcp/config.py:61` | 本机先前记录的 SQLite 关键词检索关闭，small 模型无 sparse，hybrid 实际为 dense；需在新基线重新核对当前状态。 |
| API 与引用 | `src/knowmcp/webui.py:336`、`src/knowmcp/server.py:70`、`src/knowmcp/models.py` | 返回文本、相似度、重排分数及来源等字段；REST 与 MCP 使用相同 RetrievalService。 |
| 已有评测 | `scripts/eval_retrieval.py:49`、`scripts/eval_retrieval.py:62` | 首个文件名匹配且符合任一片段的排名，计算 Hit@1、R@5、R@10、MRR@10 与均值延迟；执行时构建独立评测库。 |
| 评测数据格式 | `scripts/eval_queries_test.json`、`scripts/eval_queries_408.json` | JSON 数组，包含 query、file 和可选 text；现有内容并非本次真实资料专用。 |
| 现有测试 | `tests/test_pipeline.py:241`、`tests/test_pipeline.py:271`、`tests/test_rerank.py` | 覆盖完全相同文本、跨库去重、单来源上限和基础重排；尚不能据此说明近重复处理效果。 |
| 现有本地实验 | `.cache/real-folder-eval.py`、`.cache/real-folder-eval-results.json` | 使用运行中服务对 11 个问题各请求一次；结果包含私有文件名和原文片段。 |

## 数据流

用户资料经上传进入 `data/corpus/毕设` → 解析、分块和嵌入 → SQLite 向量库保存文本及来源 → REST/MCP 检索调用 `RetrievalService` → 向量召回候选 → 可选重排 → 精确文本去重 → 可选每来源限制 → 返回片段与引用。数据采集和索引、按字节去重属于索引阶段；本次问题主要涉及查询阶段结果，二者需要区分。

已有 `scripts/eval_retrieval.py` 的默认流程为在独立评测目录建立自己的索引并查询，并不是直接读取本次正在服务的 `毕设` 集合；其输入与上次临时脚本的 11 题格式不同。上次结果按人工审阅判断依据，临时脚本的关键词命中只作辅助，并非人工证据核对的替代品。

## 可复用的现有能力

- `SearchResult` 包含来源、文件相对路径、片段编号、文本和 citation；可从结果核对来源及证据。
- `RetrievalService.search` / `search_many` 已集中实现两种查询的排序后去重与限制，配置支持候选倍数、每来源上限、查询模式和重排开关。
- `scripts/eval_retrieval.py` 展示了隔离索引、命中排序、逐题记录和性能统计方法；现有 408 报告记录了预置 OCR 缓存、热查询等条件。
- 本次真实资料和上轮评测有个人信息，不应直接放入 Git 跟踪的公开测试样例；项目 `.gitignore` 忽略 `data/` 和 `.cache/`。

## 测试与验证方式

- 仓库 CI 的检查命令为 `python -m ruff check src tests scripts` 和 `python -m pytest -q`；相关测试为 `tests/test_pipeline.py`、`tests/test_rerank.py`。
- 上次真实资料测试记录了 `/api/search` 请求以及候选文本，命令为 `$env:PYTHONIOENCODING='utf-8'; .\.venv\Scripts\python.exe .cache\real-folder-eval.py`。它会执行实际查询并写本地缓存结果，**本调研阶段未重新执行**。
- 此阶段执行的是只读代码、配置及报告检查，未运行测试、未写业务代码或更改服务/知识库。

## 未确认事项 / 风险

- 先前 11 题来自同一资料集，参考依据和题目存在选题偏差；未知数据规模、覆盖范围和独立检验集如何设定。
- 同一论题的不同文档可能既是近重复，又包含重要修改；仅按文件名、相似文本或来源类型判断不一定准确。是否存在需要多个相邻片段才能支持的答案尚待标注。
- 无答案题不应简单按“有检索结果”为失败：该项目返回候选片段，不生成回答；助手是否正确拒答需另行测试。
- 真实资料包含个人信息，评测输出、临时数据库和示例的存放与分享范围须保持本机隔离；不能覆盖现有 `data/vectors.db` 和用户资料。
- 用户此前的索引恢复工作仍为未提交改动，执行新工作须保留这些修改；现有服务和索引可能在评测时变化，前后对比条件需固定并记录。
