# 本地索引中断与恢复验证计划

> 执行时使用 `superpowers:executing-plans`，每阶段验证后记录结果；方案和范围见 [proposal.md](proposal.md)。

**目标：** 在本地隔离环境实测 SQLite 索引被中断后的状态、重启读取和同步恢复，并报告实际结果。

**方法：** 用 hashing embedding 和临时目录建立可重复的多批索引；在子进程内通过测试侧包装现有方法实现精确中断点，由父进程终止并重新打开数据库。记录中断后和对账后的块、版本、manifest 与检索结果；不修改生产代码。

**技术：** Python、pytest、SQLite、项目现有 App 和 SyncService。

**约束：** 不访问或修改现有业务数据库；不下载模型、不连接外部服务；不通过预设通过结果掩盖问题；本计划不承诺修复或更新期间的原子可见性。只在用户确认后执行。

## Phase 1：建立隔离验证基础

- [x] `tests/test_index_interruption.py`：建立基于 `tmp_path` 的 SQLite 文件库及本地 hashing 配置，禁用 OCR、监听和解析子进程；强制小批次，准备长度足够产生多个块的新旧文档和第二个保持不变的文件。
- [x] 验证无中断基线：登记目录、更新文件、重新打开 App；检查 manifest 的 hash/块数与向量库版本和检索文本一致，并验证第二个文件保留。
- [x] 验证：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q tests/test_index_interruption.py -k baseline`：退出码 0，`1 passed, 1 warning in 0.47s`。使用本地隔离虚拟环境；pytest 插件有弃用警告。

## Phase 2：真实中断与手动恢复

- [x] `tests/test_index_interruption.py`：使用子进程及父子握手，在首个新批次提交后、全部新块提交后、旧块删除后、manifest 更新后分别暂停；父进程确认到达断点后终止子进程，等待退出。对每个断点使用独立临时目录。
- [x] 重新打开 SQLite，记录恢复前各 hash 的块数、manifest 的 hash/块数、检索到的版本；执行 `sync.reconcile()`，再次记录同样的信息并重复对账检查幂等性。覆盖旧新块数量不同和相同的情况，以及包含多个批次的新版本。
- [x] 区分测试装置成功和被测一致性：中断未到达、进程未退出或数据库不可读必须失败；恢复前观察到新旧混合，手动对账后八个场景均满足测试断言。
- [x] 验证：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q -s tests/test_index_interruption.py`：退出码 0，`9 passed, 1 warning in 14.95s`。前两类中断点恢复前能检索新旧版本；八个场景手动对账后为完整新版本，重复对账无更新。

## Phase 3：启动恢复与边界报告

- [x] `tests/test_index_interruption.py`：第一批写入后中断，使用 `sync.start()` 的启动调度路径恢复，有界等待并关闭 App。
- [x] 在结果报告标记首次目录登记前、单文件、整库无向量和 `force=True` 中断未覆盖，并区分现有非中断测试。
- [x] `docs/reppit/index-interruption-recovery/results.md`：记录实验条件、观察、命令和限制。
- [x] 验证：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q -rs tests/test_index_interruption.py tests/test_sync.py tests/test_pipeline.py tests/test_sqlite_store.py`：退出码 0，`73 passed, 1 skipped, 1 warning in 27.61s`；`.\.venv-test\Scripts\python.exe -m ruff check tests/test_index_interruption.py`：退出码 0，`All checks passed!`。首次运行因缺少 qdrant-client 收集失败，安装到隔离环境后重跑。

## 重点核查

- 中断发生在目标写入提交之后，且进程确实退出，不把正常关闭当崩溃。
- 每个场景独立数据目录，重启读取的是持久化数据库而非原内存矩阵。
- 版本数量相等时不能仅依赖来源总块数判断正确性；检查 hash 和块完整性。
- 重复对账后结果稳定，同时不删除未修改的其他文件。
- 明确区分恢复前、手动对账后与实际启动同步后的可见结果。

## 执行记录与偏差

状态：三阶段完成。系统 Python 缺少 pytest，故在项目内 `.venv-test` 复用本机环境并安装测试工具；命令使用该环境及 `PYTHONPATH=src`。恢复前新旧版本混合已记录；未修改生产恢复逻辑。

## Phase 4：补充本地边界实验

用户要求继续，沿用已选方案 A，只增加本地测试和记录，不更改生产逻辑。

- [x] `tests/test_index_interruption.py`：首次目录登记前中断和单文件中断后不自动对账；手动重试恢复。
- [x] `tests/test_index_interruption.py`：同大小、mtime 与块数时，强制更新在删除旧块后中断，普通对账后 manifest 仍是旧版本；再次强制重建可恢复。
- [x] 回归命令退出码 0，`76 passed, 1 skipped, 1 warning in 33.38s`；随后追加手动强制重建断言，定向命令退出码 0，`3 passed, 10 deselected, 1 warning in 5.45s`。ruff 退出码 0，`All checks passed!`；完整命令和边界见 `results.md`。
