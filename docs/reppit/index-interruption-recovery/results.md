# 本地索引中断与恢复验证结果

## 环境和方法

- Windows，本机 Python 3.11.15；临时目录、SQLite 文件库、hashing embedding、2 块一批；不读取或写入现有业务数据。
- 先登记两个文件的目录，更新其中一个文件；子进程通过测试侧包装在指定位置发出就绪信号并暂停，父进程终止它并等待退出。重新打开 App 后检查 SQLite、manifest 和检索；手动对账两次。
- 使用旧版 10 块，新版分别为 10 或 14 块；下表每个断点均测试两个版本长度。实验通过显式修改 mtime 确保扫描识别文件变化。

## 观察

| 终止位置 | 重新打开后、对账前 | 手动对账后 |
| --- | --- | --- |
| 第一批新块提交后 | 旧 10 块与新 2 块共存；检索能看到两个版本 | 重新索引为完整新版本，manifest 与之匹配 |
| 全部新块提交、删除旧块前 | 旧 10 块与新 10 或 14 块共存；检索能看到两个版本 | 重新索引为完整新版本，manifest 与之匹配 |
| 删除旧块后、更新 manifest 前 | 新版本完整，manifest 仍是旧 hash；同块数场景数量检查未触发修复，但文件变化扫描触发重新索引 | 完整新版本，manifest 匹配 |
| 更新 manifest 后 | 新版本完整，manifest 匹配 | 不需要重新索引 |

8 个场景的第二次手动对账未再索引；另一文件保留。测试检查了新版本 hash、预期块数和连续块序号。另测第一批提交后终止，使用 `sync.start()` 调度启动同步，等待实际完成后观察到完整新版本及匹配的 manifest。

**结论边界：** 中断后到同步完成前，前两个窗口确实能检索到新旧混合内容；不能称为文件级原子可见。已测场景均能在文件 mtime 改变、来源已登记且源文件可用的条件下恢复，不能据此推断所有崩溃或文件变化场景都能恢复。

## 命令与输出

- `$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q tests/test_index_interruption.py -k baseline`：退出码 0；`1 passed, 1 warning in 0.47s`。
- `$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q -s tests/test_index_interruption.py`：退出码 0；当时的 8 个中断场景及基线为 `9 passed, 1 warning in 14.95s`，输出各场景恢复前后 hash、块数和对账状态。
- `$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q -rs tests/test_index_interruption.py tests/test_sync.py tests/test_pipeline.py tests/test_sqlite_store.py`：退出码 0；`73 passed, 1 skipped, 1 warning in 27.61s`。跳过 `tests/test_pipeline.py:385`，因为未安装可选 `bs4`。
- `.\.venv-test\Scripts\python.exe -m ruff check tests/test_index_interruption.py`：退出码 0；`All checks passed!`。
- 首次相关回归运行因缺少 `qdrant_client` 在收集阶段报 2 个错误；在项目内隔离虚拟环境安装项目开发依赖后重跑得到以上结果。pytest 插件另有弃用警告。

## 未覆盖

- 源文件缺失、整库无向量后的中断恢复，以及查询与写入真正并发的行为。强制重建只覆盖下述一个中断位置及相同文件属性场景。
- 现有 `test_whole_collection_loss_is_not_silently_reembedded` 覆盖非中断情况下的整库缺失保护；`test_force_reindexes` 覆盖正常强制索引，不等同于相应中断测试。
- Qdrant、真实模型、断电或文件系统损坏、生产数据和所有运行平台。实验终止的是工作子进程，不模拟整机断电。

## 补充边界实验

- **首次目录索引在登记之前中断**：第一批写入 2 块后终止；重启后目录没有登记，普通对账处理 0 个来源，2 块仍在、manifest 缺失。手动重新索引目录后有完整 14 块且 manifest 匹配。
- **单文件索引中断**：同样保留 2 个块且不自动登记或对账；手动重新索引单文件后有完整 14 块且 manifest 匹配。
- **同大小、同 mtime 的强制索引中断**：先登记旧文件，再写入同字节长度的新内容并恢复原 mtime；强制索引在新块全部写完并删除旧块后终止。此时向量库为新 hash 的 10 块，manifest 仍为旧 hash 的 10 块。重启并普通对账后 `healed=0, indexed=0`，不一致保留；显式 `force=True` 重建后 manifest 与新版本一致。触发条件是刻意构造的窄场景，不能据此推断正常 mtime 变化的更新也会如此。

实验解释：恢复检查按来源块总数比较；在这个场景中数量相同，且增量扫描的 size/mtime 快速路径跳过了文件，因此未刷新 manifest。测试将这一现状作为观察断言，测试通过不表示现象符合一致性目标。

- `$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q -s tests/test_index_interruption.py -k 'unregistered_source or same_stat'`：退出码 0，`3 passed, 10 deselected, 1 warning in 5.45s`；已包含手动强制重建断言。
- `$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q -rs tests/test_index_interruption.py tests/test_sync.py tests/test_pipeline.py tests/test_sqlite_store.py`：退出码 0，`76 passed, 1 skipped, 1 warning in 33.38s`；该次运行在追加上述手动强制重建断言之前，新增断言随后通过了上面的定向测试。跳过原因仍为缺少可选 `bs4`。
- `.\.venv-test\Scripts\python.exe -m ruff check tests/test_index_interruption.py`：退出码 0，`All checks passed!`。

## 方案 B 修复后的验证

- SQLite 路径索引在写入前持久化恢复意图，启动时提交一次性恢复任务；即使关闭周期同步也执行此前中断的用户操作。一次性来源不会被加入周期同步。真实终止实验覆盖首次目录、一次性目录与单文件的四个写入断点，另覆盖恢复过程中再次终止和缺失文件后重试。
- 已登记来源的 SQLite 对账按来源和文件 hash 聚合块数；同大小、同 mtime、同块数但 manifest 和向量版本不同的真实中断实验现已恢复。零块条目、多个 hash 混合和孤儿向量有单独检查；孤儿只告警，不自动删除。整库无向量仍保留不静默全量重建的既有保护。
- 删除文件会取消覆盖该文件的待恢复目录操作，防止意外重新导入；这意味着该目录操作中其他未完成的文件需要重新发起。失败或源文件缺失时记录保留，结果可通过同步状态的 `recoveries` 查看。
- 恢复开始到完成期间仍可能检索到新旧混合内容；本轮不提供原子可见性。历史孤儿、Qdrant、文本/URL 导入不提供同等自动恢复保证。实际大库的新增版本聚合耗时尚未实测。
- 阶段三：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q tests/test_recovery_state.py tests/test_index_interruption.py tests/test_sqlite_store.py tests/test_sync.py`：退出码 0，`64 passed, 1 warning in 52.97s`。
- 全量：`$env:PYTHONPATH='src'; .\.venv-test\Scripts\python.exe -m pytest -q`：退出码 0，`284 passed, 15 skipped, 1 warning in 74.42s`。跳过项为本环境中不可用的可选依赖或平台条件，未逐一核实原因。
- 全量 lint：`.\.venv-test\Scripts\python.exe -m ruff check src tests scripts` 首次退出码 1，`scripts/eval_rerank_comparison.py:100` 存在原有 B007 未使用循环变量；为完成验证移除该无用序号后重跑，退出码 0，`All checks passed!`。
