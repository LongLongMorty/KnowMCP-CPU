# Research: 索引更新的中断一致性与恢复

## 结论摘要

- 文件索引先按批写入新块，再删除同一来源的旧 hash 块，最后写入 manifest；SQLite 每批独立提交，整个文件更新并非一个事务。
- manifest 和默认向量数据分别存于 `manifest.db`、`vectors.db`。检索使用向量库，增量扫描则使用 manifest 的文件属性和 hash。
- 已登记目录启动同步时先检查每个来源的向量数量，再执行增量扫描；数量不一致会移除 manifest 记录并重建。但该检查按来源总数比较，并不比较版本及每个版本的完整性；整库无向量时有意跳过自动修复。
- 目录在首次索引结束后才登记；单文件和未启用同步的来源不依赖该自动对账流程。任务历史在重启后标记 interrupted，不等于自动恢复执行。
- 上述中断影响是基于代码路径的静态分析，尚未通过进程终止或重启实验验证；不能据此断言所有可能状态的实际行为。

## 关键文件与位置

| 关注点 | 文件 | 现状 |
| --- | --- | --- |
| 更新顺序 | `src/knowmcp/indexing/pipeline.py:925` | 每文件依次写块、删除旧 hash、记录 manifest；`_write_blocks` 亦采用相同顺序。 |
| 批处理 | `src/knowmcp/indexing/pipeline.py:1049` | 按 batch_size 嵌入并 upsert。chunk ID 包含文件 hash 和序号。 |
| SQLite 提交 | `src/knowmcp/vectorstore/sqlite_store.py:414` | 每次 upsert 为独立事务；删除旧块也是独立事务。 |
| 增量跳过 | `src/knowmcp/indexing/pipeline.py:611` | 非强制索引先比较 size/mtime，再比较文件 hash。 |
| 清单与数据库 | `src/knowmcp/indexing/state.py:238`、`src/knowmcp/config.py:376` | manifest 独立记录 hash、块数及文件属性，默认与 vectors.db 分开。 |
| 自动恢复 | `src/knowmcp/indexing/pipeline.py:500`、`src/knowmcp/sync.py:113` | 对已登记目录先按 source 数量检查并清除不匹配的 manifest，再重新扫描。 |
| 来源登记 | `src/knowmcp/sync.py:79` | `index_path` 返回后才登记目录。 |
| 任务历史 | `src/knowmcp/tasks.py:46` | 重启时将未完成任务标记 interrupted。 |
| 可选后端 | `src/knowmcp/vectorstore/qdrant_store.py:141` | Qdrant 有自己的 upsert 和旧块删除实现，不能假定具有 SQLite 事务语义。 |

## 数据流及中断窗口

文件扫描 → 比较 manifest 的 stat/hash → 解析和分块 → 分批嵌入、写入向量库 → 删除该来源旧 hash → 更新 manifest → 完成目录索引后登记同步来源。检索从向量库读数据；下次增量扫描依赖 manifest。

静态代码可见的中断窗口包括：新块写入中途、新块写完与旧块删除之间、旧块删除与 manifest 更新之间，以及首次目录索引完成与来源登记之间。具体哪些状态可被下次对账恢复、是否发生版本混合，以及并发查询能看到什么，需要实验确认。

## 可复用的现有能力

- `IndexingPipeline.heal_missing` 和 `SyncManager.reconcile_source` 已提供已登记目录的对账入口。
- `tests/conftest.py` 使用临时目录、hashing embedding、关闭 OCR 的隔离 fixture。
- `tests/test_sync.py` 覆盖离线修改、缺失向量修复、整库缺失保护、解析失败重试；`tests/test_pipeline.py` 覆盖强制索引等基本流程。
- 默认 SQLite 与可选 Qdrant 的存储接口均提供 upsert 和旧版本删除，但后端行为需要分别核对。

## 测试与验证方式

- 现有 CI 命令：`python -m pytest -q`；静态检查：`python -m ruff check src tests scripts`，见 `.github/workflows/`。
- 相关测试入口：`python -m pytest -q tests/test_pipeline.py tests/test_sync.py tests/test_sqlite_store.py`。
- 本阶段未运行测试；以上为仓库现有命令与可执行的相关测试范围，不构成通过记录。

## 未确认事项 / 风险

- 用户期望的保障范围：默认 SQLite 与已登记目录，还是同时包含 Qdrant、单文件、文本/URL 导入以及首次登记前中断。
- 需区分更新进行中及重启后恢复期间的可见性要求；现有代码没有证明读取只能看到完整单一版本。
- 整库无向量、文件缺失、空文件、同内容去重及强制重建等边界与中断恢复的组合尚未实测。
- 对账只比较来源总块数：不同版本混合但总数恰好相等时，静态看无法仅凭此数量比较识别；是否可由其他路径消除，尚待实验。

## 本地实验补充（2026-11-07）

- `results.md` 记录了真实子进程终止实验：首次目录登记前及单文件索引中断后无自动对账来源，手动重新索引可恢复。
- 强制更新时构造同大小、同 mtime、同块数，在删除旧块后终止：向量为新版本、manifest 为旧版本，普通对账 `healed=0, indexed=0`；显式强制重建后恢复一致。
- 重启后及手动恢复前，部分中断窗口检索可见新旧混合。该实验没有证明更新期间文件级原子可见。
- `IndexState.entries` 当前仅提供来源和块数；`VectorStore.source_counts` 可返回 `None` 表示后端不支持检查。路径索引、文本、URL 存在不同入口，且同步来源只登记目录。
