# 报告检索 A 阶段

2026-10-16 已实现：持久报告目录、人工选择、人工修正和按范围置信度决定行为。报告模式是独立入口，原有 `search` 保持原行为。没有增加模型或 tokenizer，也不改变 480/166 分块。

## 使用

控制台勾选“报告检索”，从目录选择报告，再输入问题。保留“自动判断报告范围”时，仅在公司、明确财年和报告类型都给出、且唯一匹配完整目录记录时执行检索。结果展示实际报告范围。

已有索引先调用 `refresh_reports(collection)`，或点击控制台“刷新报告目录”。这只读取已入库、哈希未改变的 PDF 前三页并更新目录，不重建向量。文件变化需先增量索引。HTTP 回填遵守配置的允许目录，未配置时限于 data 目录；MCP 回填遵守索引允许目录配置。无法确认封面报告类型时保留已有目录并返回错误，不触发 OCR。

新索引的 PDF 在现有解析过程中提取目录信息，不增加一次 PDF 解析。目录包含稳定 `report_id`、源路径、文件哈希、公司/别名、财年、报告类型、人工填写的期间结束日、来源和置信等级。不会按文件名推断财年，也不会自动补造报告期末日。

MCP 工具：

| 工具 | 用途 |
| --- | --- |
| `list_reports(collection, entity?, fiscal_year?, report_type?)` | 查看目录和候选 ID |
| `update_report(collection, report_id, metadata)` | 修正公司、别名、财年、类型、标题或 `report_period_end` |
| `refresh_reports(collection)` | 对旧索引回填目录，不生成向量 |
| `search_reports(collection, query, report_ids?, limit=5, mode="hybrid", rerank=True)` | 范围决策通过后以精确来源过滤检索 |

REST：`GET /api/reports` 使用相同筛选参数；`GET /api/report-search` 使用 `collection`、`q`、可重复的 `report_id`、`limit`、`mode`、`rerank` 参数。`POST /api/reports/refresh` 接收 `{"collection":"lenovo"}`；`PATCH /api/reports/{report_id}` 接收：

```json
{"collection":"lenovo","metadata":{"entity":"联想集团有限公司","entity_aliases":["联想","Lenovo"],"fiscal_year":"2024/25","report_type":"annual"}}
```

财年支持 `2024/25`、`2024/2025` 或 `2024-2025`，必须连续两年；报告类型为 `annual`、`interim`、`unknown`。字段可设 `null` 清空。修改公司但未提供别名时清除旧别名，避免旧公司继续匹配。人工修正跨重启和相同文件的重新索引保留；同一路径替换为不同内容时清除，要求重新核验。删除来源或集合同时清理目录。

## 置信度决定行为

| 情况 | `scope.action` | 行为 |
| --- | --- | --- |
| 公司、财年、类型明确且唯一，元数据完整 | `search` | 自动按单报告精确过滤 |
| 用户选择有效 ID，且没有明确范围矛盾 | `search` | 人工范围优先；可选多个 ID |
| 仅说“2025 年”、缺条件、多候选或多财年 | `needs_selection` | 返回候选，不调用检索模型 |
| 人工选择与明确范围冲突，或缺少比较所需报告 | `conflict` | 提示重新选择，不检索 |
| 明确范围无匹配 | `no_match` | 不退回其他年份或全库 |
| 没有目录 | `needs_catalog` | 提示索引或回填目录 |

`confidence` 是元数据完整度及选择条件的规则等级，不是经过校准的概率，也不是答案正确率。封面提取仍需人工核验。自然年或具体日期不自动映射为财年，即使补充了期间结束日；用户确认后用 ID 查询。多报告检索返回 `reports_without_results`，有未覆盖来源时不能声称完成比较；当前不保证每个报告的召回配额。

## Lenovo 回归

在原隔离评测索引上回填 5 份报告，无错误、未生成向量。原 60 题用标准来源对应的人工 ID 检索，证据 Hit@1 为 **31/60（0.517）**，R@5 为 **44/60（0.733）**，R@10 为 **51/60（0.850）**，保持原精确来源过滤基线。人工 ID 来自标注文件，这是已知来源场景，不代表自动选报告准确率。

自动策略会对 37 题直接检索、23 题请求选择；37 次自动选定的来源均与标注一致。这是同一小样本的范围检查，不代表跨公司泛化准确率。原有 9 道未召回题仍需后续证据表示/表格结构改进；A 阶段未实现表格解析。

复现（需要此前已建好的隔离索引和本地模型）：

```powershell
.venv\Scripts\python scripts/eval_report_scope.py --out-dir data/eval/lenovo-20261016 --queries scripts/eval_queries_lenovo.json
```

原始结果：`data/eval/lenovo-20261016/report-scope_report.json`。完整后续设计见[报告检索改进设计](report-retrieval-improvement-design.md)。
