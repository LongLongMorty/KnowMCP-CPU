# 索引中断恢复修复计划

> 选择 [方案 B](fix-proposal.md)；先按阶段实现和验证，每阶段完成后记录命令、结果和偏差。

**目标：** 对本地 SQLite 路径索引，在进程中断后保留可重试意图，并发现已存在的 manifest 与向量版本不一致；恢复成功后文件和清单一致。

**范围与约定：** 本轮覆盖目录、单文件、强制重建；一次性恢复不把单文件或 `keep_synced=false` 目录注册为持续同步来源。服务启动时即使 `SYNC__ENABLED=false` 或 `SYNC__ON_STARTUP=false`，仍执行先前用户发起但中断的一次性恢复；这不会开启周期同步。恢复只能在源文件可访问且索引成功时完成，否则保留记录和错误。默认 SQLite 为保障范围，Qdrant 原有行为保持兼容，不宣称具备同等恢复能力。`add_text`、`add_url` 及恢复完成前的读取原子性不在本轮承诺范围内。

**历史数据边界：** 版本与数量核对可以检测 manifest 已存在的版本不一致，但过去未留记录、且没有 manifest 的孤儿块不一定能推断源操作；此类状态需报告，不能默认删除或自动认定完成。维持已有“整库向量丢失不静默全量重建”保护；有明确中断意图的恢复单独处理且只能针对该意图范围。

## Phase 1：持久化恢复意图与迁移

- [x] `tests/test_recovery_state.py`（偏差：将新增状态测试单独成文件）、`tests/test_db_schema.py`：验证旧库升级、重复迁移、现有回滚测试、独立记录持久化、完成和失败、集合删除清理。先运行 `$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q tests/test_recovery_state.py`：退出码 1，`2 failed`，分别为表和方法尚不存在。
- [x] `src/knowmcp/db_schema.py`：追加恢复意图表及集合索引迁移。
- [x] `src/knowmcp/indexing/state.py`：增加持久化、列举、失败、完成和集合清理方法；索引写入前接入将在 Phase 2 完成。
- [x] 验证：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q tests/test_recovery_state.py tests/test_db_schema.py tests/test_sync.py`：退出码 0，`23 passed, 1 warning in 2.58s`。` .\.venv-test\Scripts\python.exe -m ruff check src/knowmcp/db_schema.py src/knowmcp/indexing/state.py tests/test_recovery_state.py`：退出码 0，`All checks passed!`。

## Phase 2：目录与单文件中断恢复

- [x] `tests/test_index_interruption.py`：首次目录、一次性目录与单文件覆盖首批、全部新块、删除旧块、manifest 提交后四个真实终止点；已登记目录沿用此前四断点实验；检查重启恢复、来源规则及重复恢复。
- [x] `src/knowmcp/indexing/pipeline.py`、`src/knowmcp/sync.py`：SQLite 路径索引写入意图，恢复时按集合锁复用并强制重建；保存过滤条件和 base。Qdrant 原路径不写意图。
- [x] `src/knowmcp/sync.py`：现有 `start()` 启动一次性恢复，不依赖周期同步；无需修改 App 和 server。结果通过后台任务和状态中的 recoveries 暴露。
- [x] 测试覆盖禁用同步、禁用启动周期同步、一次性目录、缺失源及再次重试、模拟部分失败、恢复二次终止、删除文档/集合。安全权衡：删除某文件时取消覆盖它的整个未完成目录操作，以免恢复时重建已删除文件；目录中其他未完成工作需用户重新发起。
- [x] 验证：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q tests/test_recovery_state.py tests/test_index_interruption.py tests/test_sync.py`：退出码 0，`42 passed, 1 warning in 51.55s`；之后新增部分失败测试，单独运行 `... -m pytest -q tests/test_recovery_state.py`：退出码 0，`5 passed, 1 warning in 0.74s`。后者新增测试尚需在最终全量回归中一起运行。

## Phase 3：SQLite 历史版本不一致核对

- [x] `tests/test_recovery_state.py`、`tests/test_index_interruption.py`：同 stat 同块数不同 hash 的真实中断测试先运行失败，`1 failed, 26 deselected`；加入混合 hash、零块、无 manifest 孤儿覆盖，并复用现有缺块与整库丢失测试。
- [x] `src/knowmcp/vectorstore/base.py`、`src/knowmcp/vectorstore/sqlite_store.py`：来源版本摘要一次聚合查询；不支持的后端返回 None 并维持原先数量检查。
- [x] `src/knowmcp/indexing/state.py`、`src/knowmcp/indexing/pipeline.py`：在集合锁内比较版本及块数，已有可访问源才重置；孤儿记录告警，不自动删除。整库丢失仍不自动全量重嵌。尚未对真实大库测量额外耗时，列为最终限制。
- [x] 验证：同 stat 定向测试退出码 0，`1 passed, 26 deselected, 1 warning in 2.06s`；`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q tests/test_recovery_state.py tests/test_index_interruption.py tests/test_sqlite_store.py tests/test_sync.py`：退出码 0，`64 passed, 1 warning in 52.97s`。

## Phase 4：回归和结果记录

- [x] `tests/test_pipeline.py`、`tests/test_db_schema.py`、`tests/test_tasks.py`：全量测试中运行，失败状态通过新增状态测试覆盖。
- [x] `docs/reppit/index-interruption-recovery/results.md`：记录修复后的测试、限制及原始观察。
- [x] 全量测试退出码 0，`284 passed, 15 skipped, 1 warning in 74.42s`；全量 Ruff 首次因原有 B007 退出码 1，移除脚本未使用的循环序号后重跑退出码 0，`All checks passed!`。

## 进度与偏差

状态：四阶段完成。恢复完成前的混合可见性仍不受保障，新增版本聚合在真实大库上的耗时未测。
