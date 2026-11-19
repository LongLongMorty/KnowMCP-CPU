# 表特定启发式消融

同一批 OCR 行，逐个关闭启发式，比较 Cell Triplet F1。

| 表 | none | no_unit | no_year | no_header_long | no_header_label | no_section_merge | no_full_width |
|---|---:|---:|---:|---:|---:|---:|---:|
| 010（dev, schedule） | 0.952 | 0.952 | 0.952 | 0.952 | 0.952 | **0.523** | **0.625** |
| 020（dev, budget） | 0.920 | **0.000** | **0.885** | **0.000** | **0.000** | 0.920 | 0.920 |
| 028（dev, general） | 0.390 | 0.390 | 0.390 | 0.390 | 0.390 | 0.390 | 0.390 |
| 089（dev, general） | 0.955 | 0.955 | 0.955 | 0.955 | 0.955 | 0.955 | 0.955 |
| 024（held-out） | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| 026（held-out） | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |

`_drop_title_row` 消融显示所有表无变化，已删除。

## 结论

1. **020 的 4 个启发式全部是 dev-only**
   - `_drop_unit_row`：关掉后 020 从 0.920 → 0.000；
   - `_header_rows` 长标签特例：关掉后 0.920 → 0.000；
   - `_header_cols` 标签+数值特例：关掉后 0.920 → 0.000；
   - `_drop_year_row`：0.920 → 0.885。
   - 这些规则对 024/026 没有任何影响 → 没有泛化收益。

2. **010 的两个启发式也是 dev-only**
   - `_time_like_column` + `_merge_section_rows`：关掉后 010 0.952 → 0.523；
   - `_full_width_merge`：0.952 → 0.625。
   - 对 held-out 无影响。

3. **`_drop_title_row` 是死代码**：已删除。

4. **028/089/024/026 不受任何启发式影响**：它们的错误在别处（列合并、rowspan、表头列），不是这些规则。

## profiles 已落地

`parse_grid(profile=...)`：

- `general`（默认）：只保留通用策略；
- `budget`：020 的 unit/year/长标签/标签+数值规则；
- `schedule`：010 的时间列 section merge + full-width merge。

两套数字：

| 表 | general | profile |
|---|---:|---:|
| 010 | 0.198 | **0.952**（schedule） |
| 020 | 0.000 | **0.920**（budget） |
| 028 | 0.390 | 0.390（general） |
| 089 | 0.955 | 0.955（general） |
| 024/026（held-out） | 0.000 | 0.000（general） |

**general 是诚实基线；010/020 的高分只在 profile 下成立，不能算泛化。**

## 建议

- 默认 general；budget/schedule 作为已知表类型的 opt-in，不默认开启；
- 产品口径：图片表默认 `needs_review`；原生 PDF 走 `find_tables`；
- 不再为单张 held-out 表加规则。

## 运行

```bash
python scripts/table_ablation.py
```
