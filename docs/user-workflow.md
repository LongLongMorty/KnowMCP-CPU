# 本地 Agent 用户交互

## 选择资料与检索

集合描述用于说明资料范围，不是模型生成的内容摘要。创建时填写 `create_collection(name, description=...)`；已有集合用 `describe_collection(collection, description)` 修改。描述保存在 manifest 数据库，重启保留，删除集合时清理。list_collections / collection_stats 返回 description、content_types 和 sync_sources；同步记录只覆盖已登记目录，不能代表所有文件的实时状态。

Agent 应依据描述选择已有集合；范围明显不确定时再询问用户。search/search_across 返回 effective_mode。默认 small 无 sparse，FTS5 未开启时 hybrid 实际为 dense。控制台禁用不支持的 sparse，并将调试分数折叠展示。

结果显示已有来源位置，提供片段全文展开、复制引用与相邻上下文。引用 PDF 页码或幻灯片序号优先于其 start_line；缺失位置不推测。正文显示始终保留转义。REST `GET /api/context` 与 MCP read_context 共用字符预算和同来源同版本限制；truncated 时只表示已读取内容达到预算，并不保证文档完整。

## 导入状态

上传完成表示文件落盘，不表示建库完成。控制台显示“已上传，正在建立索引”，并通过后台任务区报告解析/索引阶段进度。进度百分比仅属于当前阶段，不给出未经验证的全任务剩余时间。

task_status 的 user_summary 汇总 indexed/skipped/deduped/failed、error_count 和 retry_available；outcome 与 summary.errors 仍是任务结果判断依据。result.failed_files/skipped_files 提供 source_path、code、message、hint、retryable。当前覆盖来源缺失、读取失败、解析失败、无可检索文字以及文件过大；未变化文件按原逻辑计入跳过。未提取文字不写入成功清单，便于启用 OCR 后重试。

未捕获的任务异常通过 recovery.code/hint 提供恢复建议；它不保证已获取所有失败文件，也不会自动改变 OCR、模型或文件大小配置。旧历史任务可能没有新字段。

## 重试失败文件

MCP `retry_failed(task_id)`、REST `POST /api/tasks/{task_id}/retry` 从已结束任务的结构化结果读取失败路径，提交新任务。只重试记录为 retryable 的失败文件，强制重新处理这些文件但保留嵌入缓存、原索引根路径及同集合其他文件，不重传整批。

先根据 hint 修正文件或配置，再重试。新任务仍用 task_status 查询，失败时可继续重试新任务。仅上传失败的浏览器文件尚未入库，需要重新选择文件上传；任务中断或未捕获异常没有 failed_files 时，不提供此按钮，应检查现有内容后增量导入。

REST 重试继承 /api/index 的路径限制：有 allowed_roots 时遵守白名单，否则只允许数据目录；不能通过控制台重试 MCP 导入的任意本地路径。MCP 仍遵守管线的 allowed_roots。任务历史已淘汰时不能重试原 ID。

## REST 管理接口

| 接口 | 用途 |
|---|---|
| POST /api/collections | 创建，可附 description |
| PATCH /api/collections/{name} | 更新 description，最多 2000 字符 |
| GET /api/context?collection=...&chunk_id=... | 读取上下文，支持 before/after/max_chars |
| POST /api/tasks/{task_id}/retry | 提交失败文件重试任务 |

服务新增 MCP 工具后客户端需重连刷新工具列表。首次接入仍需提前准备模型缓存，并区分存储健康与模型加载状态。
