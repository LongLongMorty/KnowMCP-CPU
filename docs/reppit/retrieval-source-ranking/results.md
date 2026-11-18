# 本地真实资料检索对照结果

## 数据和方法

- 本地私有题集 52 题：46 题有原文证据、6 题为不计分的无答案观察；有依据题按事实组划分为调试 31、留出 15，同一事实的改写和格式副本不跨组。
- 使用 SQLite backup API 的同一快照（25 文件、963 片段）和本地 CPU 模型，各组同顺序、前 5 条、3 轮；原始题目、证据、快照和响应均保存在 Git 忽略目录 `data/eval/source-ranking-v1/`。
- 对一个过宽证据锚点和缺少真正跨来源题的情况，在正式对照前按原文更正并重新冻结；冻结摘要保存在本地 `freeze-v4.json`。
- 原文锚点匹配是保守的自动辅助，不等同于全部人工语义判分。相似标记（阈值 0.85）只用于人工复核，不等于确认为冗余；无答案观察不算召回分数。

## 结果

| 指标 | 关闭 | 启用保守去重 |
| --- | ---: | ---: |
| 调试集：前 1 / 前 5 锚点匹配 | 8 / 16（共 31 题） | 8 / 16 |
| 留出集：前 1 / 前 5 锚点匹配 | 6 / 9（共 15 题） | 6 / 9 |
| 首轮存在疑似相似片段的题数 | 12 | 12 |
| 首轮疑似相似片段对数 | 13 | 13 |
| 三轮结果 ID 顺序改变的记录数 | — | 0 / 156 |
| 进程内三轮热查询中位数 | 2.224 ms | 4.798 ms |
| 进程内三轮热查询 P95 | 16.590 ms | 19.382 ms |

结果不支持声称本次去重改善了检索；开关保持默认关闭。耗时为顺序运行的少量本机进程内热查询，不含 HTTP、模型加载，不足以推断稳定性能差异。人工查看的疑似相似片段中存在跨格式的文本偏移和额外上下文；仅凭相似率不能判断是否可安全删除。

## 实现和限制

- 新增可选开关 `KNOWMCP_RETRIEVAL__NEAR_DEDUP`，默认 false。开启时只考虑同集合长片段，并限制长度比例、相似度、数字、否定及表格条件；除空白和中英文句号样式外的任何文字或标点差异都保留。精确去重的现有行为、排序较高结果与其 citation 保留。
- 规则经过合成边界测试，但不是语义等价证明；用户资料仅为一套语料，不代表其他知识库。若开关保持关闭，运行中服务继续使用既有行为。
- 去重不改变原始向量召回，也不能验证 AI 助手是否在没有依据时拒答；如无候选证据或答案分布在多个片段，仍需另行处理。
- 没有修改源资料或服务数据库；快照操作使用只读连接和 backup API，评测工作库由快照生成。用户或服务在后台产生的独立变化不属于评测写入。

## 验证命令与输出

- 阶段二：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q tests/test_near_dedup.py tests/test_pipeline.py tests/test_rerank.py tests/test_source_ranking_eval.py` → 退出码 0，`46 passed, 1 skipped, 1 warning in 8.76s`。
- 基线：设置 `PYTHONPATH=src`、`HF_HOME=E:\knowcpu\models\hf`、`HF_HUB_OFFLINE=1`，运行 `scripts/eval_source_ranking.py --queries data/eval/source-ranking-v1/queries-v4.json --snapshot data/eval/source-ranking-v1/vectors-snapshot.db --work data/eval/source-ranking-v1/baseline-v4-work.db --out data/eval/source-ranking-v1/baseline-v4.json --collection 毕设 --rounds 3 --verify-live` → 退出码 0，`snapshot/live: first 3 queries match`、`queries 52 rounds 3 records 156`。
- 对照：相同参数使用各自独立 work/out 路径，关闭组不带开关、开启组增加 `--near-dedup`；两组均退出码 0，逐条结果差异 `0 / 156`。关闭组与冻结基线逐条结果差异 `0 / 156`。
- 全量：`$env:PYTHONPATH='src'; $env:HF_HOME='E:\knowcpu\models\hf'; $env:HF_HUB_OFFLINE='1'; .\.venv-test\Scripts\python.exe -m pytest -q` → 退出码 0，`295 passed, 14 skipped, 1 warning in 104.18s`。
- 检查：`.\.venv-test\Scripts\python.exe -m ruff check src tests scripts` → 退出码 0，`All checks passed!`。

详细私有逐题结果见 `data/eval/source-ranking-v1/report.md`；包含来源路径，按原始材料保管。
