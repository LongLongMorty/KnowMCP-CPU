# 检索层试验：FTS5 关键词 hybrid + 命中页邻页扩展

## 结论

两项都已实现并在 `dev_tune` 上验证，但**没有赢过现有 reader-v3 + E3 + E4**，暂不采纳为默认配置。

- 关键词 hybrid 把严格证据覆盖从 **45/58（77.6%）** 提到 **49/58（84.5%）**，但 Reader 最终选项指标反而下降。
- 命中页 ±1 预扩展在关键词基础上**没有带来额外答案增益**；E4 已经在 insufficient 后做邻页扩展，预扩展基本冗余。
- 默认配置保持不变；实验开关保留在 `.cache/reader-evidence.py`。

## 实现

`.cache/reader-evidence.py` 新增：

- `--keyword-hybrid`：`SqliteVectorStore(keyword_search=True)`，启用 FTS5 + dense 的 RRF。
- `--neighbor-pages N`：对每个选项 top N 个命中页，从同文档拉取 page±N 的 chunks。
- `--neighbor-top N`：控制扩展锚点数，默认 2。
- 邻页证据分数压到原始最低分以下，避免挤掉原始 top-k。
- 输出带 `neighbor` 标记与 `neighbors_added` 元数据。

未修改 `src/`、`.env`、生产集合或原索引。

## dev_tune 结果

| 配置 | 选项 acc | 选项 macro-F1 | 答案 exact | 答案 micro-F1 |
| --- | ---: | ---: | ---: | ---: |
| reader-v3 baseline（原） | 80.4% | 86.1% | 9/14 | 92.1% |
| **reader-v3 + E3+E4（原，当前默认）** | **89.3%** | **90.8%** | **11/14** | **95.4%** |
| keyword baseline | 82.1% | 88.1% | 10/14 | 93.8% |
| keyword + E3 | 87.5% | 90.4% | 11/14 | 95.4% |
| keyword + neighbor baseline | 82.1% | 87.1% | 11/14 | 95.4% |
| keyword + neighbor + E3/E4 | 87.5% | 90.4% | 11/14 | 95.4% |

严格证据覆盖（dev_tune 17 题，58 个有标签证据的选项）：

| 证据 | 覆盖 | 全选项覆盖 |
| --- | ---: | ---: |
| 原 dense | 45/58（77.6%） | 9/17 |
| keyword | 49/58（84.5%） | 12/17 |
| keyword + neighbor | 49/58（84.5%） | 12/17 |

## 为什么没采纳

1. **召回高不等于 Reader 好**：FTS5 bigram OR 查询引入噪声，关键词命中的低相关 chunk 会干扰 Reader。
2. **邻页扩展与 E4 重叠**：E4 已经对 insufficient 选项做 page±1；预扩展增加上下文但不改变最终判断。
3. **成本上升**：keyword+neighbor baseline 的 prompt tokens 从约 219k 升到 335k（+53%），证据条数从 720 增到 1201。
4. **指标没有正向**：最终选项 87.5%/90.4%，低于原 E3+E4 的 89.3%/90.8%；答案 exact 相同，micro-F1 相同。

## 重新尝试的条件

- 改成**加权 RRF**，而不是 dense/keyword 等权。
- 关键词只对**数字/日期/条款号**查询开启，而不是所有 query。
- 邻页扩展只对**表格页/跨页条款**开启，或直接替换 E4，而不是叠加。
- 用 Recall@5/10 和证据消融先验证，再跑 Reader。

## 复现命令

```powershell
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --keyword-hybrid
& .\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --keyword-hybrid --neighbor-pages 1
```

Reader 与 E3/E4 使用同名 evidence/baseline 参数；产物：

- `data/eval/complex-pdf-reader-evidence-dev_tune-keyword.json`
- `data/eval/complex-pdf-reader-evidence-dev_tune-keyword-neighbor1.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-keyword-v3.json`
- `data/eval/complex-pdf-reader-judgments-dev_tune-kn-e4.json`

## 下一步

优先尝试：**cross-encoder 重排**、**表格感知分块**、**文档级路由**。不要继续在 FTS 等权融合上微调。
