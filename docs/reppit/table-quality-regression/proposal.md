# Proposal: 表格质量回归集

> 基于 `research.md`。目标：让“真实文件 → 表格结构 → 质量状态”的变化可见，
> 而不是每次靠一次性脚本。

## 方案对比

| 方案 | 做法 | 覆盖 | 运行成本 | 风险 |
| --- | --- | --- | --- | --- |
| **A. 解析级黄金快照（推荐）** | 固定 29 个代表文件，解析后比对质量状态、行列数、表头、整表文本哈希；fast / slow 两层 | 解析器 + 质量策略 + 扫描重建 + 图片 grid | fast <1s；slow 约 2 分钟（OCR） | OCR 版本变化会触发基线更新 |
| B. 全链路索引快照 | 建索引后比对 chunk、warning、facts、citation | 额外覆盖 chunk 切分与返回文本 | 每轮数分钟；需要 embedding/DB | 受 embedding、平台、配置影响，噪声大 |
| C. 只比质量状态 | 每个表只比 `status + reasons` | 质量策略 | 秒级 | 行塌缩、表头吸收、值错位都发现不了 |

## 推荐

- **推荐 A**：
  - 真实文件覆盖了解析器，而不是构造输入；
  - 行列数 + 表头 + 文本哈希能抓住行塌缩、表头吸行、整列合并；
  - fast 层不到 1 秒，适合每次提交；slow 层 OCR 约 2 分钟，显式开启。
- **不推荐 B**：chunk/warning/facts 已有单测，全链路快照的运行成本和环境噪声不划算。
- **不推荐 C**：084/086 的教训是“结构坏但状态没错”，只比状态会漏掉最危险的情况。

## A 的设计

### 文件选择

| 层 | 文件 | 理由 |
| --- | --- | --- |
| fast（始终运行） | 22 个原生 PDF + `tests.xlsx` | 37 张 PDF 表（7 `ok`/30 `review`）+ 23 个结构化表；实测 0.83s |
| slow（显式开启） | `002.pdf`、`004.pdf`、`011.jpg`、`022.png`、`038.png`、`086.png` | 扫描表重建、abstain、OCR 乱码、086 假 `ok` 失效；约 106s |

不使用全部 66 张图：OCR 约 10~24 秒/张，全量约 12 分钟，收益低于代表性样本。

### 快照结构

`tests/fixtures/table_quality/expected.json`（入库，约几十 KB）：

```json
{
  "version": 1,
  "dataset": "multimodal_table_recognition",
  "files": [
    {
      "path": "files/006.pdf",
      "sha1": "...",
      "tier": "fast",
      "source_type": "native_pdf",
      "tables": [
        {
          "page": 1,
          "source": "pdf",
          "status": "ok",
          "reasons": [],
          "quality_source": "pdf",
          "rows": 3,
          "cols": 3,
          "header_rows": 1,
          "header": "| 项目 | 期末余额 | 期初余额 |\n|---|---|---|",
          "text_sha1": "..."
        }
      ]
    }
  ]
}
```

要点：

- `sha1` 是源文件哈希；文件变化直接报错，避免“基线悄悄过期”。
- `table_rows` 是半开区间，`rows = table_rows[1] - table_rows[0]`。
- 图片没有 `table_rows/table_header`：行列取自 `table_grid`，表头留空，
  整表文本哈希仍能发现 OCR/grid 变化。
- `reasons` 排序后比较，避免顺序噪声。
- `text_sha1` 对 `block.text` 做 CRLF 归一后取 SHA-1；文本变化是可读的诊断信号。
- 文件缺失时测试跳过（数据被 gitignore）；文件存在但哈希不符时失败。

### 脚本

`scripts/table_quality_regression.py`：

```text
python scripts/table_quality_regression.py --tier fast
python scripts/table_quality_regression.py --tier slow
python scripts/table_quality_regression.py --tier all --json
python scripts/table_quality_regression.py --tier fast --update
python scripts/table_quality_regression.py --tier fast --dump files/006.pdf
```

- `--tier` 默认 `fast`；
- `--update` 只重写所选层的条目，另一层保留；
- 失败退出码 1，打印每个差异字段（expected/actual）；
- 数据集不存在时打印 `SKIP` 并退出 0；
- `--dump` 输出当前文件的完整解析签名，便于排查后手动更新。

### 测试包装

`tests/test_table_quality_regression.py`：

- fast：数据集存在就执行脚本，失败时把 stdout 带进断言信息；
- slow：仅当 `KNOWMCP_TABLE_REGRESSION=1` 时执行；
- 数据集缺失：`pytest.skip`，不让没有数据的机器红。

### 基线生成与验收

1. fast：生成后核对 37 张 PDF 表为 7 `ok` / 30 `review`，23 个 xlsx 表全 `ok`。
2. slow：核对 002/004 为 `review` 且表内有金额；011 为 `abstain`（0.173）；
   086 为 `review`（不是 `ok`）；022/038 为 `review`。
3. 故意改坏一个阈值（临时手改，不提交）应让脚本失败；还原后通过。

## 明确不做（Non-Goals）

- 不调整任何质量阈值或解析行为。
- 不建索引、不加载 embedding、不调用 LLM。
- 不断言 chunk 切分、warning 文本、facts 扣留、search citation（已有测试）。
- 不覆盖全部 66 张图，不做准确率评测；回归只防“悄悄变化”。
- 不把源文件复制进仓库。

## 待用户决策

- [ ] 方案选 A / B / C？（建议 A）
- [ ] slow 层用 6 个文件（约 2 分钟）还是缩到 4 个（约 80 秒）？（建议 6 个）
- [ ] slow 层是否也比分整表文本哈希？（建议比；OCR 变了就显式更新基线）
