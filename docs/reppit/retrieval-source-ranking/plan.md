# 真实资料评测与保守近重复去重实施计划

> 执行时使用 `superpowers:executing-plans`；按 RePPIT 一次只完成一个阶段，运行该阶段验证并回写结果后再继续。

**目标：** 扩充并冻结本机 `毕设` 评测集，记录基线；只增加一项保守近重复片段去重，再用相同数据比较检索结果。

**方法：** 从用户上传副本核验问题和证据；对正在使用的 SQLite 库通过备份 API 创建独立一致性快照，以同一快照和真实模型运行基线与改动后评测。保留预先划分的验证题，记录逐题证据、重复占位及延迟。

**技术：** Python 3.12、SQLite、项目 RetrievalService、bge-small-zh-v1.5、pytest。方案见 [proposal.md](proposal.md)。

## 全局约束

- 所有含真实资料的题目、标注、数据库快照与响应只保存在 Git 忽略的 `data/eval/source-ranking-v1/`；代码测试只使用合成数据。不修改原文件、现有 `data/vectors.db`、manifest 或运行中服务配置。
- 不以私人文件名、特定学号或“毕设”“论文正本”等字符串写入生产规则；不改变模型、分块、召回、词法重排、来源加权或单来源上限。
- 保留现有精确去重、引用字段和排序靠前候选；新增近重复只在同一 collection 内比较，跨集合仍保留既有精确去重行为。对文本过短、表格、数字/否定不一致或信息是否相同难以确认的候选保守保留。
- 评测是片段检索：无答案题单独观察，不因返回候选即判失败，不宣称助手拒答已验证。
- 避免将本机文件、路径、原文或完整响应写入 Git 跟踪的文档；面向仓库的结果只写脱敏统计，个人材料只留本机。

## Phase 1：扩充评测集并建立冻结基线

- [x] 本地题集 `data/eval/source-ranking-v1/queries-v4.json`：46 道有依据题（原 10 道及新增 36 道）和 6 道无答案观察题；真实材料只在本地。答辩 PPT、论文和中期报告等证据由文档原文核验。
- [x] 每题包含 ID、问题、事实组、可接受来源及全部证据锚点；`evidence-inventory-v4.json` 标明在快照中是否需要多个片段，其中 1 题需要跨两份资料。锚点匹配是候选证据，不替代人工判断。
- [x] 冻结分组：调试 31、留出 15、观察 6；按事实组而不是题数划分，留出题约 33%。题集 SHA-256 为 `cbcf4222aed168fd675cb057b53238c3e27e83c13d702a4b7a6f406dfae9f9eb`。偏差：人工复核发现第 30 题的章节锚点过宽，v3 又没有必须跨片段的题；因此保留旧稿、补充锚点和跨来源题后重新分组并重跑两侧前的最终基线，详见本地 freeze 记录。
- [x] SQLite backup 创建 `vectors-snapshot.db`，`quick_check=ok`、25 文件/963 块，SHA-256 `8f6ac2c2529876103df286551b35ee2d65961b4def780161307a23a9d96de569`；配置和模型标识保存在 `freeze-v4.json`，工作库从快照再备份，不写原库。
- [x] `scripts/eval_source_ranking.py` 提供多组证据、备选来源、未判定和候选重复标记；`tests/test_source_ranking_eval.py` 使用合成材料验证原文锚点、半段证据和分组边界。相似度只作为人工复核提示，不宣称语义相同。
- [x] 冻结基线：设置 `PYTHONPATH=src`、`HF_HOME=E:\\knowcpu\\models\\hf`、`HF_HUB_OFFLINE=1`，执行 `.\\venv\\Scripts\\python.exe scripts\\eval_source_ranking.py --queries data\\eval\\source-ranking-v1\\queries-v4.json --snapshot data\\eval\\source-ranking-v1\\vectors-snapshot.db --work data\\eval\\source-ranking-v1\\baseline-v4-work.db --out data\\eval\\source-ranking-v1\\baseline-v4.json --collection 毕设 --rounds 3 --verify-live`；退出码 0，前三题快照和服务 ID 顺序一致；`queries 52 rounds 3 records 156`；调试前 1/5 锚点匹配 8/16，验证前 1/5 匹配 6/9，观察 6；12 题出现 13 对待人工复核的相似片段。不能把这些锚点匹配直接等同于语义准确率。
- [x] 验证：`$env:PYTHONPATH='src'; .\\venv-test\\Scripts\\python.exe -m pytest -q tests/test_source_ranking_eval.py` → 退出码 0，`5 passed, 1 warning in 0.05s`；`.\\venv\\Scripts\\python.exe scripts/eval_source_ranking.py --help` → 退出码 0；`PYTHONPATH=src;.` 执行 `.\\cache\\freeze-evidence-inventory.py` → 退出码 0，`inventory 52 multi_chunk 1`；分组校验通过。

## Phase 2：只实施一项保守近重复去重

- [x] `tests/test_pipeline.py` 或新增 `tests/test_near_dedup.py`：先写失败测试，验证：跨格式近相同长文只保留排名靠前候选及其 citation；数字、否定词、短文本、表格、不同 collection 和不同事实要保留；同一文件相邻但各有必要证据的片段要保留；单库与跨库原有精确去重行为不变。
- [x] `src/knowmcp/services/retrieval.py`：对原精确去重之后的候选只增加一项近重复判定，顺序扫描并保留原有排名最高项，不修改原始文本和引用。初始保守规则：仅同一 collection、长度至少 100 字符且最长不超过 2,000 字符、长度比例至少 0.95；比较 Unicode 标准化与空白折叠后的文本，`SequenceMatcher(autojunk=False).ratio() >= 0.98`；数字表达和否定标记必须一致，包含表格分隔符 `|` 的片段不进行近重复合并。原有完全一致文本仍按旧规则处理。
- [x] 安全细化：0.98 相似度仍可能把只差一个实体名称的不同事实合并，因此仅当差异由空白或 Unicode 标点组成时才合并；其他文字差异一律保留。该限制可能降低效果，后续按冻结评测结果判断是否启用，不因收益不足放宽规则。
- [x] `src/knowmcp/config.py`、`src/knowmcp/app.py`、`.env.example`：增加布尔开关 `KNOWMCP_RETRIEVAL__NEAR_DEDUP`，供真实基线与改动对照及回退；默认值待 Phase 3 验证通过后才决定启用，不在运行中服务中更改配置。确保单库、跨库路径使用同一逻辑，关掉时与原行为一致。
- [x] 验证：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q tests/test_near_dedup.py tests/test_pipeline.py tests/test_rerank.py`；`.\.venv-test\Scripts\python.exe -m ruff check src/knowmcp/services/retrieval.py src/knowmcp/config.py src/knowmcp/app.py tests/test_near_dedup.py`。逐项记录实际命令、输出和任何偏差；不通过不进入下一阶段。

## Phase 3：固定快照重跑与交付

Phase 2 执行记录：已完成上述五项。新增合成测试先失败（5 项均因未实现开关），实现后运行 `tests/test_near_dedup.py tests/test_pipeline.py tests/test_rerank.py tests/test_source_ranking_eval.py`，退出码 0，`46 passed, 1 skipped, 1 warning in 8.76s`；阶段相关代码 Ruff 退出码 0，`All checks passed!`。实际规则比草案更保守：只允许空白和中英文句号样式差异，其他文字与标点差异均保留；开关默认关闭。最终全量 lint 将覆盖最后新增的两项断言。

- [x] 以冻结的同一快照、题目和配置运行去重关闭/开启两组；确保每组模型预热、查询顺序、limit 和候选数一致。对每题保存前后排名、可接受证据、来源、重复组以及至少三轮热查询耗时；按调试集、留出集和无答案观察分开报告。
- [x] 人工复核新增或消失的候选：尤其检查数字、版本、否定、表格和跨段证据是否丢失。若留出集有任何原本前 5 可得的已标注直接依据丢失、重要单元测试失败，或任何已标注不同事实被误合并，则默认不启用，记录证据并停止；不得用其他参数或更换模型同时掩盖退步。若通过且重复占位下降或直接证据排名有可核实改善，启用开关默认值；若没有可核实改善则默认关闭并报告。
- [x] `data/eval/source-ranking-v1/report.md`：保存个人材料的详细评测和逐题前后变化；`docs/reppit/retrieval-source-ranking/results.md` 仅记录脱敏汇总、环境、命令与输出、未覆盖范围。明确人工标注规模、未判定项、验证集结果及延迟；不声称泛化准确率。
- [x] 完整回归：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q` 和 `.\.venv-test\Scripts\python.exe -m ruff check src tests scripts`；记录跳过、警告及退出码。再确认用户原始数据库和源资料未被写入，使用 snapshot 标识和文件状态检查，不将用户活动造成的变化误判为测试写入。
- [x] 回写本计划每一项的实际命令、输出与偏差。若结果不满足预期，保留禁用状态和证据，向用户报告，不宣称改进成功。

## 状态与偏差

状态：三阶段已完成；去重对照无可核实收益，依照验收条件开关继续默认关闭。完整结果见 `results.md` 和本机私有报告。原文锚点与相似度均为辅助指标，不能替代完整人工语义判断。
